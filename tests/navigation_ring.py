"""Exercise the centered document loader in real offscreen QtWebEngine windows.

Run: python tests/navigation_ring.py [--config /path/to/config.py]
"""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
from threading import Event, Thread
import traceback

from workspaces import js, launch, source_file, until


@contextmanager
def delayed_site():
    # Don't send even the response headers until the UI test releases the
    # request. No fixed network latency, injected load signals or external URLs.
    gates = {path: (Event(), Event()) for path in
             ('first', 'redirect', 'linked', 'frame', 'background', 'cancel', 'failure', 'closing')}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            name = self.path.removeprefix('/')
            if name in gates:
                arrived, release = gates[name]
                arrived.set()
                release.wait()
            if name in ('failure', 'cancel', 'closing'):
                return  # Broken response for /failure; client already gone for the other two.
            if name == 'redirect':
                self.send_response(302)
                self.send_header('Location', '/linked')
                self.end_headers()
                return
            body = (f'<title>{name}</title><link rel="icon" href="data:,">'
                    '<a id="next" href="/redirect">Next</a><a id="hash" href="#section">Anchor</a>'
                    '<a id="inner" target="child" href="/frame">Frame</a><iframe name="child"></iframe>').encode()
            self.send_response(200)
            self.send_header('Content-Type', 'text/html')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'public, max-age=3600')
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass  # The client deliberately stopped or closed the tab.

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}/', gates
        finally:
            for _, release in gates.values():
                release.set()
            server.shutdown()
            thread.join()


def exercise():
    from PyQt6.QtTest import QSignalSpy
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.qt.core import QTimer, QUrl
    from qutebrowser.qt.widgets import QApplication
    from qutebrowser.utils import objreg

    report = Path(os.environ['QUTE_WORKSPACE_TEST']) / 'report'
    try:
        with delayed_site() as (site, gates):
            def arrived(path):
                until(gates[path][0].is_set, f'WebEngine never requested /{path}')

            def reply(path):
                gates[path][1].set()

            original = next(iter(objreg.window_registry.values()))
            until(original._zen_reload_ring.isHidden, 'Initial about:blank did not settle')
            CommandRunner(original.win_id).run('open -w ' + site + 'first')
            arrived('first')
            window = next(w for w in objreg.window_registry.values() if w is not original)
            run = CommandRunner(window.win_id).run
            browser = window.tabbed_browser
            tabs = browser.widget
            ring = window._zen_reload_ring
            tab = tabs.currentWidget()
            page = tab._widget.page()

            def centered():
                selected = tabs.currentWidget()
                return (ring.isVisible() and ring.mapTo(window, ring.rect().center()) ==
                        selected.mapTo(window, selected.rect().center()))

            def pending(path):
                arrived(path)
                until(centered, f'No centered ring before /{path} sent any content')

            def idle():
                until(ring.isHidden, 'Completed load left the ring visible')
                assert not ring.tick.isActive() and not ring.hold.isActive(), 'Idle ring timer'

            def loaded(title):
                until(lambda: page.title() == title and not page.isLoading(), f'Page {title} did not finish')
                idle()

            pending('first')  # First document in a new window, before any content.
            assert original._zen_reload_ring.isHidden(), 'Load leaked across windows'
            reply('first')
            loaded('first')

            js(tab, 'document.querySelector("#next").click()')  # Follow a real page link.
            pending('redirect')
            until(lambda: ring.age.elapsed() >= 40, 'Ring did not start before redirect')
            start = ring.age.msecsSinceReference()
            reply('redirect')
            pending('linked')
            assert ring.age.msecsSinceReference() == start, 'HTTP redirect restarted the animation'
            reply('linked')
            loaded('linked')

            js(tab, 'document.querySelector("#hash").click()')
            until(lambda: page.url().fragment() == 'section', 'Anchor did not navigate')
            assert ring.isHidden(), 'Same-document navigation showed the ring'
            js(tab, 'document.querySelector("#inner").click()')
            arrived('frame')
            assert ring.isHidden(), 'Child-frame navigation showed the ring'
            reply('frame')
            until(lambda: js(tab, 'frames["child"].document.title') == 'frame', 'Child frame did not finish')
            assert ring.isHidden()

            run('open ' + site + 'first')  # Fast repeat visit to a cacheable document.
            until(centered, 'Fast navigation never displayed feedback')
            loaded('first')

            bg = browser.tabopen(QUrl(site + 'background'), background=True)
            arrived('background')
            assert tabs.currentWidget() is tab and ring.isHidden(), 'Background load leaked into current tab'
            run(f'tab-split {tabs.indexOf(bg) + 1}')
            assert tabs.currentWidget() is tab and ring.isHidden(), 'Unfocused split pane showed a ring'
            run('split-focus')
            pending('background')
            assert tabs.currentWidget() is bg and bg.width() < tabs.width()
            # Feature-only config-source while the selected document is loading.
            previous = ring
            run(source_file(Path(os.environ['QUTE_TEST_CONFIG']).parent / 'ui/reload_ring.py'))
            ring = window._zen_reload_ring
            assert ring is not previous, 'Re-sourcing did not install the relocated ring'
            pending('background')
            run('split-focus')
            assert tabs.currentWidget() is tab and ring.isHidden(), 'Ring followed focus onto an idle pane'
            run('split-separate')

            run('open ' + site + 'cancel')
            pending('cancel')
            reply('background')
            until(lambda: not bg._widget.page().isLoading(), 'Background tab did not finish')
            assert centered(), 'Background completion hid foreground feedback'
            finished = QSignalSpy(page.loadFinished)
            run('stop')
            until(lambda: [False] in finished, 'Navigation did not stop')
            idle()
            reply('cancel')

            run('open ' + site + 'failure')
            pending('failure')
            failed = QSignalSpy(page.loadFinished)
            reply('failure')
            until(lambda: [False] in failed, 'Broken response did not fail')
            idle()

            run('open -t ' + site + 'closing')  # First document in a foreground tab.
            pending('closing')
            run('tab-close')
            assert ring.isHidden(), 'Closed tab left feedback over its successor'
            reply('closing')
        report.write_text('Native first loads, navigation, redirects, fast loads, focus, cancel and failure passed.\nPASS\n')
    except BaseException:
        report.write_text(traceback.format_exc())
    finally:
        QTimer.singleShot(0, QApplication.instance().quit)


if 'config' in globals():
    from qutebrowser.qt.core import QTimer
    QTimer.singleShot(300, exercise)
elif __name__ == '__main__':
    launch(__file__, __doc__)
