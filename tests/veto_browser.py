"""Compare stock host blocking and Veto on real loopback requests.

Run: python tests/veto_browser.py [--config /path/to/config.py]
"""
from collections import Counter
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import count
import json
import os
from pathlib import Path
import sys
from threading import Thread
import traceback

from veto_toasts import veto_reply_text
from workspaces import js, launch, source_file, until


_SVG = b'<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1"/>'


@contextmanager
def recording_site():
    hits = Counter()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            host = self.headers['Host'].split(':', 1)[0]
            hits[host, self.path] += 1
            page = self.path == '/'
            if page:
                mime = 'text/html'
                body = b'<title>Veto probes</title><link rel="icon" href="data:,">'
            elif self.path.endswith('.svg'):
                mime, body = 'image/svg+xml', _SVG
            else:
                mime, body = 'text/plain', self.path.encode('ascii')
            self.send_response(200)
            self.send_header('Content-Type', mime)
            self.send_header('Access-Control-Allow-Origin', '*')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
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
    from qutebrowser.api import cmdutils
    from qutebrowser.commands import cmdexc
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.components import hostblock
    from qutebrowser.config import config as settings
    from qutebrowser.config.configfiles import read_config_py, saved_sys_properties
    from qutebrowser.extensions import interceptors
    from qutebrowser.misc import objects
    from qutebrowser.qt.core import QTimer
    from qutebrowser.qt.widgets import QApplication
    from qutebrowser.utils import message, objreg, standarddir

    root = Path(os.environ['QUTE_WORKSPACE_TEST'])
    report = root / 'report'
    ads = 'ads.example.test'
    exception = 'ok.ads.example.test'
    near = 'notads.example.test'
    original = f'||{ads}^\n@@||{exception}^\n'
    try:
        directory = Path(standarddir.config()).resolve()
        assert directory.is_relative_to(root.resolve() / 'profile'), directory
        rules = directory / 'veto.txt'
        window = next(iter(objreg.window_registry.values()))
        run = CommandRunner(window.win_id).run
        tab = window.tabbed_browser.widget.currentWidget()
        messages = []
        message.global_bridge.show_message.connect(lambda info: messages.append(info.text))

        def feedback(command, *terms):
            messages.clear()
            run(command)
            assert any(all(term in text.lower() for term in terms) for text in messages), (
                command, terms, messages)

        def rejects(command):
            try:
                run(command)
            except cmdutils.CommandError:
                return
            raise AssertionError(f'Expected :{command} to fail')

        def command_surface():
            actions = ('status why on off reload pause resume allow-once subscriptions update '
                       'rollback observe observations adopt stock').split()
            assert {'veto-' + action for action in actions} <= objects.commands.keys()
            try:
                run('veto status')
            except cmdexc.NoSuchCommandError:
                pass
            else:
                raise AssertionError('Legacy :veto dispatcher still available')

        command_surface()
        feedback('veto-status unexpected-target', 'unrecognized arguments', 'unexpected-target')
        with recording_site() as (port, hits):
            ids = count()

            def origin(host):
                return f'http://{host}:{port}'

            def loaded(target, host):
                until(lambda: js(target, 'location.href') == origin(host) + '/' and
                      js(target, 'document.title') == 'Veto probes', f'Fixture unavailable: {host}')

            def visit(host):
                run('open ' + origin(host) + '/')
                loaded(tab, host)

            def probe(host, *, blocked, path=None, target=tab, image=False):
                if path is None:
                    path = f'/probe-{next(ids)}'
                url = json.dumps(origin(host) + path)
                before = hits[host, path]
                if image:
                    request = f'''const img = new Image();
                        img.onload = () => window.probeResult = 'decoded';
                        img.onerror = () => window.probeResult = 'network-error';
                        img.src = {url}; document.body.appendChild(img);'''
                    success = 'decoded'
                else:
                    request = f'''fetch({url}).then(r => r.text()).then(
                        body => window.probeResult = body,
                        () => window.probeResult = 'network-error');'''
                    success = _SVG.decode() if path.endswith('.svg') else path
                js(target, f'window.probeResult = null; (() => {{ {request} }})(); void 0')
                result = until(lambda: js(target, 'window.probeResult'), f'Pending request: {host}{path}')
                actual = result, hits[host, path] - before
                expected = ('network-error', 0) if blocked else (success, 1)
                assert actual == expected, (host, path, actual, expected)

            source = 'fixture.example.test'
            visit(source)
            feedback('veto-status', 'off')
            assert settings.val.content.blocking.enabled, 'Stock blocking was disabled at startup'
            run('set -t content.blocking.method hosts')
            (directory / 'blocked-hosts').write_text(ads + '\n')
            hostblock.host_blocker.read_hosts()  # Never :adblock-update; no downloads.
            rules.write_text(original)
            rejects('veto-on')
            assert settings.val.content.blocking.enabled, 'Veto changed the stock setting'
            probe(ads, blocked=True)
            probe(near, blocked=False)

            run('set -t content.blocking.enabled false')
            probe(ads, blocked=False)  # Same host and transport, neither blocker active.
            rules.write_text('')
            rejects('veto-on')
            rules.write_text(original)
            run('veto-on')
            probe(ads, blocked=True)
            probe('img.' + ads, blocked=True)
            probe(exception, blocked=False)
            probe(near, blocked=False)
            feedback('veto-why ' + exception, '@@||' + exception + '^')

            callbacks = len(interceptors._interceptors)
            # Simulate upgrading from a session with the former dispatcher.
            objects.commands['veto'] = objects.commands['veto-status']
            run(source_file(Path(os.environ['QUTE_TEST_CONFIG'])))
            command_surface()
            assert len(interceptors._interceptors) == callbacks, 'Config reload stacked interceptors'
            probe(ads, blocked=True)
            rules.write_text(f'||{near}^\n')
            run('veto-reload')
            probe(ads, blocked=False)  # A stale callback would still block this.
            probe(near, blocked=True)
            # Stock can be re-enabled globally or on just this first-party site.
            # It doesn't list `near`, so a hit proves Veto stood down.
            run('set --temp -u fixture.example.test content.blocking.enabled true')
            probe(near, blocked=False)
            run('set --temp -u fixture.example.test content.blocking.enabled false')
            run('set --temp content.blocking.enabled true')
            probe(near, blocked=False)
            run('set --temp content.blocking.enabled false')

            rules.write_text(f'||{ads}^\n||invalid host^\n')
            rejects('veto-reload')
            plugin = Path(os.environ['QUTE_TEST_CONFIG']).parent / 'veto/browser.py'
            with saved_sys_properties():
                sys.path.insert(0, str(plugin.parent.parent))
                try:
                    read_config_py(str(plugin), raising=True)
                except cmdutils.CommandError as exc:
                    assert 'veto.txt line 2' in str(exc), str(exc)
                else:
                    raise AssertionError('Re-source accepted an invalid ruleset')
            command_surface()
            feedback('veto-why ' + near, 'block', 'veto.txt:1')
            probe(ads, blocked=False)  # No partially applied candidate.
            probe(near, blocked=True)  # No loss of the last good snapshot.
            run('veto-off')
            assert not settings.val.content.blocking.enabled, 'Veto restored stock without consent'
            probe(near, blocked=False)
            rules.write_text(original)
            run('veto-on')  # Must reread the file, not resurrect the last snapshot.
            probe(near, blocked=False)
            probe(ads, blocked=True)

            foreign = 'assets.other.test'
            path_rule = '/campaign-'
            allow_rule = '@@/campaign-pass'
            typed_rule = f'/typed.svg$xmlhttprequest,domain={source}'
            third_rule = '/cross-party$third-party'
            first_rule = '/same-party$~third-party'
            network_rules = '\n'.join((path_rule, allow_rule, typed_rule, third_rule, first_rule)) + '\n'
            rules.write_text(network_rules)
            run('veto-reload')
            campaign, allowed, typed = '/campaign-banner', '/campaign-pass', '/typed.svg'
            campaign_url = origin(foreign) + campaign
            typed_url = origin(foreign) + typed
            messages.clear()
            probe(foreign, path=campaign, blocked=True)
            probe(foreign, path='/news', blocked=False)
            probe(foreign, path=allowed, blocked=False)
            probe(foreign, path=typed, blocked=True)
            probe(foreign, path=typed, image=True, blocked=False)
            assert not any('veto' in text.lower() for text in messages), messages
            feedback('veto-why ' + origin(foreign) + allowed, 'allow', 'veto.txt:2', allow_rule)
            for alias in ('xhr', 'xmlhttprequest'):
                feedback(f'veto-why {typed_url} {alias}', 'block', 'veto.txt:3', typed_rule)
            feedback(f'veto-why {typed_url} image', 'allow')

            sibling = 'assets.example.test'
            for host, third in ((sibling, False), (foreign, True)):
                probe(host, path='/cross-party', blocked=third)
                probe(host, path='/same-party', blocked=not third)
            visit(sibling)
            probe(foreign, path=typed, blocked=False)
            feedback(f'veto-why {typed_url} xhr', 'allow')
            visit(source)

            rules.write_text('/news\n/other$unknown-option\n')
            rejects('veto-reload')
            probe(foreign, path='/news', blocked=False)
            probe(foreign, path=campaign, blocked=True)
            rules.write_text(network_rules)

            js(tab, 'window.beforePause = document; void 0')
            run('veto-pause')
            probe(foreign, path=campaign, blocked=False)
            assert js(tab, 'window.beforePause === document'), 'Pause reloaded the page'
            feedback('veto-why ' + campaign_url, 'pause')
            run(source_file(Path(os.environ['QUTE_TEST_CONFIG'])))
            feedback('veto-status', 'pause')
            probe(foreign, path=campaign, blocked=False)
            visit('child.' + source)
            probe(foreign, path=campaign, blocked=True)  # Pause is not inherited by subdomains.
            visit(source)
            probe(foreign, path=campaign, blocked=False)

            run('open --private ' + origin(source) + '/')
            private = until(lambda: next((w for w in objreg.window_registry.values() if w.is_private), None),
                            'Private window not created')
            ptab = private.tabbed_browser.widget.currentWidget()
            prun = CommandRunner(private.win_id).run
            loaded(ptab, source)
            probe(foreign, path=campaign, target=ptab, blocked=True)
            js(tab, 'window.beforeResume = document; void 0')
            run('veto-resume')
            probe(foreign, path=campaign, blocked=True)
            assert js(tab, 'window.beforeResume === document'), 'Resume reloaded the page'

            def private_feedback(command, *terms):
                private._messageview.clear_messages()
                messages.clear()
                prun(command)
                text = veto_reply_text(private._messageview).lower()
                assert all(term in text for term in terms), (command, terms, text)
                assert not messages, ('Private command reached global bridge', command, messages)

            private_feedback('veto-why ' + campaign_url, 'block', 'veto.txt:1', path_rule)
            private_feedback('veto-pause', 'pause')
            private_feedback('veto-status', source, 'paused')
            private_feedback('veto-why ' + campaign_url, 'pause')
            probe(foreign, path=campaign, target=ptab, blocked=False)
            probe(foreign, path=campaign, blocked=True)
            feedback('veto-status', source, 'not paused')
            feedback('veto-why ' + campaign_url, 'block', 'veto.txt:1', path_rule)
            private_feedback('veto-resume', 'resum')
            probe(foreign, path=campaign, target=ptab, blocked=True)
        report.write_text('Stock hosts and Veto: real fetch outcomes and server counts agree.\nPASS\n')
    except BaseException:
        report.write_text(traceback.format_exc())
    finally:
        QTimer.singleShot(0, QApplication.instance().quit)


if 'config' in globals():
    from qutebrowser.qt.core import QTimer
    QTimer.singleShot(300, exercise)
elif __name__ == '__main__':
    # launch() proxies other hosts to a dead loopback port. Bypass only the
    # synthetic domains, which Chromium resolves directly to our local server.
    os.environ['QTWEBENGINE_CHROMIUM_FLAGS'] = (
        os.environ.get('QTWEBENGINE_CHROMIUM_FLAGS', '') +
        ' --host-resolver-rules="MAP *.example.test 127.0.0.1, MAP *.other.test 127.0.0.1"'
        ' --proxy-bypass-list="*.example.test;*.other.test"')
    launch(__file__, __doc__)
