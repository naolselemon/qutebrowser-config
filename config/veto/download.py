"""Explicit list downloads; no page, browser profile, cookies or persistent cache."""
import ipaddress
import re
from time import monotonic

from qutebrowser.qt.core import QCoreApplication, QObject, QTimer, QUrl
from qutebrowser.qt.network import QNetworkAccessManager, QNetworkReply, QNetworkRequest, QSslSocket

_MAX_SOURCES = 8
_MAX_BODY = 8 * 1024 * 1024
_MAX_TOTAL = 24 * 1024 * 1024
_TIMEOUT_MS = 30_000
_MAX_REDIRECTS = 3
_CHUNK = 64 * 1024
_REDIRECTS = {301, 302, 303, 307, 308}
_LABEL = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,31}')
_AUTHORITY = re.compile(
    r'(https?)://(\[[0-9a-f:.]+\]|[a-z0-9.-]+)(?::([1-9][0-9]{0,4}))?(?=[/?]|$)', re.I | re.ASCII)
_DNS_LABEL = re.compile(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', re.I | re.ASCII)
_STRICT = QUrl.ParsingMode.StrictMode
_ENCODED = QUrl.ComponentFormattingOption.FullyEncoded


def _check_url_text(text):
    # Reject parser-normalized bytes before passing either URLs or Locations to Qt.
    if (not isinstance(text, str) or not 0 < len(text) <= 4096 or
            re.search(r'[^!-~]|[\\#]|%(?![0-9a-f]{2})|%(?:[01][0-9a-f]|7f|5c)', text, re.I)):
        raise ValueError('invalid list URL')


def _url(text):
    _check_url_text(text)
    match = _AUTHORITY.match(text)
    if not match:
        raise ValueError('invalid list URL')
    scheme, host, port = match.groups()
    host = host.lower()
    loopback = False
    try:
        addr = ipaddress.ip_address(host.strip('[]'))
    except ValueError:
        labels = host.split('.')
        # Numeric final labels can invoke legacy IPv4 parsing (including hex/octal).
        if (len(host) > 253 or len(labels) < 2 or
                re.fullmatch(r'[0-9]+|0x[0-9a-f]+', labels[-1]) or
                not all(_DNS_LABEL.fullmatch(label) for label in labels)):
            raise ValueError('invalid list host') from None
    else:
        if (addr.version == 6) != host.startswith('['):
            raise ValueError('invalid list host')
        loopback = addr.is_loopback
    if scheme.lower() == 'http' and not loopback:
        raise ValueError('HTTP requires a literal loopback address')
    url = QUrl(text, _STRICT)
    if not url.isValid() or (port and int(port) > 65535):
        raise ValueError('invalid list URL')
    return url


def _validated(rows):
    labels = {'veto.txt'}
    urls = set()
    for number, fields in rows:
        if len(fields) != 2:
            raise ValueError(f'source line {number}: expected NAME URL')
        label, text = fields
        if not _LABEL.fullmatch(label) or label.lower() in labels:
            raise ValueError(f'source line {number}: invalid, reserved or duplicate name')
        if len(urls) == _MAX_SOURCES:
            raise ValueError(f'at most {_MAX_SOURCES} subscriptions allowed')
        try:
            url = _url(text)
        except ValueError as exc:
            raise ValueError(f'source line {number}: {exc}') from None
        canonical = QUrl(url)
        if not canonical.path():
            canonical.setPath('/')
        if canonical.port() == (443 if canonical.scheme() == 'https' else 80):
            canonical.setPort(-1)
        key = canonical.toString(_ENCODED)
        if key in urls:
            raise ValueError(f'source line {number}: duplicate URL')
        labels.add(label.lower())
        urls.add(key)
        yield label, text, url


def sources(text: str) -> tuple[tuple[str, str], ...]:
    """Parse the local NAME URL manifest without contacting any source."""
    def rows():
        for i, line in enumerate(text.split('\n'), 1):
            line = line.removesuffix('\r').strip(' \t')
            if line and not line.startswith(('#', '!')):
                yield i, re.split(r'[ \t]+', line, maxsplit=2)

    return tuple((label, text) for label, text, _ in _validated(rows()))


def _origin(url):
    return url.scheme(), url.host(), url.port(443 if url.scheme() == 'https' else 80)


def _redirect(base, location):
    _check_url_text(location)
    if location.startswith('//'):
        target = _url(base.scheme() + ':' + location)
    elif re.match(r'[a-z][a-z0-9+.-]*:', location, re.I):
        target = _url(location)
    else:
        relative = QUrl(location, _STRICT)
        if not relative.isValid():
            raise ValueError('invalid redirect')
        target = _url(base.resolved(relative).toString(_ENCODED))
    # Don't trust a publisher to choose new hosts (including aliases for local
    # services), ports, or a less secure scheme. Enter CDN URLs directly.
    if _origin(base) != _origin(target):
        raise ValueError('cross-origin redirect refused')
    return target


class _Batch(QObject):
    def __init__(self, entries, done):
        super().__init__(QCoreApplication.instance())
        self._entries = entries
        self._done = done
        # qutebrowser installs its proxy factory application-wide. Leave the
        # manager's proxy alone, and don't share browser cookies or auth caches.
        self._manager = QNetworkAccessManager(self)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._timeout)
        self._deadline = monotonic() + _TIMEOUT_MS / 1000
        self._timer.start(_TIMEOUT_MS)
        self._payload = []
        self._total = 0
        self._reply = None
        self._label = None
        QTimer.singleShot(0, self._start)

    def _start(self):
        if self._done is None:
            return
        try:
            self._entries = iter(tuple((label, url) for label, _, url in
                                       _validated(enumerate(self._entries, 1))))
        except ValueError as exc:
            self._finish(None, str(exc))
            return
        self._next()

    def _next(self):
        if self._done is None:
            return
        entry = next(self._entries, None)
        if entry is None:
            if monotonic() >= self._deadline:
                self._timeout()
            else:
                self._finish(tuple(self._payload), None)
            return
        self._label, url = entry
        self._redirects = 0
        self._get(url)

    def _get(self, url):
        if monotonic() >= self._deadline:
            self._timeout()
            return
        req = QNetworkRequest(url)
        attr = QNetworkRequest.Attribute
        req.setAttribute(attr.RedirectPolicyAttribute, QNetworkRequest.RedirectPolicy.ManualRedirectPolicy.value)
        for control in (attr.CookieLoadControlAttribute, attr.CookieSaveControlAttribute, attr.AuthenticationReuseAttribute):
            req.setAttribute(control, QNetworkRequest.LoadControl.Manual.value)
        # Setting Accept-Encoding explicitly disables Qt's automatic inflate.
        req.setRawHeader(b'Accept-Encoding', b'identity')
        if url.scheme() == 'https':
            ssl = req.sslConfiguration()
            ssl.setPeerVerifyMode(QSslSocket.PeerVerifyMode.VerifyPeer)
            req.setSslConfiguration(ssl)
        self._body = bytearray()
        self._received = 0
        self._length = None
        self._status = None
        self._target = None
        reply = self._reply = self._manager.get(req)
        reply.setReadBufferSize(_CHUNK)
        reply.metaDataChanged.connect(self._headers)
        reply.readyRead.connect(self._read)
        reply.finished.connect(self._finished)

    def _headers(self):
        reply = self._reply
        if reply is None:
            return
        status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
        if status is None:
            return
        self._status = status
        if status != 200 and status not in _REDIRECTS:
            self._fail(f'HTTP status {status}')
            return
        if reply.hasRawHeader(b'Content-Range'):
            self._fail('partial response refused')
            return
        if bytes(reply.rawHeader(b'Content-Encoding')).strip().lower() not in (b'', b'identity'):
            self._fail('encoded response refused')
            return
        if bytes(reply.rawHeader(b'Transfer-Encoding')).strip().lower() not in (b'', b'chunked'):
            self._fail('unsupported transfer encoding')
            return
        if reply.hasRawHeader(b'Content-Length'):
            raw = bytes(reply.rawHeader(b'Content-Length'))
            if len(raw) > 20 or not raw.isdigit() or reply.hasRawHeader(b'Transfer-Encoding'):
                self._fail('invalid response length')
                return
            self._length = int(raw)
            if self._length > min(_MAX_BODY, _MAX_TOTAL - self._total + self._received):
                self._fail('download size limit exceeded')
                return
        if status in _REDIRECTS:
            if self._redirects == _MAX_REDIRECTS:
                self._fail('too many redirects')
                return
            try:
                self._target = _redirect(reply.url(), bytes(reply.rawHeader(b'Location')).decode('ascii'))
            except ValueError:
                self._fail('invalid or cross-origin redirect')

    def _read(self):
        reply = self._reply
        if reply is None:
            return
        while available := reply.bytesAvailable():
            if available > min(_MAX_BODY - self._received, _MAX_TOTAL - self._total):
                self._fail('download size limit exceeded')
                return
            chunk = reply.read(min(_CHUNK, available))
            if not chunk:
                self._fail('incomplete response')
                return
            self._received += len(chunk)
            self._total += len(chunk)
            if self._status not in _REDIRECTS:
                self._body.extend(chunk)

    def _finished(self):
        reply = self._reply
        if reply is None:
            return
        self._headers()
        if self._reply is None:
            return
        if reply.error() != QNetworkReply.NetworkError.NoError or self._status is None:
            self._fail('network or TLS error')
            return
        self._read()
        if self._reply is None:
            return
        if self._length is not None and self._length != self._received:
            self._fail('incomplete response')
            return
        self._reply = None
        reply.deleteLater()
        if self._target is not None:
            self._redirects += 1
            self._get(self._target)
            return
        try:
            text = self._body.decode('utf-8-sig')
        except UnicodeDecodeError:
            self._fail('invalid UTF-8')
            return
        self._payload.append((self._label, text))
        self._next()

    def _timeout(self):
        self._fail('download timed out')

    def _fail(self, reason):
        self._finish(None, f'{self._label}: {reason}' if self._label else reason)

    def _finish(self, payload, error):
        if self._done is None:
            return
        done, self._done = self._done, None
        self._timer.stop()
        reply, self._reply = self._reply, None
        if reply is not None:
            if not reply.isFinished():
                reply.abort()
            reply.deleteLater()
        self._payload.clear()
        self.deleteLater()
        done(payload, error)


def fetch(sources, done):
    """Start an ordered, all-or-nothing update on the Qt event loop.

    Return the live batch. After return, invoke done(tuple[(label, text)], None)
    or done(None, safe_message) exactly once. An empty batch succeeds with ().
    """
    return _Batch(sources, done)
