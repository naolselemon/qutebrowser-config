"""Compare nuisance blocking and intended user flows; network visits require --live."""
import argparse
from dataclasses import dataclass, asdict
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from datetime import datetime, timezone
from urllib.parse import urlsplit

from workspaces import source_file, until


@dataclass(frozen=True)
class Case:
    home: str
    destination: str
    tag: str = ''
    name: str = 'catalog'
    flow: str = 'link'
    trigger: str = ''
    landing: str = ''
    article_path: str = ''  # Pinned within one comparison; never part of a saved field report.

    def scoped_rule(self):
        # Cases are reviewed constants, never URL text supplied by an untrusted page.
        return f'|{self.tag}^$script,domain={urlsplit(self.home).hostname}'


SITES = {
    'catalog': Case('https://ramoflix.org/', 'https://ramoflix.org/category/movies/', 'https://llvpn.com/tag.min.js'),
    'news': Case('https://www.theverge.com/', 'https://www.theverge.com/tech',
                 'https://www.googletagservices.com/tag/js/gpt.js', 'news'),
    'signin': Case('https://fir-ui-demo-84a6c.firebaseapp.com/', 'https://fir-ui-demo-84a6c.firebaseapp.com/widget',
                   name='signin', flow='popup', trigger='#sign-in-with-popup'),
}
MODES = ('stock', 'observe', 'shared', 'veto')


def child(root):
    from qutebrowser.api import config as settings
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.components import hostblock
    from qutebrowser.misc import objects
    from qutebrowser.qt.core import QTimer
    from qutebrowser.qt.widgets import QApplication
    from qutebrowser.utils import objreg

    report = root / 'result.json'
    try:
        case = Case(**json.loads(os.environ['VETO_PILOT_CASE']))
        mode = os.environ['VETO_PILOT_MODE']
        window, = objreg.window_registry.values()
        window.resize(1440, 960)
        tab = window.tabbed_browser.widget.currentWidget()
        slot = objects._veto_slot
        if (window.is_private or not slot.installation or slot.installation.version is None or
                slot.installation.recovered or slot.handler is not None):
            raise RuntimeError('pilot requires a normal window and a freshly validated snapshot')
        until(lambda: tab.url().toString() == 'about:blank' and not tab._widget.page().isLoading(),
              'initial blank document did not commit')
        run = CommandRunner(window.win_id).run
        stock = mode in ('stock', 'observe', 'shared')
        run('veto-' + ('observe' if mode == 'observe' else 'stock' if stock else 'adopt'))
        if (settings.get('content.blocking.enabled') != stock or (slot.handler is None) != (mode in ('stock', 'shared'))
                or (slot.observer is not None) != (mode == 'observe')
                or (case.flow != 'article' and
                    (not hostblock.host_blocker.enabled or not hostblock.host_blocker._config_blocked_hosts))):
            raise RuntimeError('blocker selection or populated hosts baseline not confirmed')
        rule = slot.rules.match(case.tag, urlsplit(case.tag).hostname, urlsplit(case.home).hostname, 'script') if case.tag else None
        result = visit(tab, case.home, case.destination, case.tag, timeout=32 if case.flow == 'article' else 22,
                       flow=case.flow, trigger=case.trigger, landing=case.landing, article_path=case.article_path)
        result['policy'] = ('block' if rule.block else 'except') if rule is not None else 'none'
        result['source'] = f'{rule.source}:{rule.line}' if rule is not None else None
        if slot.observer is not None:
            result['observed_matches'] = sum(slot.observer.hits.values()) + slot.observer.overflow
        report.write_text(json.dumps(result), encoding='utf-8')
    except Exception as exc:
        # Don't preserve browser logs, page content, URL paths or query strings on failure.
        import traceback
        frame = traceback.extract_tb(exc.__traceback__)[-1]
        report.write_text(json.dumps({'failed': f'{type(exc).__name__} at {Path(frame.filename).name}:{frame.lineno}'}))
    finally:
        QTimer.singleShot(0, QApplication.instance().quit)


def run_phase(root, seed, case, mode, flags):
    profile = root / 'profile'
    shutil.copytree(seed, profile)
    if mode == 'shared':
        (profile / 'config/veto-shared-hosts').replace(profile / 'config/blocked-hosts')
    # Select the enforcer only after startup. No previous phase's cookies, cache or service workers.
    (profile / 'config/veto-stock').touch(mode=0o600)
    here = Path(__file__).resolve()
    env = dict(os.environ, QT_QPA_PLATFORM='offscreen', QT_OPENGL='software', QT_QUICK_BACKEND='software',
               HOME=str(root), XDG_STATE_HOME=str(root / 'state'), XDG_CACHE_HOME=str(root / 'cache'),
               XDG_CONFIG_HOME=str(root / 'config'), XDG_DATA_HOME=str(root / 'data'),
               VETO_PILOT_ROOT=str(root), VETO_PILOT_CASE=json.dumps(asdict(case)), VETO_PILOT_MODE=mode)
    for key in ('QTWEBENGINE_DISABLE_SANDBOX', 'QTWEBENGINE_REMOTE_DEBUGGING', 'QTWEBENGINE_CHROMIUM_FLAGS'):
        env.pop(key, None)
    if flags:
        env['QTWEBENGINE_CHROMIUM_FLAGS'] = flags  # local replay only
    deny = ('autoplay', 'desktop_capture', 'geolocation', 'notifications.enabled', 'register_protocol_handler',
            'media.audio_capture', 'media.video_capture', 'media.audio_video_capture', 'persistent_storage',
            'javascript.alert', 'javascript.prompt', 'javascript.modal_dialog', 'javascript.can_open_tabs_automatically')
    overrides = [('content.' + name, 'false') for name in deny]
    overrides.extend([('content.blocking.method', 'hosts'), ('content.tls.certificate_errors', 'block'),
                      ('content.unknown_url_scheme_policy', 'disallow'), ('content.dns_prefetch', 'false'),
                      ('content.webrtc_ip_handling_policy', 'disable-non-proxied-udp'),
                      ('downloads.location.directory', str(root / 'downloads'))])
    if mode == 'shared':
        overrides.append(('content.blocking.hosts.block_subdomains', 'true'))
    args = ['qutebrowser', '--basedir', str(profile), '--config-py', str(here.parents[1] / 'config/config.py'),
            '--no-err-windows', '--override-restore']
    for name, value in overrides:
        args.extend(['--set', name, value])
    try:
        process = subprocess.run([*args, 'about:blank', ':' + source_file(here)], env=env, timeout=55,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        report = root / 'result.json'
        if process.returncode or not report.is_file():
            return unavailable('browser-exited')
        result = json.loads(report.read_text())
        if 'failed' in result:
            return {**unavailable('browser-check-failed'), 'diagnostic': result['failed']}
        return result
    except subprocess.TimeoutExpired:
        return unavailable('browser-timeout')


def unavailable(reason):
    return dict(home_ok=False, flow_ok=False, reason=reason, policy='unknown', source=None)


def pilot(case, rounds, seed, meta, *, replay=None, nuisance_popup=False):
    from veto_pilot_policy import candidate
    from veto_pilot_report import summarize, print_site, script_outcome

    rows = []
    modes = tuple(m for m in MODES if m != 'shared' or meta['shared']['available'])

    def sample(mode, n, base=seed):
        previous = replay.counts.copy() if replay else None
        with TemporaryDirectory(dir=base.parent, prefix=mode + '-') as trial:
            row = run_phase(Path(trial), base, case, mode, replay.flags if replay else None)
        row.update(mode=mode, round=n)
        print(case.name, json.dumps(row, sort_keys=True), flush=True)
        if replay:
            replay.check(mode, row, previous)
        rows.append(row)

    for n in range(rounds):
        shift = n % len(modes)
        for mode in modes[shift:] + modes[:shift]:
            sample(mode, n + 1)
    veto = [r for r in rows if r['mode'] == 'veto']
    if case.tag and all(script_outcome(r) == 'allowed' and r['policy'] == 'none' for r in veto):
        # Never change the common seed or credit this hypothesis to installed policy.
        with TemporaryDirectory(dir=seed.parent, prefix='candidate-seed-') as trial:
            staged = Path(trial)
            shutil.copytree(seed, staged, dirs_exist_ok=True)
            candidate(staged, case.scoped_rule())
            for n in range(rounds):
                sample('candidate', n + 1, staged)
    report = summarize(case, rows, nuisance_popup=nuisance_popup)
    print_site(report)
    return report


def live(names, rounds):
    from veto_pilot_policy import stage
    from veto_pilot_report import print_site, staging_failure

    with TemporaryDirectory(prefix='qute-veto-field-') as tmp:
        seed = Path(tmp) / 'seed'
        try:
            meta = stage(seed)
        except (OSError, ValueError) as exc:
            # An unsupported subscription is a compiler/input failure, never a missed request.
            failure = staging_failure(exc)
            reports = [dict(name=n, flow=SITES[n].flow, phases={}, trials=[], nuisance=failure['reason'],
                            intended_flow='not-run', matched_hosts='not-comparable', candidate=None, rounds=0)
                       for n in names]
            for report in reports:
                print_site(report)
            return {'staging_failure': failure}, reports
        print('Validated inputs:', json.dumps(meta, sort_keys=True), flush=True)
        return meta, [pilot(SITES[n], rounds, seed, meta) for n in names]


def offline(names, rounds):
    from veto_pilot_policy import stage, candidate
    from veto_pilot_replay import fixture, news_fixture, popup_fixture

    reports, policies = [], []
    scenarios = (('catalog', lambda: fixture(Case, covered=True), 'covered-by-installed-policy'),
                 ('catalog', lambda: fixture(Case, covered=False), 'no-matching-rule'),
                 ('news', lambda: news_fixture(Case), 'labeled-popup-denied-by-veto'),
                 ('news', lambda: news_fixture(Case, gated=True), 'no-matching-rule'),
                 ('signin', lambda: popup_fixture(Case), 'no-labeled-nuisance'))
    for name, make, expected in scenarios:
        if name not in names:
            continue
        with make() as replay, TemporaryDirectory(prefix='qute-veto-replay-') as tmp:
            seed = Path(tmp) / 'seed'
            meta = stage(seed, feeds=replay.feeds)
            if replay.local_rule:
                candidate(seed, replay.local_rule)
            report = pilot(replay.case, rounds, seed, meta, replay=replay,
                           nuisance_popup=expected == 'labeled-popup-denied-by-veto')
            assert report['nuisance'] == expected and len(report['trials']) == rounds * (
                5 if expected == 'no-matching-rule' else 4), report
            if expected == 'no-matching-rule':
                assert report['candidate'] == ('script-blocked-flow-unverified' if name == 'news'
                                               else 'gap-closed-in-disposable-profile'), report
            if name == 'catalog':
                assert report['matched_hosts'] == 'same-decision', report
            reports.append(report)
            policies.append(meta)
    print('PASS: selected offline browser replays and server-side request checks')
    return policies, reports


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true', help='contact the reviewed websites and subscription publishers')
    parser.add_argument('--site', choices=SITES, action='append', help='repeat to select sites; default: all three')
    parser.add_argument('--report', type=Path, help='write an aggregate JSON report to a new file')
    parser.add_argument('--rounds', type=int, choices=(1, 2, 3), default=2)
    args = parser.parse_args()
    if os.geteuid() == 0:
        raise SystemExit('Run as an unprivileged user; do not disable the Chromium sandbox.')
    if args.report and (args.report.exists() or not args.report.parent.is_dir()):
        parser.error('--report needs a new file in an existing directory')
    from veto_pilot_report import conclusive
    names = tuple(dict.fromkeys(args.site or SITES))
    start = datetime.now(timezone.utc).isoformat(timespec='seconds')
    policies, reports = (live if args.live else offline)(names, args.rounds)
    if args.report:
        with args.report.open('x', encoding='utf-8') as stream:
            json.dump(dict(schema=1, live=args.live, started_utc=start, rounds=args.rounds,
                           policies=policies, sites=reports), stream, indent=2)
            stream.write('\n')
    if args.live and not all(map(conclusive, reports)):
        raise SystemExit(2)


if 'config' in globals():
    from qutebrowser.qt.core import QTimer
    from qutebrowser.utils import standarddir
    # Even accidentally sourcing this file manually must never navigate or quit a user's browser.
    if (not os.environ.get('VETO_PILOT_ROOT') or
            Path(standarddir.config()).resolve() != Path(os.environ['VETO_PILOT_ROOT']) / 'profile/config'):
        raise RuntimeError('Only source this driver through its disposable profile launcher.')
    from veto_pilot_surface import visit
    QTimer.singleShot(0, lambda: child(Path(os.environ['VETO_PILOT_ROOT'])))

elif __name__ == '__main__':
    main()
