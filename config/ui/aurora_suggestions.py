"""Opt-in, window-local Aurora suggestions. Never use the WebEngine profile."""
import json
from pathlib import Path
import re
from urllib.parse import quote

from qutebrowser.api import cmdutils
from qutebrowser.config import config as runtime_config
from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.misc import objects
from qutebrowser.qt.core import QObject, QTimer, QUrl, pyqtSignal
from qutebrowser.qt.network import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from qutebrowser.utils import message, objreg, qtutils, standarddir, usertypes


_PREFERENCE = Path(standarddir.data()) / 'aurora-suggestions'
_MAX_BYTES = 32 * 1024
_SENSITIVE = re.compile(
    r'pass(?:word|phrase|code|wd)|secret|token|api ?key|access ?key|seed ?phrase|'
    r'\b(?:localhost|intranet|internal|router|gateway|nas|www|https?|ftp|qute|'
    r'pwd|bearer|auth(?:orization)?|credentials?|cookies?|session|otp|totp|pin|cvv|private|'
    r'[a-f]{16,}|(?-i:[A-Z]{12,}))\b', re.I)


def _opted_in():
    try:
        if _PREFERENCE.is_symlink() or not _PREFERENCE.is_file():
            return False
        with _PREFERENCE.open('rb') as stream:
            return stream.read(4) == b'on\n'
    except OSError:
        return False


class _Consent(QObject):
    reset = pyqtSignal()


# Existing windows and their pending requests must also hear an opt-out after :config-source.
if not hasattr(MainWindow, '_zen_aurora_consent'):
    MainWindow._zen_aurora_consent = _Consent(objects.qapp)
_consent = MainWindow._zen_aurora_consent
_consent.enabled = _opted_in()
_consent.reset.emit()
objects.commands.pop('aurora-suggestions', None)


@cmdutils.register(name='aurora-suggestions', no_cmd_split=True, no_replace_variables=True)
@cmdutils.argument('win_id', value=cmdutils.Value.win_id)
@cmdutils.argument('mode', choices=['on', 'off', 'status'])
def _suggestions_command(win_id, mode: str = 'status'):
    """Control sending typed Aurora searches to Google or DuckDuckGo for suggestions.

    Args:
        mode: Turn suggestions on or off for this profile, or show their status.
    """
    window = objreg.window_registry[win_id]
    if window.is_private:
        text = 'Aurora suggestions are always off in private windows.'
    else:
        try:
            if mode == 'on':
                if _PREFERENCE.is_symlink():
                    raise OSError('Refusing a linked preference')
                with qtutils.savefile_open(str(_PREFERENCE), binary=True) as stream:
                    stream.write(b'on\n')
                _consent.enabled = True
            elif mode == 'off':
                # Stop immediately even if the preference has become read-only.
                _consent.enabled = False
                _consent.reset.emit()
                _PREFERENCE.unlink(missing_ok=True)
        except OSError:
            raise cmdutils.CommandError('Could not save Aurora suggestions preference.') from None
        text = ('Aurora suggestions on. Typed searches may be sent to Google or DuckDuckGo.'
                if _consent.enabled else 'Aurora suggestions off.')
    window._messageview.show_message(message.MessageInfo(
        usertypes.MessageLevel.info, text, replace='aurora-suggestions'))


def _provider(engine):
    # Use the configured host to choose a provider, never as the request URL.
    template = runtime_config.val.url.searchengines.get(engine)
    if not template:
        return None
    url = QUrl(template)
    if not url.isValid() or url.scheme() != 'https' or url.userInfo() or url.port(443) != 443:
        return None
    return url.host().removeprefix('www.')


def _plain_search(query, engine):
    # A deliberately smaller language than :open: no URL/path punctuation, email,
    # mixed alphanumeric keys, long opaque strings or standalone numbers. Never
    # ask urlutils.is_url to resolve an ambiguous name over DNS while typing.
    if not 3 <= len(query) <= 96 or _SENSITIVE.search(query):
        return False
    words = query.split(' ')
    if not words[0].isalpha() or any(not (word.isalpha() and len(word) <= 20 or
                                          re.fullmatch(r'(?:19|20)[0-9]{2}', word)) for word in words):
        return False
    settings = runtime_config.val.url
    if (words[0] in settings.searchengines or (engine == 'DEFAULT' and settings.auto_search == 'never')
            or (settings.auto_search == 'dns' and QUrl.fromUserInput(query).isValid())):
        return False
    # Also protect incomplete quickmarks while the user pauses to type.
    prefixes = (query.casefold(), f'{engine} {query}'.casefold())
    return not (any(name.casefold().startswith(prefixes) for name in objreg.get('quickmark-manager').marks)
                or Path(query).exists())


def _parse(body, provider, query):
    try:
        data = json.loads(body.decode('utf-8'))
    except (ValueError, RecursionError):
        return []
    if not isinstance(data, list):
        return []
    if provider == 'google.com':
        if len(data) < 2 or data[0] != query or not isinstance(data[1], list):
            return []
        phrases = data[1]
    else:
        phrases = (row.get('phrase') for row in data if isinstance(row, dict))
    result = []
    seen = {query.casefold()}
    for text in phrases:
        if not isinstance(text, str) or not 1 <= len(text) <= 120:
            continue
        if not all(c.isalnum() or c in " -+'’,?!()" for c in text):
            continue
        text = text.strip()
        key = text.casefold()
        if key and key not in seen:
            seen.add(key)
            result.append(text)
            if len(result) == 5:
                break
    return result


class _Suggestions(QObject):
    _endpoints = {
        'google.com': 'https://suggestqueries.google.com/complete/search?client=firefox&ie=utf-8&oe=utf-8&q=',
        'duckduckgo.com': 'https://duckduckgo.com/ac/?q=',
    }

    def __init__(self, window, callback):
        super().__init__(window)
        self._callback = callback
        self._manager = self._reply = self._pending = None
        self._offered = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._timeout)
        _consent.reset.connect(self._clear)

    def cancel(self):
        self._timer.stop()
        self._pending = None
        self._offered = False
        # abort() can synchronously emit finished. Invalidate the reply first.
        reply, self._reply = self._reply, None
        if reply is not None:
            if not reply.isFinished():
                reply.abort()
            reply.deleteLater()

    def _clear(self):
        offered = self._offered
        self.cancel()
        if offered:
            self._callback([])

    def request(self, query, engine, private=False):
        self.cancel()
        if private or self.parent().is_private or not _consent.enabled:
            return
        query = query.strip(' ')
        provider = _provider(engine)
        if provider in self._endpoints and 3 <= len(query) <= 96:
            self._pending = query, engine, provider
            self._timer.start(300)

    def _active(self):
        query, engine, provider = self._pending
        return (_consent.enabled and not self.parent().is_private and _provider(engine) == provider
                and _plain_search(query, engine))

    def _timeout(self):
        if self._reply is not None or not self._active():
            self.cancel()
            return
        query, _, provider = self._pending
        request = QNetworkRequest(QUrl(self._endpoints[provider] + quote(query, safe='')))
        attr = QNetworkRequest.Attribute
        request.setAttribute(attr.RedirectPolicyAttribute, QNetworkRequest.RedirectPolicy.ManualRedirectPolicy.value)
        for option in (attr.CookieLoadControlAttribute, attr.CookieSaveControlAttribute, attr.AuthenticationReuseAttribute):
            request.setAttribute(option, QNetworkRequest.LoadControl.Manual.value)
        request.setRawHeader(b'Accept-Encoding', b'identity')  # disable automatic decompression
        if self._manager is None:
            self._manager = QNetworkAccessManager(self)
        reply = self._reply = self._manager.get(request)
        reply.setReadBufferSize(_MAX_BYTES + 1)
        reply.readyRead.connect(self._check_size)
        reply.finished.connect(self._finished)
        self._timer.start(3000)  # absolute deadline, even on a trickling connection

    def _check_size(self):
        if self.sender() is self._reply and self._reply.bytesAvailable() > _MAX_BYTES:
            self.cancel()

    def _finished(self):
        reply = self.sender()
        if reply is not self._reply:
            return
        query, _, provider = self._pending
        phrases = []
        if (reply.error() == QNetworkReply.NetworkError.NoError
                and reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute) == 200
                and reply.bytesAvailable() <= _MAX_BYTES and self._active()):
            phrases = _parse(reply.read(_MAX_BYTES), provider, query)
        self.cancel()
        if phrases:
            self._offered = True
            self._callback(phrases)


MainWindow._zen_aurora_suggestions = _Suggestions
