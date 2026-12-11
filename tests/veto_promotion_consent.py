"""One visible, human-only consent visit; no browser profile is accepted as input."""
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory, gettempdir


_HOME = 'https://www.theverge.com/'
_SECONDS = 180
_FAILURES = {2: 'consent-cancelled', 3: 'consent-timeout', 4: 'consent-unavailable',
             5: 'consent-not-stored'}
# Known first-party CMP records only. Unknown storage formats fail closed rather
# than cloning tracking IDs, authentication cookies, IndexedDB or browser code.
_KEYS = ('OptanonConsent', 'OptanonAlertBoxClosed', 'euconsent-v2', 'usprivacy',
         'IABGPP_HDR_GppString', 'IABTCF_TCString', 'didomi_token', '_sp_v1_consent')
_READ = '''(() => Object.fromEntries(%s.map(k => [k,localStorage.getItem(k)])
    .filter(([,v]) => v && v.length <= 32768)))()''' % json.dumps(_KEYS)


def _environment(root):
    env = {k: os.environ[k] for k in ('PATH', 'LANG', 'LC_ALL', 'DISPLAY', 'XAUTHORITY',
                                       'WAYLAND_DISPLAY', 'XDG_RUNTIME_DIR') if k in os.environ}
    if 'DISPLAY' in env and 'XAUTHORITY' not in env:
        env['XAUTHORITY'] = str(Path.home() / '.Xauthority')
    env.update(HOME=str(root), XDG_CONFIG_HOME=str(root / 'config'), XDG_DATA_HOME=str(root / 'data'),
               XDG_STATE_HOME=str(root / 'state'), XDG_CACHE_HOME=str(root / 'cache'),
               TMPDIR=str(root), QT_QPA_PLATFORM='wayland' if env.get('WAYLAND_DISPLAY') else 'xcb',
               QTWEBENGINE_CHROMIUM_FLAGS='--disable-background-networking --disable-sync '
                                          '--force-webrtc-ip-handling-policy=disable_non_proxied_udp')
    return env


def prepare(seed: Path, home: str) -> tuple[bool, str]:
    """On explicit opt-in only, seed a never-opened disposable --basedir, before cloning arms."""
    seed = Path(seed).absolute()
    target = seed / 'data/webengine'
    if home != _HOME or not (os.getenv('WAYLAND_DISPLAY') or os.getenv('DISPLAY')) or (
            os.getenv('QT_QPA_PLATFORM', '').split(':')[0] in ('offscreen', 'minimal', 'vnc')):
        return False, 'consent-unavailable'
    try:
        if (not seed.is_dir() or seed.resolve() != seed or not seed.is_relative_to(Path(gettempdir()).resolve())
                or seed.parent.stat().st_uid != os.getuid() or seed.parent.stat().st_mode & 0o077
                or target.parent.is_symlink() or os.path.lexists(target)):
            return False, 'consent-seed-not-pristine'
        with TemporaryDirectory(prefix='consent-', dir=seed.parent) as tmp:
            root = Path(tmp)
            code = subprocess.run([sys.executable, '-I', str(Path(__file__).resolve())], cwd=root,
                                  env=_environment(root), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, timeout=_SECONDS + 25).returncode
            if code:
                return False, _FAILURES.get(code, 'consent-unavailable')
            target.parent.mkdir(exist_ok=True)
            if not _export(root):
                return False, 'consent-not-stored'
            (root / 'export').rename(target)
        return True, 'consent-prepared'
    except subprocess.TimeoutExpired:
        return False, 'consent-timeout'
    except OSError:
        return False, 'consent-unavailable'


def _cookie_id(cookie):
    return bytes(cookie.name()), cookie.domain(), cookie.path()


def _prompt(app, home):
    """Only the native button commits. The live page is read, never scripted to act."""
    from PyQt6 import sip
    from PyQt6.QtCore import QObject, QEvent, QTimer, Qt
    from PyQt6.QtNetwork import QNetworkCookie
    from PyQt6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget
    from PyQt6.QtWebEngineCore import (QWebEnginePage, QWebEngineProfile, QWebEngineSettings,
                                       QWebEngineUrlRequestInfo as Info, QWebEngineUrlRequestInterceptor)
    from PyQt6.QtWebEngineWidgets import QWebEngineView

    cmp_hosts = ('cookielaw.org', 'onetrust.com', 'privacy-center.org', 'privacy-mgmt.com')

    def within(host, domains):
        return any(host == d or host.endswith('.' + d) for d in domains)

    def allowed(info):
        r = Info.ResourceType
        url, method, kind = info.requestUrl(), bytes(info.requestMethod()), info.resourceType()
        if info.isDownload() or url.userInfo() or info.navigationType() == Info.NavigationType.NavigationTypeFormSubmitted:
            return False
        if kind == r.ResourceTypeMainFrame:
            return method == b'GET' and url == home
        if url.scheme() != home.scheme() or url.port() != home.port():
            return False
        # Loopback is available only through the in-process offline fixture, not prepare() or the CLI.
        cmp = home.scheme() == 'https' and within(url.host(), cmp_hosts)
        site = url.host() == home.host()
        assets = home.scheme() == 'https' and within(url.host(), ('theverge.com', 'vox-cdn.com', 'voxmedia.com'))
        if method == b'POST':
            return (kind == r.ResourceTypeXhr and url.host() == 'privacyportal.onetrust.com'
                    and url.path() == '/request/v1/consentreceipts')
        if method != b'GET':
            return False
        if kind in (r.ResourceTypeSubFrame, r.ResourceTypeXhr, r.ResourceTypeJson):
            return cmp or (site and kind != r.ResourceTypeSubFrame)
        return (site or assets or cmp) and kind in (r.ResourceTypeStylesheet, r.ResourceTypeScript,
                                                    r.ResourceTypeImage, r.ResourceTypeFontResource)

    class Guard(QWebEngineUrlRequestInterceptor):
        def interceptRequest(self, info):
            info.block(not allowed(info))

    class Page(QWebEnginePage):
        def acceptNavigationRequest(self, url, navigation, main):
            if navigation == self.NavigationType.NavigationTypeFormSubmitted:
                return False
            return url == home if main else (url.scheme() == 'https' and within(url.host(), cmp_hosts))

        def createWindow(self, _kind):
            return None

        def chooseFiles(self, *_):
            return []

        def javaScriptConfirm(self, *_):
            return False

        def javaScriptPrompt(self, *_):
            return False, ''

        def javaScriptAlert(self, *_):
            pass

    dialog = QDialog()
    dialog.setWindowTitle('Disposable consent visit — ' + home.host())
    layout = QVBoxLayout(dialog)
    layout.addWidget(QLabel('Make your choice on the website below. Do not enter account details.\n'
                            'Then select “Use this choice” to use it for this comparison only.'))
    view = QWebEngineView(dialog)
    view.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
    view.setAcceptDrops(False)
    layout.addWidget(view)
    row = QHBoxLayout()
    layout.addLayout(row)
    row.addStretch()
    cancel = QPushButton('Cancel')
    use = QPushButton('Use this choice')
    for button in (cancel, use):
        button.setAutoDefault(False)
        row.addWidget(button)
    cancel.clicked.connect(dialog.reject)
    use.setEnabled(False)
    view.setEnabled(False)
    profile = QWebEngineProfile()  # off the record: even unselected site storage never reaches disk
    guard = Guard(profile)
    profile.setUrlRequestInterceptor(guard)
    profile.downloadRequested.connect(lambda request: request.cancel())
    profile.setPushServiceEnabled(False)
    profile.cookieStore().setCookieFilter(lambda request: not request.thirdParty)
    page = Page(profile, view)
    view.setPage(page)
    page.setAudioMuted(True)
    page.certificateError.connect(lambda error: error.rejectCertificate())
    page.permissionRequested.connect(lambda request: request.deny())
    page.fileSystemAccessRequested.connect(lambda request: request.reject())
    page.registerProtocolHandlerRequested.connect(lambda request: request.reject())
    page.selectClientCertificate.connect(lambda selection: selection.selectNone())
    page.webAuthUxRequested.connect(lambda request: request.cancel())
    page.desktopMediaRequested.connect(lambda request: request.cancel())
    page.fullScreenRequested.connect(lambda request: request.reject())
    page.quotaRequested.connect(lambda request: request.reject())
    # Qt cancels authentication when the authenticator is left untouched.
    page.authenticationRequired.connect(lambda *_: None)
    page.proxyAuthenticationRequired.connect(lambda *_: None)
    settings = page.settings()
    settings.setUnknownUrlSchemePolicy(QWebEngineSettings.UnknownUrlSchemePolicy.DisallowUnknownUrlSchemes)
    for setting in ('JavascriptCanOpenWindows', 'JavascriptCanAccessClipboard', 'JavascriptCanPaste',
                    'AllowWindowActivationFromJavaScript', 'LocalContentCanAccessFileUrls',
                    'LocalContentCanAccessRemoteUrls', 'PluginsEnabled', 'FullScreenSupportEnabled',
                    'ScreenCaptureEnabled', 'AllowRunningInsecureContent', 'DnsPrefetchEnabled',
                    'PdfViewerEnabled', 'NavigateOnDropEnabled', 'ErrorPageEnabled', 'HyperlinkAuditingEnabled'):
        settings.setAttribute(getattr(QWebEngineSettings.WebAttribute, setting), False)
    settings.setAttribute(QWebEngineSettings.WebAttribute.PlaybackRequiresUserGesture, True)
    cookies = {}
    cookie_names = {k.encode('ascii') for k in _KEYS}
    base_domain = home.host().removeprefix('www.')

    def added(cookie):
        if (bytes(cookie.name()) in cookie_names and not cookie.isSessionCookie()
                and cookie.domain().lstrip('.') in (home.host(), base_domain) and cookie.value()):
            cookies[_cookie_id(cookie)] = QNetworkCookie(cookie)

    profile.cookieStore().cookieAdded.connect(added)
    profile.cookieStore().cookieRemoved.connect(lambda c: cookies.pop(_cookie_id(c), None))
    baseline = None
    outcome = [2, None]
    active = True

    def fingerprint(local):
        return local, {k: bytes(c.value()) for k, c in cookies.items()}

    def loaded(ok):
        if not active:
            return
        if not ok or page.url() != home:
            fail(4)
            return

        def ready(local):
            nonlocal baseline
            if not active:
                return
            if isinstance(local, dict):
                baseline = fingerprint(local)
                view.setEnabled(True)
            else:
                fail(5)

        page.runJavaScript(_READ, 1, ready)  # isolated world; only allowlisted keys

    def fail(code):
        if not active:
            return
        outcome[:] = [code, None]
        dialog.reject()

    def commit():
        use.setEnabled(False)
        view.setEnabled(False)

        def recorded(local):
            if not active:
                return
            if (not isinstance(local, dict) or page.url() != home or not (local or cookies)
                    or baseline == fingerprint(local)):
                fail(5)
            else:
                outcome[:] = [0, (list(cookies.values()), local)]
                dialog.accept()

        page.runJavaScript(_READ, 1, recorded)

    class InputFilter(QObject):
        def eventFilter(self, receiver, event):
            if not isinstance(receiver, QWidget) or not (receiver is view or view.isAncestorOf(receiver)):
                return False
            t, kind = QEvent.Type, event.type()
            if kind in (t.InputMethod, t.Drop, t.DragEnter, t.DragMove, t.ContextMenu, t.TouchBegin,
                        t.TouchUpdate, t.TouchEnd, t.TabletPress, t.TabletRelease):
                return True
            if kind in (t.KeyPress, t.KeyRelease, t.ShortcutOverride):
                # No typing, credentials, paste shortcuts or implicit form submission.
                return event.modifiers() != Qt.KeyboardModifier.NoModifier or event.key() not in (
                    Qt.Key.Key_Tab, Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_PageUp, Qt.Key.Key_PageDown)
            if kind in (t.MouseButtonPress, t.MouseButtonRelease, t.MouseButtonDblClick):
                if event.button() != Qt.MouseButton.LeftButton or event.modifiers() != Qt.KeyboardModifier.NoModifier:
                    return True
                if kind == t.MouseButtonRelease and view.isEnabled():
                    use.setEnabled(True)
            return False

    ingress = InputFilter(dialog)
    app.installEventFilter(ingress)
    timer = QTimer(dialog)
    timer.setSingleShot(True)
    timer.timeout.connect(lambda: fail(3))
    timer.start(1000 * _SECONDS)
    use.clicked.connect(commit)
    page.loadFinished.connect(loaded)
    page.renderProcessTerminated.connect(lambda *_: fail(4))
    dialog.resize(1000, 760)
    page.load(home)
    try:
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        return tuple(outcome) if accepted or outcome[0] else (2, None)
    finally:
        active = False
        app.removeEventFilter(ingress)
        sip.delete(dialog)  # destroy the page before its off-the-record profile
        sip.delete(profile)


def _persist(root, home, cookies, local):
    """Materialize only the selected records into a new, network-denied native profile."""
    from PyQt6 import sip
    from PyQt6.QtCore import QEventLoop, QTimer
    from PyQt6.QtNetwork import QNetworkCookie
    from PyQt6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineUrlRequestInterceptor

    class Offline(QWebEngineUrlRequestInterceptor):
        def interceptRequest(self, info):
            info.block(info.requestUrl().scheme() not in ('data', 'about'))

    source = root / 'clean'
    source.mkdir(mode=0o700)
    profile = QWebEngineProfile('Default')
    profile.setPersistentStoragePath(str(source))
    profile.setHttpCacheType(QWebEngineProfile.HttpCacheType.NoCache)
    guard = Offline(profile)
    profile.setUrlRequestInterceptor(guard)
    page = QWebEnginePage(profile)
    loop = QEventLoop()
    pending = {_cookie_id(c): bytes(c.value()) for c in cookies}
    wrote_local = False

    def complete():
        if wrote_local and not pending:
            loop.quit()

    def stored(c):
        key = _cookie_id(c)
        if pending.get(key) == bytes(c.value()):
            pending.pop(key)
            complete()

    def populate(ok):
        if not ok:
            loop.quit()
            return
        for c in cookies:
            copy = QNetworkCookie(c)
            if not c.domain().startswith('.'):
                copy.setDomain('')  # retain host-only scope; Qt otherwise prepends a dot
            profile.cookieStore().setCookie(copy, home)
        script = '''(() => {if (location.origin !== %s) return false;
          for (const [k,v] of Object.entries(%s)) {localStorage.setItem(k,v);
            if (localStorage.getItem(k) !== v) return false;} return true;})()''' % (
            json.dumps(home.toString().rstrip('/')), json.dumps(local))

        def written(ok):
            nonlocal wrote_local
            wrote_local = ok is True
            if not wrote_local:
                loop.quit()
            complete()

        page.runJavaScript(script, 1, written)

    profile.cookieStore().cookieAdded.connect(stored)
    page.loadFinished.connect(populate)
    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(loop.quit)
    timer.start(8000)
    page.setHtml('<!doctype html><meta charset=utf-8>', home)
    try:
        loop.exec()
    finally:
        timer.stop()
        sip.delete(page)
        sip.delete(profile)  # Chromium closes/checkpoints its native stores before we copy them
    if wrote_local and not pending:
        (root / 'record-counts').write_text(json.dumps([len(cookies), len(local)]), encoding='ascii')
        return True
    return False


def _export(root):
    """Read the clean stores only after the browser writer has exited and released them."""
    n_cookies, n_local = json.loads((root / 'record-counts').read_text(encoding='ascii'))
    source = root / 'clean'
    export = root / 'export'
    export.mkdir(mode=0o700)
    if n_cookies:
        db = source / 'Cookies'
        if not db.is_file():
            return False
        # Read committed rows including any WAL, not a potentially stale main file.
        try:
            from contextlib import closing
            with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True)) as src:
                if src.execute('SELECT count(*) FROM cookies').fetchone()[0] != n_cookies:
                    return False
                with closing(sqlite3.connect(export / 'Cookies')) as dest:
                    src.backup(dest)
        except sqlite3.Error:
            return False
    if n_local:
        level = Path('Local Storage/leveldb')
        if not (source / level / 'CURRENT').is_file():
            return False
        (export / level).mkdir(parents=True)
        for p in (source / level).iterdir():
            if re.fullmatch(r'CURRENT|MANIFEST-\d+|\d+\.(?:ldb|log|sst)', p.name):
                shutil.copyfile(p, export / level / p.name)
    return True


def _run(root, url):
    from PyQt6.QtCore import QUrl
    from PyQt6.QtWebEngineWidgets import QWebEngineView  # initialize WebEngine before QApplication
    from PyQt6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(['disposable-consent'])
    app.setQuitOnLastWindowClosed(False)
    home = QUrl(url)
    code, state = _prompt(app, home)
    if code:
        return code
    return 0 if _persist(root, home, *state) else 5


if __name__ == '__main__':
    import resource
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.umask(0o077)
    # No URL, profile input, automation flag, or storage export destination on the CLI.
    if (sys.argv[1:] or Path(os.environ.get('HOME', '')) != Path.cwd()
            or not Path.cwd().name.startswith('consent-') or any(Path.cwd().iterdir())
            or os.environ.get('QT_QPA_PLATFORM') not in ('wayland', 'xcb')):
        raise SystemExit(4)
    raise SystemExit(_run(Path.cwd(), _HOME))
