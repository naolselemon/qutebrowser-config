"""Decide whether one reviewed site rule deserves manual installation. Offline unless --live."""
import argparse
from dataclasses import replace
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from veto_pilot import Case, SITES, run_phase
from veto_pilot_policy import candidate, stage
from veto_pilot_report import script_outcome, staging_failure


# Each arm sees the exact same subscription and initial consent state. Counterbalance
# temporal effects; all four must agree, not just the best visit in each arm.
PAIRS = (('veto', 'candidate'), ('candidate', 'veto'))
VERGE = replace(SITES['news'], flow='article')


def blockers(rows):
    """Return explicit disqualifiers; neither an absent request nor an unopened page is a pass."""
    if [(r['round'], r['mode']) for r in rows] != [(n, m) for n, pair in enumerate(PAIRS, 1) for m in pair]:
        return ['incomplete-pairs']
    reasons = {}
    for r in rows:
        mode = r['mode']
        if mode == 'veto':
            if r['script'] != 'allowed' or r['policy'] != 'none':
                reasons['baseline-miss-not-confirmed'] = None
        elif (r['script'] != 'blocked' or r['policy'] != 'block' or r['source'] != 'veto.txt:1'
              or r['tag_seen'] != r['tag_blocked']):
            reasons['candidate-block-not-confirmed'] = None
        if r['reason'] != 'ok' or not all(r.get(k) for k in ('home_ok', 'section_ok', 'article_ok', 'flow_ok')):
            reasons[f"{mode}:" + (r['reason'] if r['reason'] != 'ok' else 'flow-unverified')] = None
        elif not r['same_article']:
            reasons[f'{mode}:different-article'] = None
    return list(reasons)


def compare(case, *, live, manual_consent=False, replay=None):
    """One immutable baseline seed; the only difference in the second seed is the reviewed rule."""
    rule = case.scoped_rule()
    rows = []
    report = dict(schema=1, live=live, started_utc=datetime.now(timezone.utc).isoformat(timespec='seconds'),
                  consent='manual' if manual_consent else 'untouched', home=case.home, section=case.destination,
                  intended_flow='home → section → same readable article', labeled_script=case.tag,
                  candidate_rule=rule, decision='dont-install', trials=rows, reasons=[], manual_install=None)
    with TemporaryDirectory(prefix='qute-veto-promotion-') as tmp:
        root = Path(tmp)
        seed, trial_seed = root / 'baseline', root / 'candidate'
        try:
            report['subscription'] = stage(seed, veto_only=True, feeds=replay.feeds if replay else None)['veto']
        except (OSError, ValueError) as exc:
            failure = staging_failure(exc)
            report.update(staging_failure=failure, reasons=[failure['reason']])
            return report
        if manual_consent:
            from veto_promotion_consent import prepare
            ok, reason = prepare(seed, case.home)
            if not ok:
                report['reasons'] = [reason]
                return report
        shutil.copytree(seed, trial_seed)
        try:
            candidate(trial_seed, rule)
        except (OSError, ValueError):
            report['reasons'] = ['candidate-staging-failed']
            return report
        pinned = ''
        for n, pair in enumerate(PAIRS, 1):
            for mode in pair:
                before = replay.counts.copy() if replay else None
                with TemporaryDirectory(dir=root, prefix='visit-') as trial:
                    row = run_phase(Path(trial), seed if mode == 'veto' else trial_seed,
                                    replace(case, article_path=pinned), mode, replay.flags if replay else None)
                if replay:
                    replay.check(mode, row, before)
                path = row.pop('article_path', '')
                if not pinned and mode == 'veto':
                    pinned = path
                # Keep the page address only long enough to pin the next native click. Never export it.
                rows.append(dict(round=n, mode=mode, same_article=bool(pinned and path == pinned),
                                 script=script_outcome(row), **{k: row.get(k) for k in (
                                     'policy', 'source', 'reason', 'home_ok', 'section_ok', 'article_ok', 'flow_ok',
                                     'home_tag_seen', 'home_tag_blocked', 'tag_seen', 'tag_blocked')}))
                print(f"{mode} {n}: script={rows[-1]['script']}; article={'readable' if row.get('article_ok') else 'unverified'}; "
                      f"{row['reason']}", flush=True)
    report['reasons'] = blockers(rows)
    if not report['reasons']:
        report['decision'] = 'install' if live else 'fixture-pass'
        if live:
            report['manual_install'] = dict(file='veto.txt (qutebrowser config directory)', line=rule,
                                            apply='Add only this line, run :veto-reload, then reload the page.',
                                            undo='Remove only this line, run :veto-reload, then reload the page.')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true', help='contact The Verge and the HaGeZi publisher')
    parser.add_argument('--manual-consent', action='store_true', help='choose once yourself in a visible disposable window')
    parser.add_argument('--report', type=Path, help='write JSON to a new file')
    args = parser.parse_args()
    if os.geteuid() == 0:
        parser.error('run unprivileged with the Chromium sandbox enabled')
    if args.manual_consent and not args.live:
        parser.error('--manual-consent requires --live')
    if args.report and (args.report.exists() or not args.report.parent.is_dir()):
        parser.error('--report needs a new file in an existing directory')
    if args.live:
        result = compare(VERGE, live=True, manual_consent=args.manual_consent)
    else:
        from veto_pilot_replay import article_fixture
        checks = []
        for scenario, expected in (
                ('readable', set()), ('gated', {'veto:home-consent-or-dialog', 'candidate:home-consent-or-dialog'}),
                ('broken', {'candidate:article-error'})):
            with article_fixture(Case, scenario) as replay:
                check = compare(replay.case, live=False, replay=replay)
            assert check['decision'] == ('dont-install' if expected else 'fixture-pass'), check
            assert set(check['reasons']) == expected, check
            assert check['manual_install'] is None
            checks.append(check)
        result = dict(schema=1, live=False, checks=checks)
        print('PASS: readable article, untouched consent gate, and HTTP 200 with broken article; checked both trial orders and server counts')
    if args.report:
        with args.report.open('x', encoding='utf-8') as stream:
            json.dump(result, stream, indent=2, ensure_ascii=False)
            stream.write('\n')
    if args.live:
        if result['decision'] != 'install':
            print('DON’T INSTALL — ' + ', '.join(result['reasons']))
            return 2
        print('INSTALL (manually) —', result['manual_install']['file'], '\n' + result['candidate_rule'])
        print(result['manual_install']['apply'], '\nUndo:', result['manual_install']['undo'])
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
