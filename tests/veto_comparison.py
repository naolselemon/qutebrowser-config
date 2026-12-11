"""Compare sole Veto enforcement with qutebrowser's hosts and Brave backends.

Run: python tests/veto_comparison.py [--config /path/to/config.py]
Requires a qutebrowser-usable python-adblock binding; no fallback or downloads.
Scores describe this labeled loopback corpus, not the public web or full Brave browser.
"""
import argparse
from collections import Counter
from itertools import count
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
import traceback

from workspaces import js, source_file, until


SHOP = 'shop.example.test'
ACCOUNT = 'account.example.test'
TRACKER = 'tracker.other.test'
SHARED = 'service.other.test'
HOSTS = (SHOP, ACCOUNT, TRACKER, SHARED)
NETWORK = (f'||{TRACKER}^', '/meter-event$xmlhttprequest',
           f'@@/meter-event$xmlhttprequest,domain={ACCOUNT}', '/advert-only$document')
POPUP = f'/offer$popup,domain={SHOP}'
REDIRECT = f'/offer$redirect,domain={SHOP}'
# Stock Brave gets native popup syntax AND the generally blockable document rule.
# ABP $redirect=resource substitutes a response: it is not a redirect-event type.
# Neither hosts nor a stock network filter can distinguish the two contextual /offer
# navigations from the legitimate link to the identical document on the same page.
UNWANTED = ('tracker host', 'meter XHR', 'advert document redirect', 'offer popup', 'offer redirect')
LEGITIMATE = ('account XHR exception', 'direct offer link', 'login popup', 'payment redirect')
PAGE = '''<!doctype html><meta charset="utf-8"><title>Fixture</title><link rel="icon" href="data:,">
<style>body{margin:0}a{display:block;width:180px;height:70px}</style><a id="go" href="#">Continue</a>'''


@contextmanager
def site():
    hits = Counter()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            host = self.headers['Host'].split(':', 1)[0]
            if host not in HOSTS:
                self.send_error(400)
                return
            hits[host, self.path] += 1
            port = self.server.server_port
            hops = {'/checkout': (SHARED, '/settle'), '/settle': (SHOP, '/receipt'),
                    '/promotion': (SHARED, '/offer'), '/sponsor': (SHARED, '/advert-only')}
            page = PAGE
            if self.path in hops:
                destination, path = hops[self.path]
                self.send_response(302)
                self.send_header('Location', f'http://{destination}:{port}{path}')
                page = ''
            else:
                self.send_response(200)
                if self.path == '/login':
                    page += f'''<script>go.onclick = event => {{ event.preventDefault();
                        if(event.isTrusted) window.opener.postMessage('authorized', 'http://{SHOP}:{port}');
                    }};</script>'''
            body = page.encode()
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Access-Control-Allow-Origin', '*')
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
            yield server.server_port, hits
        finally:
            server.shutdown()
            thread.join()


def traffic(tabs, run, port, hits):
    """Return actual per-case completion, not a prediction from any matcher."""
    from PyQt6.QtTest import QTest
    from qutebrowser.qt.core import QPoint, Qt

    primary = tabs.widget.currentWidget()
    results = {}
    visits = count()

    def url(host, path):
        return f'http://{host}:{port}{path}'

    def arrived(tab, dest):
        return (tab.url().toString() == dest and not tab._widget.page().isLoading()
                and js(tab, 'document.title === "Fixture" && location.href') == dest)

    def visit(host=SHOP):
        tabs.widget.setCurrentWidget(primary)
        dest = url(host, f'/start?visit={next(visits)}')
        run('open ' + dest)
        until(lambda: arrived(primary, dest), dest)

    def click(tab):
        tabs.widget.setCurrentWidget(tab)
        assert js(tab, 'document.elementFromPoint(20,20) === document.querySelector("#go")')
        view = tab._widget
        target = view.focusProxy()
        QTest.mouseClick(target, Qt.MouseButton.LeftButton, pos=target.mapFrom(view, QPoint(20, 20)))

    def fetch(host, path):
        before = hits[host, path]
        dest = json.dumps(url(host, path))
        js(primary, f'''window.finished = ''; fetch({dest}).then(r => r.text()).then(
            body => window.finished = body.includes('<title>Fixture</title>') ? 'ok' : 'bad body',
            () => window.finished = 'error'); void 0''')
        status = until(lambda: js(primary, 'window.finished'), f'Fetch pending: {dest}')
        count = hits[host, path] - before
        assert (status, count) in (('ok', 1), ('error', 0)), (dest, status, count)
        return {'completed': status == 'ok', 'hits': [count]}

    def navigate(chain):
        # Observe Qt's terminal navigation signal, including rejected redirect hops.
        visit()
        before = [hits[key] for key in chain]
        finish = []
        page = primary._widget.page()
        js(primary, f'document.querySelector("#go").href = {json.dumps(url(*chain[0]))}; void 0')
        record_finish = finish.append
        page.loadFinished.connect(record_finish)
        try:
            click(primary)
            until(lambda: bool(finish), f'Navigation did not finish: {chain}')
        finally:
            page.loadFinished.disconnect(record_finish)
        counts = [hits[key] - old for key, old in zip(chain, before)]
        assert all(n in (0, 1) for n in counts), (chain, counts)
        completed = all(counts) and finish[-1] and arrived(primary, url(*chain[-1]))
        # A failed render after contacting the unwanted endpoint isn't prevention.
        return {'completed': bool(completed), 'hits': counts}

    def popup(path, *, login=False):
        visit()
        dest = url(SHARED, path)
        before = hits[SHARED, path]
        finished = {}

        def watch(tab, _index):
            finished[tab] = []
            tab._widget.page().loadFinished.connect(finished[tab].append)

        js(primary, f'''window.authorized = false; window.issued = false;
            window.onmessage = e => {{ if(e.origin === {json.dumps(url(SHARED, ''))} &&
                e.source === window.child && e.data === 'authorized') window.authorized = true }};
            document.querySelector('#go').onclick = e => {{ e.preventDefault(); if(e.isTrusted) {{
                window.child = window.open({json.dumps(dest)}); window.issued = true }} }}; void 0''')
        tabs.new_tab.connect(watch)
        try:
            click(primary)
            until(lambda: js(primary, 'window.issued'), 'Trusted popup gesture not delivered')

            def settled():
                live = set(tabs.widgets()) - {primary}
                if not live:
                    return js(primary, '!window.child || window.child.closed') or bool(finished)
                assert len(live) == 1, ('Unexpected extra tabs', len(live))
                tab, = live
                # Ignore an initial about:blank document; it is not the requested popup.
                return bool(finished.get(tab)) and (not finished[tab][-1] or arrived(tab, dest))

            until(settled, f'Popup neither closed nor loaded: {dest}')
        finally:
            tabs.new_tab.disconnect(watch)
        children = set(tabs.widgets()) - {primary}
        count = hits[SHARED, path] - before
        assert count in (0, 1), (dest, count)
        completed = False
        if children:
            child, = children
            completed = count == 1 and arrived(child, dest)
            if login and completed:
                click(child)  # The real cross-origin login window replies to its own opener.
                completed = bool(until(lambda: js(primary, 'window.authorized'), 'No login callback'))
            tabs.widget.setCurrentWidget(child)
            run('tab-close')
            until(lambda: set(tabs.widgets()) == {primary}, 'Popup did not close')
        return {'completed': completed, 'hits': [count], 'left_popup': bool(children)}

    visit()
    results['tracker host'] = fetch(TRACKER, '/pixel')
    results['meter XHR'] = fetch(SHARED, '/meter-event')
    visit(ACCOUNT)
    results['account XHR exception'] = fetch(SHARED, '/meter-event')
    results['advert document redirect'] = navigate(((SHOP, '/sponsor'), (SHARED, '/advert-only')))
    results['offer popup'] = popup('/offer')
    results['offer redirect'] = navigate(((SHOP, '/promotion'), (SHARED, '/offer')))
    results['direct offer link'] = navigate(((SHARED, '/offer'),))
    results['login popup'] = popup('/login', login=True)
    results['payment redirect'] = navigate(((SHOP, '/checkout'), (SHARED, '/settle'), (SHOP, '/receipt')))
    return results


def exercise():
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.components import braveadblock, hostblock
    from qutebrowser.config import config as settings
    from qutebrowser.qt.core import QTimer
    from qutebrowser.qt.widgets import QApplication
    from qutebrowser.utils import objreg, standarddir

    root = Path(os.environ['VETO_TRIAL'])
    backend = root.name
    report = root / 'results'
    try:
        directory = Path(standarddir.config()).resolve()
        assert directory == root / 'profile/config', directory
        window = next(iter(objreg.window_registry.values()))
        run = CommandRunner(window.win_id).run
        run('veto-off')
        run('set -t tabs.tabs_are_windows false')
        run('set -t content.blocking.enabled false')
        if backend == 'Brave' and braveadblock.ad_blocker is None:
            report.write_text(json.dumps({'unavailable': 'no qutebrowser-usable python-adblock binding'}))
            return
        with site() as (port, hits):
            def trial():
                return traffic(window.tabbed_browser, run, port, hits)

            baseline = trial()
            assert all(result['completed'] for result in baseline.values()), ('Unfiltered control', baseline)
            if backend == 'Veto':
                (directory / 'veto.txt').write_text('\n'.join((*NETWORK, POPUP, REDIRECT)) + '\n')
                run('veto-on')
            else:
                method = {'hosts': 'hosts', 'Brave': 'adblock'}[backend]
                run('set -t content.blocking.method ' + method)
                if backend == 'hosts':
                    (directory / 'blocked-hosts').write_text(TRACKER + '\n')
                    hostblock.host_blocker.read_hosts()
                else:
                    policy = directory / 'fixture-filters.txt'
                    policy.write_text('\n'.join((*NETWORK, POPUP)) + '\n')
                    settings.instance.set_obj('content.blocking.adblock.lists', [policy.as_uri()])
                    assert [u.toLocalFile() for u in settings.val.content.blocking.adblock.lists] == [str(policy)]
                    # Use the real stock update path, with a file://-only local list.
                    braveadblock.ad_blocker.adblock_update()
                run('set -t content.blocking.enabled true')
                assert hostblock.host_blocker.enabled == (backend == 'hosts')
                if braveadblock.ad_blocker is not None:
                    assert braveadblock.ad_blocker.enabled == (backend == 'Brave')
            report.write_text(json.dumps(trial()))
    except BaseException:
        report.write_text(traceback.format_exc())
    finally:
        QTimer.singleShot(0, QApplication.instance().quit)


def compare():
    here = Path(__file__).resolve()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=here.parents[1] / 'config/config.py')
    conf = parser.parse_args().config.resolve()
    scores = {}
    flags = (' --proxy-server=http://127.0.0.1:9 --host-resolver-rules="' +
             ', '.join(f'MAP {host} 127.0.0.1' for host in HOSTS) +
             '" --proxy-bypass-list="' + ';'.join(HOSTS) + '"')
    with TemporaryDirectory(prefix='qute-veto-comparison-') as tmp:
        for backend in ('hosts', 'Brave', 'Veto'):
            root = Path(tmp).resolve() / backend
            root.mkdir()
            env = dict(os.environ, QT_QPA_PLATFORM='offscreen', QT_OPENGL='software',
                       QT_QUICK_BACKEND='software', VETO_TRIAL=str(root), XDG_STATE_HOME=str(root / 'state'),
                       QTWEBENGINE_CHROMIUM_FLAGS=os.environ.get('QTWEBENGINE_CHROMIUM_FLAGS', '') + flags)
            process = subprocess.run([
                'qutebrowser', '--basedir', str(root / 'profile'), '--config-py', str(conf),
                '--no-err-windows', '--override-restore', 'about:blank', ':' + source_file(here),
            ], env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=35)
            report = root / 'results'
            text = report.read_text() if report.exists() else 'No fixture results.'
            if process.returncode or not text.startswith('{') or 'Traceback (most recent call last)' in process.stdout:
                raise SystemExit(f'{backend}: {text}\n{process.stdout}')
            results = json.loads(text)
            if 'unavailable' in results:
                print(f'{backend}: UNAVAILABLE ({results["unavailable"]}); no score')
                continue
            assert set(results) == set(UNWANTED + LEGITIMATE), results
            for case in ('advert document redirect', 'offer redirect'):
                assert results[case]['hits'][0] == 1, ('Redirect never initiated', case, results[case])
            denied = [key for key in UNWANTED if not results[key]['hits'][-1] and
                      not results[key].get('left_popup')]
            broken = [key for key in LEGITIMATE if not results[key]['completed']]
            scores[backend] = len(denied), len(broken)
            print(f'{backend}: unwanted prevented {len(denied)}/{len(UNWANTED)} ({", ".join(denied) or "none"}); '
                  f'legitimate broken {len(broken)}/{len(LEGITIMATE)} ({", ".join(broken) or "none"})')
            print('  server hits (redirect hops in order): ' + '; '.join(
                f'{case}={"/".join(map(str, results[case]["hits"]))}' for case in UNWANTED + LEGITIMATE))
            # A stock backend which failed to load its list cannot establish a fair baseline.
            if backend in ('hosts', 'Brave') and ('tracker host' not in denied or
                    (backend == 'Brave' and 'meter XHR' not in denied)):
                raise SystemExit(f'Invalid {backend} baseline: common network filters not effective.')
    if 'Brave' not in scores:
        raise SystemExit('Comparison incomplete: Brave was not tested; sole-enforcement gate NOT PASSED.')
    if scores['Veto'][1] or scores['Veto'][0] <= max(scores[b][0] for b in ('hosts', 'Brave')):
        raise SystemExit('FAIL: Veto requires a gain over both baselines and zero broken legitimate flows.')
    print('PASS: Veto improved prevention over both stock backends without a broken fixture flow.')


if 'config' in globals():
    from qutebrowser.qt.core import QTimer
    QTimer.singleShot(300, exercise)
elif __name__ == '__main__':
    compare()
