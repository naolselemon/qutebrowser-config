"""Exercise Veto popup and redirect decisions in offscreen QtWebEngine.

Run: python tests/veto_navigation.py [--config /path/to/config.py]
"""
from collections import Counter
from contextlib import contextmanager
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import count
import json
import os
from pathlib import Path
from threading import Thread
import traceback
from urllib.parse import parse_qs, urlencode, urlsplit

from workspaces import js, launch, source_file, until


SOURCE = 'opener.example.test'
AD = 'ad.other.test'
LOGIN = 'login.other.test'
PAY = 'pay.other.test'
PAGE = '''<!doctype html><meta charset=utf-8><title>Arrival</title><link rel=icon href="data:,">
<style>body{margin:0}a{display:block;width:160px;height:64px}</style><a id="go">Continue</a>'''


@contextmanager
def site():
    hits = Counter()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            host = self.headers['Host']
            hits[f'http://{host}{self.path}'] += 1
            path = urlsplit(self.path)
            page = PAGE
            if path.path in ('/hop', '/refresh'):
                dest = parse_qs(path.query)['to'][0]
                # The fixture only ever issues redirects within this server.
                target = urlsplit(dest)
                if target.hostname not in (SOURCE, AD, LOGIN, PAY) or target.port != self.server.server_port:
                    self.send_error(400)
                    return
                if path.path == '/hop':
                    self.send_response(302)
                    self.send_header('Location', dest)
                    page = ''
                else:
                    self.send_response(200)
                    page += f'<meta http-equiv="refresh" content="0;url={escape(dest, quote=True)}">'
            else:
                self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(page.encode())

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server.server_port, hits
        finally:
            server.shutdown()
            thread.join()


def exercise():
    from PyQt6.QtTest import QTest
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.qt.core import QPoint, Qt, QTimer
    from qutebrowser.qt.widgets import QApplication, QLabel
    from qutebrowser.utils import message, objreg, standarddir

    root = Path(os.environ['QUTE_WORKSPACE_TEST'])
    report = root / 'report'
    try:
        directory = Path(standarddir.config()).resolve()
        assert directory.is_relative_to(root.resolve() / 'profile'), directory
        rules = directory / 'veto.txt'
        policy = ''.join(f'||{AD}^${kind},domain={SOURCE}\n' for kind in ('popup', 'redirect'))
        rules.write_text(policy)
        window = next(iter(objreg.window_registry.values()))
        run = CommandRunner(window.win_id).run
        tabs = window.tabbed_browser
        primary = tabs.widget.currentWidget()
        messages = []
        message.global_bridge.show_message.connect(lambda info: messages.append(info.text))
        run('set -t content.blocking.enabled false')
        run('set -t content.javascript.can_open_tabs_automatically true')
        run('set -t tabs.tabs_are_windows false')

        with site() as (port, hits):
            ids = count()

            def url(host, path):
                return f'http://{host}:{port}/{path}'

            def hop(host, dest, path='hop'):
                return url(host, path + '?' + urlencode({'to': dest, 'n': next(ids)}))

            def loaded(tab, dest):
                until(lambda: not tab._widget.page().isLoading() and
                      js(tab, 'document.title === "Arrival" && location.href') == dest,
                      f'Page did not arrive: {dest}')

            def visit(tab, host=SOURCE):
                tabs.widget.setCurrentWidget(tab)
                dest = url(host, f'start-{next(ids)}')
                run('open ' + dest)
                loaded(tab, dest)

            def all_tabs():
                return {t for w in objreg.window_registry.values() for t in w.tabbed_browser.widgets()}

            def click(tab, href=None, action=''):
                objreg.window_registry[tab.win_id].tabbed_browser.widget.setCurrentWidget(tab)
                # The handler only acts on native input; a synthetic DOM click cannot pass.
                assert js(tab, f'''(() => {{ const a=document.querySelector('#go');
                    a.href={json.dumps(href or '#')}; window.didClick=false;
                    a.onclick=e=>{{ if(!e.isTrusted) {{ e.preventDefault(); return }}
                        {'' if href else 'e.preventDefault();'} {action}; window.didClick=true }};
                    return document.elementFromPoint(20,20)===a }})()'''), 'Fixture link obscured'
                view = tab._widget
                target = view.focusProxy()
                QTest.mouseClick(target, Qt.MouseButton.LeftButton,
                                 pos=target.mapFrom(view, QPoint(20, 20)))
                if not href:
                    until(lambda: js(tab, 'window.didClick'), 'Trusted popup click did not execute')

            def close_popup(original, dest):
                popup = until(lambda: next((t for t in all_tabs() - original
                                            if t.url().toString() == dest), None),
                              f'Missing popup: {dest}')
                loaded(popup, dest)
                assert all_tabs() == original | {popup}, 'Unrelated popup created'
                browser = objreg.window_registry[popup.win_id].tabbed_browser
                browser.widget.setCurrentWidget(popup)
                CommandRunner(popup.win_id).run('tab-close')
                until(lambda: all_tabs() == original, 'Could not close control popup')

            def no_popup(original, dest, before):
                # Drain asynchronous createWindow, navigation and deferred tab disposal.
                QTest.qWait(200)
                until(lambda: all_tabs() == original, f'Residual popup for {dest}')
                assert hits[dest] == before, ('Blocked popup contacted server', dest, hits[dest], before)

            def popup(tab, dest, allowed, blank=False):
                original, before = all_tabs(), hits[dest]
                target = json.dumps(dest)
                if blank:
                    action = f'''const child=window.open('about:blank'); window.assigned=false;
                        setTimeout(()=>{{ child.location.href={target}; window.assigned=true }}, 350)'''
                else:
                    action = f'window.open({target})'
                click(tab, action=action)
                if blank:
                    until(lambda: js(tab, 'window.assigned'), 'Delayed blank destination never assigned')
                if allowed:
                    close_popup(original, dest)
                    assert hits[dest] == before + 1, ('Allowed popup', dest, before, hits[dest])
                else:
                    no_popup(original, dest, before)
                    owner = objreg.window_registry[tab.win_id].tabbed_browser
                    assert owner.widget.currentWidget() is tab, 'Denied popup changed the active tab'

            def click_under(allowed):
                visit(primary)
                ad = url(AD, f'click-under-{next(ids)}')
                intended = url(SOURCE, f'article-{next(ids)}')
                original = all_tabs()
                click(primary, intended, f'window.open({json.dumps(ad)})')
                loaded(primary, intended)
                assert hits[intended] == 1, 'Intended click was lost'
                if allowed:
                    close_popup(original, ad)
                    assert hits[ad] == 1
                else:
                    no_popup(original, ad, 0)

            def redirect(tab, dest, allowed, client=False):
                start = hop(SOURCE, dest, 'refresh' if client else 'hop')
                before = hits[dest]
                click(tab, start)
                until(lambda: hits[start] == 1, f'Initial click did not reach {start}')
                if allowed:
                    loaded(tab, dest)
                    assert hits[dest] == before + 1, ('Allowed redirect', dest)
                else:
                    QTest.qWait(300)
                    assert hits[dest] == before, ('Blocked redirect contacted server', dest)

            click_under(True)  # Off: prove Chromium itself permits this precise gesture.
            run('veto-on')
            click_under(False)
            visit(primary)
            popup(primary, url(AD, 'blank-ad'), False, blank=True)
            popup(primary, url(LOGIN, 'sign-in'), True, blank=True)
            popup(primary, url(LOGIN, 'authorize'), True)
            visit(primary, LOGIN)
            popup(primary, url(AD, 'other-opener'), True)  # No domain match.
            visit(primary)
            ordinary = url(AD, 'ordinary-link')
            click(primary, ordinary)
            loaded(primary, ordinary)  # Cross-origin link, not a redirect.
            visit(primary)
            receipt = url(SOURCE, 'receipt')
            payment = hop(PAY, receipt)
            checkout = hop(SOURCE, payment)
            click(primary, checkout)
            loaded(primary, receipt)
            assert all(hits[u] == 1 for u in (checkout, payment, receipt)), 'Payment chain incomplete'
            redirect(primary, url(AD, 'http-ad'), False)
            visit(primary)
            redirect(primary, url(AD, 'client-ad'), False, client=True)

            # Both tabs have the same opener origin. Only identity, event kind and
            # exact destination can distinguish the grant from these near misses.
            visit(primary)
            second_url = url(SOURCE, 'second-tab')
            run('open -t ' + second_url)
            second = until(lambda: next((t for t in tabs.widgets() if t is not primary), None),
                           'No sibling tab')
            loaded(second, second_url)
            exact = url(AD, 'offer?campaign=popup')
            tabs.widget.setCurrentWidget(primary)
            run('veto-allow-once ' + exact)
            popup(second, exact, False)
            popup(primary, exact + '-other', False)
            messages.clear()
            run('veto-why ' + exact + ' popup')
            assert any('grant' in text.lower() or 'once' in text.lower() or
                       'one-shot' in text.lower() for text in messages), messages
            popup(primary, exact, True)  # Neither :why nor either near miss consumed it.
            popup(primary, exact, False)
            run('veto-allow-once')  # Retry the actual last denial in this document.
            popup(primary, exact, True)
            popup(primary, exact, False)

            run('veto-allow-once ' + exact)
            visit(primary)  # Same origin and tab, new document.
            popup(primary, exact, False)
            run('veto-allow-once ' + exact)
            js(primary, 'window.beforeReload = true; void 0')
            run('reload')
            until(lambda: js(primary, 'document.title === "Arrival" && !window.beforeReload'),
                  'Opener document did not reload')
            popup(primary, exact, False)

            run('veto-allow-once ' + exact)
            redirect(primary, exact, False)  # A popup grant cannot authorize a redirect.
            exact = url(AD, 'offer?campaign=redirect')
            visit(primary)
            run('veto-allow-once ' + exact + ' redirect')
            redirect(primary, exact + '-other', False)
            # Re-arm on a known document; a denied redirect may show an error page.
            visit(primary)
            run('veto-allow-once ' + exact + ' redirect')
            redirect(second, exact, False)
            popup(primary, exact, False)
            redirect(primary, exact, True)
            visit(primary)
            redirect(primary, exact, False)

            visit(primary)
            probe = url(AD, 'state-probe')
            run('veto-pause')
            popup(primary, probe, True)
            redirect(primary, probe, True)
            visit(primary)
            run('veto-resume')
            popup(primary, probe, False)
            private_url = url(SOURCE, 'private')
            run('open --private ' + private_url)
            private = until(lambda: next((w for w in objreg.window_registry.values() if w.is_private), None),
                            'Private window did not open')
            ptab = private.tabbed_browser.widget.currentWidget()
            loaded(ptab, private_url)
            private_run = CommandRunner(private.win_id).run
            messages.clear()
            popup(ptab, probe, False)
            assert any(label.isVisible() and ':veto-allow-once' in label.text()
                       for label in private._messageview.findChildren(QLabel)), 'Missing private notice'
            private_run('veto-allow-once')
            popup(primary, probe, False)
            popup(ptab, probe, True)
            popup(ptab, probe, False)
            assert not any('veto' in text.lower() or AD in text for text in messages), messages
            run('set -t content.blocking.enabled true')
            popup(primary, probe, True)  # Stock takes precedence over the navigation hooks too.
            run('set -t content.blocking.enabled false')
            run('veto-allow-once ' + probe)
            run('veto-reload')
            popup(primary, probe, False)  # A grant cannot survive ruleset replacement.
            run(source_file(Path(os.environ['QUTE_TEST_CONFIG'])))
            popup(primary, probe, False)
            rules.write_text(f'||{LOGIN}^$popup,domain={SOURCE}\n')
            run('veto-reload')
            popup(primary, probe, True)
            popup(primary, url(LOGIN, 'after-reload'), False)
            run('veto-off')
            popup(primary, url(LOGIN, 'disabled'), True)
        report.write_text('Veto navigation: real clicks, popup tabs and redirect server counts agree.\nPASS\n')
    except BaseException:
        report.write_text(traceback.format_exc())
    finally:
        QTimer.singleShot(0, QApplication.instance().quit)


if 'config' in globals():
    from qutebrowser.qt.core import QTimer
    QTimer.singleShot(300, exercise)
elif __name__ == '__main__':
    os.environ['QTWEBENGINE_CHROMIUM_FLAGS'] = (
        os.environ.get('QTWEBENGINE_CHROMIUM_FLAGS', '') +
        ' --host-resolver-rules="MAP *.example.test 127.0.0.1, MAP *.other.test 127.0.0.1"'
        ' --proxy-bypass-list="*.example.test;*.other.test"')
    launch(__file__, __doc__)
