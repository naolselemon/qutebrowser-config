"""Exercise observe mode and its privacy boundary with real offscreen Qt profiles.

Run: python tests/veto_observe.py [--config /path/to/config.py]
"""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
import traceback
from urllib.parse import urlencode
from uuid import uuid4

from veto_navigation import AD, LOGIN, PAY, SOURCE, site
from veto_toasts import veto_reply_text
from workspaces import js, source_file, until


POLICY = f'''/observe-pixel$xmlhttprequest
||{LOGIN}^$popup
||{PAY}^$redirect
{SOURCE}###go
{SOURCE}##+js(set-attr, #go, data-veto-tag, true)
'''
LINE = re.compile(r'\bveto\.txt:(\d+)\b')


def exercise():
    from PyQt6.QtTest import QTest
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.components import hostblock
    from qutebrowser.config import config as settings
    from qutebrowser.qt.core import QPoint, Qt, QTimer
    from qutebrowser.qt.widgets import QApplication, QLabel
    from qutebrowser.utils import message, objreg, standarddir

    root = Path(os.environ['QUTE_WORKSPACE_TEST'])
    report = root / 'report'
    marker = os.environ['OBSERVE_CANARY']
    try:
        directory = Path(standarddir.config()).resolve()
        assert directory == (root / 'profile/config').resolve(), directory
        window = next(iter(objreg.window_registry.values()))
        tab = window.tabbed_browser.widget.currentWidget()
        run = CommandRunner(window.win_id).run
        messages = []
        message.global_bridge.show_message.connect(messages.append)

        def reply(command):
            start = len(messages)
            run(command)
            text = '\n'.join(info.text for info in messages[start:]).lower()
            assert text, f'No reply to :{command}'
            return text

        def observations():
            text = reply('veto-observations')
            assert marker not in text and 'regular-canary' not in text and 'http://' not in text, text
            return text

        assert 'off' in reply('veto-status')
        if os.environ['OBSERVE_PHASE'] == 'restart':
            run('veto-observe')
            assert not LINE.search(observations()), 'Observations survived browser restart'
            report.write_text('PASS\n')
            return

        run('set -t content.blocking.method hosts')
        run('set -t content.blocking.enabled true')
        run('set -t content.javascript.can_open_tabs_automatically true')
        run('set -t tabs.tabs_are_windows false')
        (directory / 'blocked-hosts').write_text(AD + '\n')
        hostblock.host_blocker.read_hosts()  # Local file only; no subscriptions or adblock update.
        run('veto-observe')
        assert settings.val.content.blocking.enabled and settings.val.content.blocking.method == 'hosts'
        assert 'observe' in reply('veto-status')

        with site() as (port, hits):
            def url(host, path):
                return f'http://{host}:{port}/{path}'

            def loaded(target, dest):
                # A cross-origin commit retires the old renderer. Do not send
                # runJavaScript to that renderer while Chromium is replacing it.
                until(lambda: target.url().toString() == dest and not target._widget.page().isLoading()
                      and js(target, 'document.readyState === "complete" && '
                             'document.title === "Arrival" && location.href') == dest,
                      'Fixture document did not arrive: ' + dest)

            def fetch(target, dest, *, blocked=False):
                before = hits[dest]
                # no-cors also permits the cross-origin stock-host control. On our
                # same-origin probes require the actual response body, not a JS echo.
                js(target, f'''window.received = null; fetch({json.dumps(dest)}, {{mode:'no-cors'}})
                    .then(async r => window.received = r.type === 'opaque' ||
                        (r.ok && (await r.text()).includes('<title>Arrival</title>')) ? 'ok' : 'bad body',
                        () => window.received = 'network-error'); void 0''')
                result = until(lambda: js(target, 'window.received'), 'Pending fetch: ' + dest)
                assert (result, hits[dest] - before) == (('network-error', 0) if blocked else ('ok', 1)), (
                    dest, result, hits[dest] - before)

            def click(target, action):
                page = target._widget.page()
                assert not any(owner.scripts().find('veto-page-filters') for owner in (page, page.profile())), (
                    'Observe installed the enforcing document script')
                view = target._widget
                assert js(target, f'''(() => {{ const a = document.querySelector('#go');
                    a.onclick = e => {{e.preventDefault(); if (e.isTrusted) {{ {action} }} }};
                    return document.elementFromPoint(20,20) === a && !a.hasAttribute('data-veto-tag')
                }})()'''), 'Veto hid or modified the fixture link in observe mode'
                focus = view.focusProxy()
                QTest.mouseClick(focus, Qt.MouseButton.LeftButton, pos=focus.mapFrom(view, QPoint(20, 20)))

            def login_and_checkout(owner, target, tag):
                # Both destinations match real block rules. A login tab must load,
                # and after returning from login the 302 checkout must reach a receipt.
                browser = owner.tabbed_browser
                browser.widget.setCurrentWidget(target)
                original = set(browser.widgets())
                login = url(LOGIN, 'sign-in?' + tag)
                click(target, f'window.open({json.dumps(login)})')
                popup = until(lambda: next((t for t in browser.widgets() if t not in original and
                                            t.url().toString() == login), None), 'Missing login popup')
                loaded(popup, login)
                assert hits[login] == 1
                browser.widget.setCurrentWidget(popup)
                CommandRunner(owner.win_id).run('tab-close')
                until(lambda: set(browser.widgets()) == original, 'Could not return from login')
                browser.widget.setCurrentWidget(target)
                dest = url(PAY, 'receipt?' + tag)
                hop = url(SOURCE, 'hop?' + urlencode({'to': dest}))
                click(target, f'location.href = {json.dumps(hop)}')
                loaded(target, dest)
                assert hits[hop] == hits[dest] == 1

            home = url(SOURCE, 'start')
            run('open ' + home)
            loaded(tab, home)
            regular = url(SOURCE, 'observe-pixel?regular-canary')
            stock = url(AD, 'stock-only')
            fetch(tab, stock, blocked=True)
            fetch(tab, regular)
            first = observations()
            assert LINE.findall(first) == ['1'], first
            why = reply('veto-why ' + regular + ' xhr')
            assert all(x in why for x in ('observe', 'block', 'veto.txt:1', '/observe-pixel')), why
            assert observations() == first, ':why changed live observations'
            run('set -t content.blocking.enabled false')
            fetch(tab, stock)  # Same request now passes: stock, not Veto, denied it.
            previous = tab
            run('open -t ' + home + '?stock-off')
            tab = until(lambda: next((t for t in window.tabbed_browser.widgets() if t is not previous), None),
                        'No second regular tab')
            loaded(tab, home + '?stock-off')
            fetch(tab, regular + '-again')
            second = observations()
            assert LINE.findall(second) == ['1'] and re.search(r'(?<!\d)2(?!\d)', LINE.sub('', second)), second
            quiet = len(messages)
            login_and_checkout(window, tab, 'regular-canary')
            assert not any((m.replace or '').startswith('veto-') or 'veto' in m.text.lower()
                           for m in messages[quiet:]), messages[quiet:]
            total = observations()
            assert sorted(LINE.findall(total)) == ['1', '2', '3'], total

            # Use identical origin, path rule and navigation rules in both profiles;
            # hostname filtering, rather than profile isolation, cannot pass this test.
            run('open --private ' + home)
            private = until(lambda: next((w for w in objreg.window_registry.values() if w.is_private), None),
                            'Missing private window')
            ptab = private.tabbed_browser.widget.currentWidget()
            prun = CommandRunner(private.win_id).run
            loaded(ptab, home)
            quiet = len(messages)

            def private_reply(command, *terms, require_details=False):
                private._messageview.clear_messages()
                prun(command)
                text = veto_reply_text(private._messageview, require_details=require_details).lower()
                assert all(t in text for t in terms), (command, terms, text)
                assert marker not in text, 'Private URL echoed into Veto feedback'
                return text

            private_reply('veto-status', 'observe')  # Process-wide, without a second opt-in.
            secret = url(SOURCE, 'observe-pixel?' + marker)
            fetch(ptab, secret)
            private_reply('veto-why ' + secret + ' xhr', 'observe', 'block', 'veto.txt:1',
                          require_details=True)
            private._messageview.clear_messages()
            login_and_checkout(private, ptab, marker)
            assert not any(l.isVisible() and 'veto' in l.text().lower()
                           for l in private._messageview.findChildren(QLabel)), 'Private navigation emitted a notice'
            assert not LINE.search(private_reply('veto-observations', 'private')), 'Exposed a regular tally'
            prun('close')
            until(lambda: private not in objreg.window_registry.values(), 'Private window still open')
            assert not any((m.replace or '').startswith('veto-') or 'veto' in m.text.lower() or marker in m.text
                           for m in messages[quiet:]), messages[quiet:]
            assert observations() == total, 'Private activity changed regular aggregate counts'

            run('veto-on')
            run('open ' + home + '?enforce')
            loaded(tab, home + '?enforce')
            # Check both explicit :open and a renderer-initiated cross-origin
            # commit; neither may inherit the previous site's document program.
            assert js(tab, 'getComputedStyle(document.querySelector(\"#go\")).display') == 'none'
            checkout = url(PAY, 'complete')
            run('open ' + checkout)
            loaded(tab, checkout)
            click_url = home + '?return-to-shop'
            js(tab, 'document.querySelector(\"#go\").href = ' + json.dumps(click_url) + '; void 0')
            view = tab._widget
            QTest.mouseClick(view.focusProxy(), Qt.MouseButton.LeftButton,
                             pos=view.focusProxy().mapFrom(view, QPoint(20, 20)))
            loaded(tab, click_url)
            until(lambda: js(tab, '''getComputedStyle(document.querySelector('#go')).display === 'none' &&
                                    document.querySelector('#go').getAttribute('data-veto-tag') === 'true' '''),
                  'Page-rule positive control failed in enforcing mode')
            fetch(tab, regular, blocked=True)
            run('veto-observe')
            assert not LINE.search(observations()), 'Mode change retained observations'
            run('open ' + home + '?observe-again')
            loaded(tab, home + '?observe-again')
            fetch(tab, regular)
            login_and_checkout(window, tab, 'after-enforcement')  # No stale enforcing page script.
            assert LINE.search(observations())
            run('veto-off')
            assert not settings.val.content.blocking.enabled, 'Veto changed stock settings'
            run('veto-observe')
            assert not LINE.search(observations()), ':veto-off retained observations'
            run('open ' + home)
            loaded(tab, home)
            fetch(tab, regular)
            assert LINE.search(observations())  # Deliberately exit active with a nonempty tally.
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
    with TemporaryDirectory(prefix='qute-observe-') as tmp:
        root = Path(tmp)
        profile = root / 'profile'
        directory = profile / 'config'
        directory.mkdir(parents=True)
        rules = directory / 'veto.txt'
        rules.write_text(POLICY)
        marker = uuid4().hex
        hosts = (AD, SOURCE, LOGIN, PAY)
        resolver = ', '.join(f'MAP {h} 127.0.0.1' for h in hosts)
        flags = (f' --proxy-server=http://127.0.0.1:9 --host-resolver-rules="{resolver}"'
                 f' --proxy-bypass-list="{";".join(hosts)}"')
        env = dict(os.environ, QT_QPA_PLATFORM='offscreen', QT_OPENGL='software', QT_QUICK_BACKEND='software',
                   QUTE_WORKSPACE_TEST=tmp, XDG_STATE_HOME=str(root / 'state'), QUTE_TEST_CONFIG=str(conf),
                   QTWEBENGINE_CHROMIUM_FLAGS=os.environ.get('QTWEBENGINE_CHROMIUM_FLAGS', '') + flags,
                   OBSERVE_CANARY=marker)
        for phase in ('exercise', 'restart'):
            report = root / 'report'
            report.unlink(missing_ok=True)
            process = subprocess.run([
                'qutebrowser', '--basedir', str(profile), '--config-py', str(conf), '--no-err-windows',
                '--override-restore', 'about:blank', ':' + source_file(here),
            ], env=dict(env, OBSERVE_PHASE=phase), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, timeout=60)
            result = report.read_text() if report.exists() else 'No fixture result'
            if process.returncode or result != 'PASS\n' or 'Traceback (most recent call last)' in process.stdout:
                raise SystemExit(f'{phase}: {result}\n{process.stdout}')
            # A local rule file needs no snapshot, diagnostics file or journal.
            # Scope this to Veto-owned artifacts; Chromium and qute own their own history.
            owned = {p for p in root.rglob('*') if p.is_file() and
                     any('veto' in part.lower() for part in p.relative_to(root).parts)}
            assert owned == {rules} and rules.read_text() == POLICY, ('Unexpected Veto state', owned)
            for line in process.stdout.splitlines():
                if re.search(r'\bVeto (?:would|observ|block|allow|takes|status)', line, re.I):
                    assert marker not in line, 'Private URL reached a Veto log message'
    print('Veto observe: stock unchanged; requests, login and redirects pass; no page actions, '
          'private counts, or persisted Veto diagnostics.\nPASS')


if 'config' in globals():
    from qutebrowser.qt.core import QTimer
    QTimer.singleShot(300, exercise)
elif __name__ == '__main__':
    launch_phases()
