"""Exercise Veto's document rules in real, cross-origin QtWebEngine frames.

Run: python tests/veto_pages.py [--config /path/to/config.py]
"""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import count
import json
import os
from pathlib import Path
from threading import Thread
import traceback

from veto_toasts import veto_reply_text
from workspaces import js, launch, source_file, until


DOMAIN = 'edition.test'
TOP = 'www.' + DOMAIN
EXCEPT = 'reader.' + DOMAIN
EMBED = 'ads.embed.test'
PLAIN = 'plain.other.test'
FRAMES = (EXCEPT, EMBED, PLAIN)
HOSTS = (TOP, *FRAMES)
CONTEXTS = (*HOSTS, 'opaque')
TAG = '+js(set-attr, #probe, data-tag, true)'
METER = '+js(set-attr, #meter, data-tick, true)'
POLICY = f'''{EXCEPT}#@#.ad
{EXCEPT}#@#{TAG}
{DOMAIN}##.ad
{DOMAIN}##+js(remove-class, sponsored)
{DOMAIN}##{TAG}
{DOMAIN}##+js(set-attr, #probe, data-other, true)
{EMBED}##.ad
{EMBED}##{TAG}
{TOP}##+js(set-attr, #control, data-tick, true)
{TOP}##{METER}
{TOP}##{METER}
{DOMAIN}##{METER}
'''

# Each document measures its own computed style and DOM. The top page cannot
# inspect a child DOM across origins; each child answers via postMessage instead.
PAGE = '''<!doctype html><meta charset=utf-8><link rel=icon href="data:,">
<title>Veto page fixture</title><div class="ad" id="ad">Advertisement</div>
<div id="probe" class="sponsored">Article</div><div class="replacement">Replacement</div>
<write-meter id="control"></write-meter><write-meter id="meter"></write-meter>
<script>
// set-attr normally skips unchanged values. Reset the observed attribute
// synchronously so duplicate invocations produce two actual, countable writes.
customElements.define('write-meter', class extends HTMLElement {
    writes = 0;
    static get observedAttributes() { return ['data-tick']; }
    attributeChangedCallback(name, before, after) {
        if (after === 'true') { this.writes++; this.removeAttribute(name); }
    }
});
function sample(action) {
    if (action === 'insert') {
        const late = document.createElement('div');
        late.className = 'ad';
        document.body.append(late);
        // Same turn: a one-time sweep (or later mutation callback) isn't CSS.
        return getComputedStyle(late).display === 'none';
    }
    const probe = document.getElementById('probe');
    return {ad: getComputedStyle(document.getElementById('ad')).display === 'none',
        replacement: getComputedStyle(document.querySelector('.replacement')).display === 'none',
        sponsored: probe.classList.contains('sponsored'), tag: probe.getAttribute('data-tag'),
        other: probe.getAttribute('data-other')};
}
let batch = null;
function collect(sequence, action) {
    batch = {sequence, states: {[location.hostname]: sample(action)}};
    for (const frame of document.querySelectorAll('iframe')) {
        const origin = frame.hasAttribute('sandbox') ? '*' : new URL(frame.src).origin;
        frame.contentWindow.postMessage({sequence, action}, origin);
    }
}
addEventListener('message', e => {
    if (window !== parent && e.source === parent && ['inspect', 'insert'].includes(e.data?.action)) {
        parent.postMessage({sequence: e.data.sequence, state: sample(e.data.action)}, e.origin);
    } else if (window === parent && batch && e.data?.sequence === batch.sequence) {
        for (const frame of document.querySelectorAll('iframe')) {
            const url = new URL(frame.src);
            const opaque = frame.hasAttribute('sandbox');
            if (frame.contentWindow === e.source && e.origin === (opaque ? 'null' : url.origin)) {
                batch.states[opaque ? 'opaque' : url.hostname] = e.data.state;
            }
        }
    }
});
</script>'''


@contextmanager
def site():
    visits = count(1)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            host = self.headers['Host'].partition(':')[0]
            if (host, self.path) == (TOP, '/'):
                frames = ''.join(f'<iframe src="http://{h}:{self.server.server_port}/frame"></iframe>'
                                 for h in FRAMES)
                # Same resource as the positive EMBED control, but its sandbox
                # gives it an opaque origin. Only the fixture reporter needs JS.
                frames += (f'<iframe sandbox="allow-scripts" '
                           f'src="http://{EMBED}:{self.server.server_port}/frame"></iframe>')
            elif host in FRAMES and self.path == '/frame':
                frames = ''
            else:
                self.send_error(404)
                return
            body = f'{PAGE}<script>window.visit = {next(visits)};</script>{frames}'.encode()
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f'http://{TOP}:{server.server_port}/'
        finally:
            server.shutdown()
            thread.join()


def state(*, ad=False, replacement=False, sponsored=True, tag=None, other=None):
    return dict(ad=ad, replacement=replacement, sponsored=sponsored, tag=tag, other=other)


OFF = {context: state() for context in CONTEXTS}
ACTIVE = {TOP: state(ad=True, sponsored=False, tag='true', other='true'),
          EXCEPT: state(sponsored=False, other='true'),
          EMBED: state(ad=True, tag='true'), PLAIN: state(), 'opaque': state()}


def exercise():
    from PyQt6.QtTest import QTest
    from qutebrowser.api import cmdutils
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.qt.core import QTimer
    from qutebrowser.qt.widgets import QApplication
    from qutebrowser.utils import message, objreg, standarddir

    root = Path(os.environ['QUTE_WORKSPACE_TEST'])
    report = root / 'report'
    try:
        directory = Path(standarddir.config()).resolve()
        assert directory.is_relative_to(root.resolve() / 'profile'), directory
        rules = directory / 'veto.txt'
        rules.write_text(POLICY)
        window = next(iter(objreg.window_registry.values()))
        run = CommandRunner(window.win_id).run
        tab = window.tabbed_browser.widget.currentWidget()
        batches = count()
        messages = []
        message.global_bridge.show_message.connect(lambda info: messages.append(info.text))

        def explanation(runner, address, kind, rule, *terms, private=None):
            line = POLICY.splitlines().index(rule) + 1
            required = (*terms, f'veto.txt:{line}', rule)
            messages.clear()
            if private:
                private._messageview.clear_messages()
            runner(f'veto-why {address} {kind}')
            if private:
                text = veto_reply_text(private._messageview, require_details=True)
                assert all(t in text for t in required), (required, text)
                assert not messages, ('Private explanation reached global bridge', messages)
            else:
                assert any(all(t in text for t in required) for text in messages), (required, messages)

        def ready(target):
            return js(target, 'document.readyState === "complete" && window.visit')

        def reload(runner, target):
            previous = ready(target)
            runner('reload')
            until(lambda: (new := ready(target)) and new != previous,
                  f'Page did not reload (visit {previous})')

        def collect(target, action):
            number = next(batches)
            js(target, f'collect({number}, {json.dumps(action)}); void 0')
            return json.loads(until(lambda: js(target, f'''typeof batch !== 'undefined' && batch &&
                batch.sequence === {number} && Object.keys(batch.states).length === {len(CONTEXTS)} &&
                JSON.stringify(batch.states)'''), f'No complete cross-origin reply to {action}'))

        def expect(target, expected, stage):
            last = None

            def matches():
                nonlocal last
                last = collect(target, 'inspect')
                return last == expected

            try:
                until(matches, stage)
            except AssertionError as exc:
                raise AssertionError(f'{stage}: expected {expected}, got {last}') from exc

        def unchanged(command, expected):
            visit = ready(tab)
            run(command)
            QTest.qWait(160)  # Allow queued navigation and deferred DOM work to run.
            assert ready(tab) == visit, f':{command} replaced the document'
            expect(tab, expected, f':{command} changed the current document')

        with site() as url:
            run('set -t content.blocking.enabled false')
            run('open ' + url)
            until(lambda: ready(tab), 'Initial fixture did not load')
            expect(tab, OFF, 'Veto initially off')
            unchanged('veto-on', OFF)
            reload(run, tab)
            expect(tab, ACTIVE, 'Per-frame domain and exception decisions')

            def writes():
                return js(tab, '''[document.querySelector('#control').writes,
                                   document.querySelector('#meter').writes]''')

            baseline = writes()
            assert baseline[0] > 0 and baseline[0] == baseline[1], ('Initial invocations', baseline)
            assert collect(tab, 'insert') == {k: v['ad'] for k, v in ACTIVE.items()}, 'Dynamic CSS scope'
            until(lambda: writes()[0] > baseline[0], 'Control did not see appended element')
            observed = writes()
            assert observed[0] == observed[1], ('Overlapping rules ran more than once', observed)

            # The default remove-class disconnects after processing a mutation
            # at readyState complete (its idle timer has a 67ms deadline). Re-add
            # the class after the insertion above; no command should remove it.
            QTest.qWait(160)
            js(tab, 'document.querySelector("#probe").classList.add("sponsored"); void 0')
            QTest.qWait(160)
            readded = {**ACTIVE, TOP: {**ACTIVE[TOP], 'sponsored': True}}
            expect(tab, readded, 'One-shot remove-class finished')
            explanation(run, url, 'cosmetic', f'{DOMAIN}##.ad', 'apply')
            child_url = url.replace(TOP, EXCEPT) + 'frame'
            explanation(run, child_url, 'scriptlet', f'{EXCEPT}#@#{TAG}', 'except')
            expect(tab, readded, 'Explanations must not reapply rules')
            unchanged('veto-reload', readded)
            unchanged(source_file(Path(os.environ['QUTE_TEST_CONFIG'])), readded)
            reload(run, tab)
            expect(tab, ACTIVE, 'New document receives one-shot scriptlet again')

            changed = f'{TOP}##.replacement\n'
            rules.write_text(changed + f'{EXCEPT}##+js(not-a-library-scriptlet)\n')
            try:
                run('veto-reload')
            except cmdutils.CommandError:
                pass
            else:
                raise AssertionError('Invalid scriptlet accepted in ruleset replacement')
            reload(run, tab)
            expect(tab, ACTIVE, 'Invalid snapshot must preserve all previous page rules')

            rules.write_text(changed)
            unchanged('veto-reload', ACTIVE)
            reload(run, tab)
            replacement = {**OFF, TOP: state(replacement=True)}
            expect(tab, replacement, 'Good replacement becomes active on next document')
            rules.write_text(POLICY)
            unchanged('veto-reload', replacement)
            reload(run, tab)
            expect(tab, ACTIVE, 'Restored snapshot')

            unchanged('veto-pause', ACTIVE)
            reload(run, tab)
            expect(tab, OFF, 'Paused top must suppress all its frames')
            explanation(run, url, 'cosmetic', f'{DOMAIN}##.ad', 'inactive: site paused')
            run('open --private ' + url)
            private = until(lambda: next((w for w in objreg.window_registry.values() if w.is_private), None),
                            'No private window')
            ptab = private.tabbed_browser.widget.currentWidget()
            until(lambda: ready(ptab), 'Private fixture did not load')
            expect(ptab, ACTIVE, 'Regular pause must not affect the private profile')
            prun = CommandRunner(private.win_id).run
            explanation(prun, child_url, 'scriptlet', f'{EXCEPT}#@#{TAG}', 'except', private=private)
            expect(tab, OFF, 'Private activity must not unpause the regular window')
            prun('close')
            until(lambda: private not in objreg.window_registry.values(), 'Private window did not close')
            unchanged('veto-resume', OFF)
            reload(run, tab)
            expect(tab, ACTIVE, 'Resume and reload')

            run(f'set --temp -u {TOP} content.blocking.enabled true')
            reload(run, tab)
            expect(tab, OFF, 'Site-specific stock override must cover all frames')
            run(f'set --temp -u {TOP} content.blocking.enabled false')
            run('set --temp content.blocking.enabled true')
            reload(run, tab)
            expect(tab, OFF, 'Global stock override')
            run('set --temp content.blocking.enabled false')
            reload(run, tab)
            expect(tab, ACTIVE, 'Stock disabled again')
            unchanged('veto-off', ACTIVE)
            reload(run, tab)
            expect(tab, OFF, 'Disable and reload')

        report.write_text('Veto pages: frame-local CSS, scriptlets, exceptions and document lifecycle.\nPASS\n')
    except BaseException:
        report.write_text(traceback.format_exc())
    finally:
        QTimer.singleShot(0, QApplication.instance().quit)


if 'config' in globals():
    from qutebrowser.qt.core import QTimer
    QTimer.singleShot(300, exercise)
elif __name__ == '__main__':
    # The launcher proxies everything else to a dead loopback port.
    resolver = ', '.join(f'MAP {host} 127.0.0.1' for host in HOSTS)
    bypass = ';'.join(HOSTS)
    os.environ['QTWEBENGINE_CHROMIUM_FLAGS'] = (
        os.environ.get('QTWEBENGINE_CHROMIUM_FLAGS', '') +
        f' --host-resolver-rules="{resolver}" --proxy-bypass-list="{bypass}"')
    launch(__file__, __doc__)
