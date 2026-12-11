"""Install, reject, restart and roll back Veto lists in a disposable profile.

Run: python tests/veto_recovery.py [--config /path/to/config.py]
"""
import argparse
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
import traceback

from veto_browser import recording_site
from workspaces import js, source_file, until


HOST = 'fixture.example.test'
FAILURE = ('fail', 'reject', 'error', 'invalid', 'unsupported', '503')


def local(version):
    return f'/local-{version}\n@@/{version}-asset-allowed\n'


def published(version):
    return f'[Adblock Plus 2.0]\n/{version}-asset\n'


@contextmanager
def publisher():
    # Once updates have exhausted the queue, the publisher cannot supply a
    # recovery copy. Leave it listening so even a failed re-fetch is observable.
    responses = iter(((200, published('first')), (200, published('second')),
                      (200, published('partial') + '/bad$unsupported-option\n'),
                      (503, published('error-body'))))
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            unavailable = (503, '')
            status, text = next(responses, unavailable) if self.path == '/list' else unavailable
            body = text.encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', 'text/plain; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
        thread.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}', requests
        finally:
            server.shutdown()
            thread.join()


def exercise():
    from qutebrowser.api import cmdutils
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.qt.core import QTimer
    from qutebrowser.qt.widgets import QApplication, QLabel
    from qutebrowser.utils import message, objreg, standarddir

    root = Path(os.environ['QUTE_WORKSPACE_TEST'])
    phase = os.environ['VETO_RECOVERY_PHASE']
    report = root / 'report'
    try:
        directory = Path(standarddir.config()).resolve()
        assert directory == (root / 'profile/config').resolve(), directory
        window = next(iter(objreg.window_registry.values()))
        tab = window.tabbed_browser.widget.currentWidget()
        run = CommandRunner(window.win_id).run
        messages = []
        message.global_bridge.show_message.connect(lambda info: messages.append(info.text.lower()))

        def reply(command):
            start = len(messages)
            run(command)
            return '\n'.join(messages[start:])

        with recording_site() as (port, hits):
            origin = f'http://{HOST}:{port}'
            run('open ' + origin + '/')
            until(lambda: js(tab, 'document.title') == 'Veto probes', 'Probe origin did not load')

            def probe(path, *, blocked):
                before = hits[HOST, path]
                js(tab, 'window.vetoProbe = null; fetch(' + json.dumps(path) +
                   ', {cache:"no-store"}).then(r => r.text()).then('
                   'text => window.vetoProbe = text, () => window.vetoProbe = "denied"); void 0')
                result = until(lambda: js(tab, 'window.vetoProbe'), 'Pending probe: ' + path)
                actual = result, hits[HOST, path] - before
                expected = ('denied', 0) if blocked else (path, 1)
                assert actual == expected, (phase, path, actual, expected)

            def why(path):
                return reply(f'veto-why {origin}{path} xhr')

            def installed(version):
                remote = f'/{version}-asset'
                old = 'first' if version == 'second' else 'second'
                for path, action, source, rule in (
                        (remote, 'block', 'fixture:2', remote),
                        (remote + '-allowed', 'allow', 'veto.txt:2', '@@' + remote + '-allowed'),
                        ('/local-' + version, 'block', 'veto.txt:1', '/local-' + version)):
                    reason = why(path)
                    assert all(s in reason for s in (action, source, rule)), (phase, path, reason)
                    probe(path, blocked=action == 'block')
                probe(f'/{old}-asset', blocked=False)
                probe('/local-' + old, blocked=False)
                status = reply('veto-subscriptions')
                assert 'fixture' in status, status

            def publish_and_wait(command, version):
                run(command)
                path = f'/{version}-asset'
                until(lambda: 'fixture:2' in why(path), 'No accepted list: ' + path)

            def reject_update():
                start = len(messages)
                run('veto-update')
                until(lambda: any(term in text for text in messages[start:] for term in FAILURE),
                      'No failure notice for rejected update')
                status = reply('veto-subscriptions')
                assert 'fixture' in status and any(term in status for term in FAILURE), status
                installed('second')
                for path in ('/partial-asset', '/error-body-asset', '/unpublished-local'):
                    probe(path, blocked=False)

            if phase == 'install':
                assert 'veto off; stock blocking on' in reply('veto-status')
                publish_and_wait('veto-update', 'first')  # No mid-session switch.
                probe('/first-asset', blocked=False)
                run('veto-adopt')
                installed('first')
                (directory / 'veto.txt').write_text(local('second'))
                publish_and_wait('veto-update', 'second')
                installed('second')
                (directory / 'veto.txt').write_text('/unpublished-local\n')
                reject_update()  # Valid prefix, unsupported option on the last line.
                reject_update()  # An HTTP error body is not a subscription.

                run('open --private about:blank')
                private = until(lambda: next((w for w in objreg.window_registry.values() if w.is_private), None),
                                'Private window did not open')
                try:
                    CommandRunner(private.win_id).run('veto-update')
                except cmdutils.CommandError as exc:
                    assert 'private' in str(exc).lower(), exc
                else:
                    until(lambda: any('private' in label.text().lower() and label.isVisible()
                                      for label in private._messageview.findChildren(QLabel)),
                          'No private-window rejection')
            elif phase in ('stock', 'unusable'):
                assert 'veto off; stock blocking on' in reply('veto-status')
                probe('/first-asset', blocked=False)
                if phase == 'stock':
                    run(f'set -t -u {HOST} content.blocking.enabled false')
                    try:
                        run('veto-adopt')
                    except cmdutils.CommandError as exc:
                        assert 'site-specific' in str(exc), exc
                    else:
                        raise AssertionError('Took over with an explicit stock site override')
                    run(f'config-unset -t -u {HOST} content.blocking.enabled')
                    run('veto-adopt')
                    installed('first')
            else:
                version = 'second' if phase == 'rollback' else 'first'
                assert 'veto on; stock blocking off' in reply('veto-status')
                installed(version)
                if phase == 'rollback':
                    publish_and_wait('veto-rollback', 'first')
                    installed('first')
                else:
                    run('veto-observe')  # Restore the native setting that Veto took over.
                    assert 'observe only; stock blocking on' in reply('veto-status')
                    probe('/first-asset', blocked=False)
                    run('veto-stock')
                    assert 'veto off; stock blocking on' in reply('veto-status')
        report.write_text('PASS\n')
    except BaseException:
        report.write_text(traceback.format_exc())
    finally:
        QTimer.singleShot(0, QApplication.instance().quit)


def launch_phases():
    here = Path(__file__).resolve()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=here.parents[1] / 'config/config.py')
    conf = parser.parse_args().config.resolve()
    from contextlib import closing
    import sqlite3
    with (TemporaryDirectory(prefix='qute-veto-recovery-') as tmp, publisher() as (origin, requests),
          recording_site() as (startup_port, startup_hits)):
        root = Path(tmp)
        profile = root / 'profile'
        directory = profile / 'config'
        directory.mkdir(parents=True)
        manifest = directory / 'veto-sources.txt'
        manifest.write_text(f'fixture {origin}/list\n')
        rules = directory / 'veto.txt'
        rules.write_text(local('first'))
        env = dict(os.environ, QT_QPA_PLATFORM='offscreen', QT_OPENGL='software',
                   QT_QUICK_BACKEND='software', QUTE_WORKSPACE_TEST=tmp,
                   XDG_STATE_HOME=str(root / 'state'), QUTE_TEST_CONFIG=str(conf))
        env['QTWEBENGINE_CHROMIUM_FLAGS'] = (
            env.get('QTWEBENGINE_CHROMIUM_FLAGS', '') + ' --proxy-server=http://127.0.0.1:9'
            f' --host-resolver-rules="MAP {HOST} 127.0.0.1" --proxy-bypass-list="{HOST}"')
        report = root / 'report'
        for phase in ('install', 'rollback', 'recovered', 'stock', 'unusable'):
            if phase == 'unusable':
                # Neither cached generation can be verified. The first navigation
                # must now reach the server under stock, not a stale Veto handler.
                with closing(sqlite3.connect(profile / 'data/veto/subscriptions.sqlite3')) as db, db:
                    db.execute("UPDATE sources SET body=x'00'")
            version = 'second' if phase == 'rollback' else 'first'
            first_path = f'/{version}-asset-startup-{phase}'
            if phase == 'rollback':
                rules.write_text('||invalid host^\n')
                manifest.write_text(f'changed {origin}/unavailable\n')
            report.unlink(missing_ok=True)
            process = subprocess.run([
                'qutebrowser', '--basedir', str(profile), '--config-py', str(conf),
                '--no-err-windows', '--override-restore', f'http://{HOST}:{startup_port}{first_path}',
                ':' + source_file(here),
            ], env=dict(env, VETO_RECOVERY_PHASE=phase), stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, timeout=35)
            text = report.read_text() if report.exists() else 'No test result.'
            if process.returncode or text != 'PASS\n' or 'Traceback (most recent call last)' in process.stdout:
                raise SystemExit(f'{phase}: {text}\n{process.stdout}')
            assert requests == ['/list'] * 4, (phase, requests)
            assert startup_hits[HOST, first_path] == int(phase not in ('rollback', 'recovered')), phase
    print('Veto: verified updates, rejection, offline recovery and durable rollback.\nPASS')


if 'config' in globals():
    from qutebrowser.qt.core import QTimer
    QTimer.singleShot(300, exercise)
elif __name__ == '__main__':
    launch_phases()
