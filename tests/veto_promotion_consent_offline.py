"""Exercise the native consent dialog against loopback only, then open a seeded qutebrowser.

Run: python tests/veto_promotion_consent_offline.py
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread


_HTML = b'''<!doctype html><link rel="icon" href="data:,"><style>
*{margin:0}button{width:180px;height:60px}</style>
<button type="button" onclick="choose()">Fixture choice</button><script>
function choose(){
 document.cookie='OptanonConsent=fixture-choice; Max-Age=86400; Path=/';
 document.cookie='unrelated_cookie=discard; Max-Age=86400; Path=/';
 document.cookie='euconsent-v2=session-only; Path=/';
 localStorage.setItem('IABTCF_TCString','fixture-choice');
 localStorage.setItem('unrelated_local','discard');
 sessionStorage.setItem('session','discard');
 fetch('/forbidden-post',{method:'POST'}).catch(()=>{});
 window.open('/forbidden-window');
}
</script>'''


def _exercise(root, home):
    from urllib.parse import urlsplit
    from PyQt6.QtCore import QPoint, QTimer, Qt
    from PyQt6.QtTest import QTest
    from PyQt6.QtWebEngineWidgets import QWebEngineView
    from PyQt6.QtWidgets import QApplication, QDialog, QPushButton
    import veto_promotion_consent as consent
    from workspaces import until

    assert urlsplit(home).hostname == '127.0.0.1' and os.environ['QT_QPA_PLATFORM'] == 'offscreen'
    app = QApplication(['disposable-consent-fixture'])
    consent._SECONDS = 10
    for action, code in [('cancel-after-choice', 2), ('commit-without-choice', 5), ('commit', 0)]:
        errors = []

        def interact():
            dialog = next(w for w in app.topLevelWidgets() if isinstance(w, QDialog) and w.isVisible())
            try:
                view = dialog.findChild(QWebEngineView)
                buttons = {b.text(): b for b in dialog.findChildren(QPushButton)}
                use = buttons['Use this choice']
                until(view.isEnabled, 'Fixture did not finish loading')
                assert not use.isEnabled(), 'Commit was enabled before interacting with the site'
                pos = QPoint(250, 90) if action == 'commit-without-choice' else QPoint(40, 25)
                QTest.mouseClick(view.focusProxy(), Qt.MouseButton.LeftButton, pos=pos)
                until(use.isEnabled, 'A site interaction did not unlock the native commit button')
                if action != 'commit-without-choice':
                    result = []
                    view.page().runJavaScript("localStorage.getItem('IABTCF_TCString')", result.append)
                    until(lambda: result, 'Fixture did not respond')
                    assert result == ['fixture-choice'], 'Fixture click did not change site storage'
                QTest.mouseClick(buttons['Cancel'] if action.startswith('cancel') else use,
                                 Qt.MouseButton.LeftButton)
            except Exception as e:
                errors.append(e)
                dialog.reject()

        QTimer.singleShot(0, interact)
        actual = consent._run(root, home)
        if errors:
            raise errors[0]
        assert actual == code, (action, actual)
        assert (root / 'record-counts').exists() == (action == 'commit')


def _read_seed():
    from PyQt6.QtWidgets import QApplication
    from qutebrowser.utils import objreg
    sys.path.insert(0, os.environ['FIXTURE_TESTS'])
    from workspaces import js, until

    try:
        tabs = next(iter(objreg.window_registry.values())).tabbed_browser
        tab = tabs.widget.currentWidget()
        until(lambda: js(tab, 'location.href') == os.environ['FIXTURE_HOME'], 'Fixture home not loaded')
        state = js(tab, '''({cookies:document.cookie, local:Object.entries(localStorage), session:sessionStorage.length})''')
        # No browser profile, unrelated state or session cookie should carry over.
        assert state == {'cookies': 'OptanonConsent=fixture-choice', 'local': [['IABTCF_TCString', 'fixture-choice']],
                         'session': 0}, 'Seeded qutebrowser did not read exactly the committed records'
        js(tab, "localStorage.setItem('arm-only','discard')")
        Path(os.environ['FIXTURE_PASS']).touch()
    except Exception as exc:
        Path(os.environ['FIXTURE_PASS']).with_suffix('.error').write_text(str(exc))
    finally:
        QApplication.instance().quit()


def main():
    from veto_promotion_consent import _environment, _export, prepare, _HOME
    from workspaces import source_file

    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(('GET', self.path))
            self.send_response(200)
            self.send_header('Content-Type', 'text/html')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(_HTML)

        def do_POST(self):
            requests.append(('POST', self.path))
            self.send_error(405)

        def log_message(self, *_):
            pass

    with TemporaryDirectory(prefix='qute-consent-fixture-') as tmp, ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        root = Path(tmp)
        home = f'http://127.0.0.1:{server.server_port}/'
        env = _environment(root)
        env.update(QT_QPA_PLATFORM='offscreen', QT_OPENGL='software', QT_QUICK_BACKEND='software',
                   QTWEBENGINE_CHROMIUM_FLAGS='--proxy-server=http://127.0.0.1:9')
        os.environ['QT_QPA_PLATFORM'] = 'offscreen'
        seed = root / 'seed'
        (seed / 'data').mkdir(parents=True)
        assert prepare(seed, _HOME) == (False, 'consent-unavailable')
        here = Path(__file__).resolve()
        thread = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.02}, daemon=True)
        thread.start()
        try:
            subprocess.run([sys.executable, str(here), 'fixture', str(root), home], env=env, check=True, timeout=45)
            assert _export(root), 'Explicit selection was not persisted by the exited browser'
            (root / 'export').rename(seed / 'data/webengine')
            for name in ('before', 'after'):
                clone = root / name
                shutil.copytree(seed, clone)
                passed = root / (name + '-passed')
                env.update(FIXTURE_TESTS=str(here.parent), FIXTURE_HOME=home, FIXTURE_PASS=str(passed),
                           FIXTURE_BASE=str(clone))
                subprocess.run(['qutebrowser', '--basedir', str(clone), '--no-err-windows',
                                '--set', 'content.blocking.enabled', 'false', '--override-restore',
                                home, ':' + source_file(here)], env=env, check=True, timeout=20)
                error = passed.with_suffix('.error')
                assert passed.exists(), error.read_text() if error.exists() else 'Browser check did not finish'
            assert not any(method != 'GET' or path.startswith('/forbidden') for method, path in requests), requests
        finally:
            server.shutdown()
            thread.join()
    print('PASS: native cancel, explicit commit, filtered storage and qutebrowser reuse (loopback only)')


if 'config' in globals():
    from PyQt6.QtCore import QTimer
    from qutebrowser.utils import standarddir
    if not os.environ.get('FIXTURE_BASE') or Path(standarddir.config()) != Path(os.environ['FIXTURE_BASE']) / 'config':
        raise RuntimeError('Only source this check through its disposable launcher')
    QTimer.singleShot(0, _read_seed)
elif __name__ == '__main__':
    if sys.argv[1:2] == ['fixture']:
        _exercise(Path(sys.argv[2]), sys.argv[3])
    else:
        main()
