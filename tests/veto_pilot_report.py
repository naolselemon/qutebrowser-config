"""Classify paired disposable-browser observations. No page text or visited URLs in reports."""
from collections import Counter
import re


def staging_failure(error):
    """Only export known compiler locations, never arbitrary remote filter text."""
    message = str(error)
    if 'incompatible line(s)' in message:
        lines = [f'{label}:{line}' for label, line in re.findall(r'\b(hagezi-light|veto\.txt) line (\d+):', message)]
        return {'reason': 'incompatible-subscription', 'locations': lines[:4]}
    return {'reason': 'list-download-failed' if 'download failed:' in message else 'policy-staging-failed'}


def script_outcome(row):
    seen, blocked = row.get('home_tag_seen'), row.get('home_tag_blocked')
    if not seen:
        if not row['home_ok']:
            return 'home-unavailable'
        return 'timing-without-hook' if row.get('home_tag_timing') else 'not-observed'
    if blocked == seen:
        return 'blocked'
    if blocked:
        return 'mixed'
    return 'allowed'


def consensus(values):
    return values[0] if values and all(x == values[0] for x in values) else 'mixed'


def summarize(case, rows, *, nuisance_popup=False):
    """Compare the same homepage, not totals inflated by reaching additional pages."""
    phases = {}
    for mode in dict.fromkeys(r['mode'] for r in rows):
        group = [r for r in rows if r['mode'] == mode]
        phase = dict(trials=len(group), home_ok=sum(r['home_ok'] for r in group),
                     flow_ok=sum(r['flow_ok'] for r in group), reasons=dict(Counter(r['reason'] for r in group)))
        if case.tag:
            phase['script'] = consensus([script_outcome(r) for r in group])
            # Missing measurements stay null, not zero.
            available = [r for r in group if r['home_ok'] or r.get('home_tag_seen')]
            for key in ('home_tag_seen', 'home_tag_blocked'):
                phase[key] = sum(r[key] for r in available) if available else None
        for key in ('popup_attempts', 'popup_unexpected', 'popup_veto_denied', 'popup_guard', 'popup_verified'):
            phase[key] = sum(r[key] for r in group) if all(r.get(key) is not None for r in group) else None
        phases[mode] = phase

    veto = [r for r in rows if r['mode'] == 'veto']
    installed = phases['veto']
    if nuisance_popup:
        if not all(r['home_ok'] and r.get('popup_unexpected') for r in veto):
            diagnosis = 'popup-not-observed-in-every-trial'
        elif all(r['popup_veto_denied'] == r['popup_unexpected'] for r in veto):
            diagnosis = 'labeled-popup-denied-by-veto'
        else:
            diagnosis = 'labeled-popup-not-consistently-denied-by-veto'
    elif not case.tag:
        diagnosis = 'no-labeled-nuisance'
    else:
        decision = installed['script']
        policy = consensus([r.get('policy') for r in veto])
        if decision == 'allowed':
            diagnosis = {'none': 'no-matching-rule', 'except': 'explicit-exception',
                         'block': 'policy-hook-disagreement'}.get(policy, 'inconsistent-policy')
        elif decision == 'blocked' and policy == 'block':
            diagnosis = 'covered-by-installed-policy'
        elif decision == 'blocked':
            diagnosis = 'blocked-without-matching-veto-rule'
        else:
            diagnosis = decision

    # A different stock list is not an engine comparison. Demand complete paired
    # measurements; a page that did not attempt the label cannot demonstrate parity.
    shared = 'not-comparable'
    if 'shared' in phases and case.tag and phases['shared']['script'] in ('allowed', 'blocked'):
        if installed['script'] in ('allowed', 'blocked'):
            shared = ('same-decision' if phases['shared']['script'] == installed['script'] else 'different-decision')
    if installed['flow_ok'] == installed['trials']:
        flow_result = 'preserved'
    elif installed['flow_ok']:
        flow_result = 'intermittent'
    elif any(p['flow_ok'] == p['trials'] for k, p in phases.items() if k in ('stock', 'shared')):
        flow_result = 'fails-with-veto-control-succeeds'
    else:
        flow_result = 'not-demonstrated'
    candidate = phases.get('candidate')
    confirmed = (candidate is not None and candidate['script'] == 'blocked'
             and all(r.get('source') == 'veto.txt:1' and r.get('tag_seen') == r.get('tag_blocked')
                     for r in rows if r['mode'] == 'candidate'))
    if confirmed:
        candidate_result = ('gap-closed-in-disposable-profile' if candidate['flow_ok'] == candidate['trials']
                            else 'script-blocked-flow-unverified')
    else:
        candidate_result = 'not-confirmed' if candidate else None
    return dict(name=case.name, flow=case.flow, intended_flow=flow_result,
                # Only reviewed constants, never an observed OAuth or ad address.
                labeled_script=case.tag or None,
                rounds=len(veto), nuisance=diagnosis, matched_hosts=shared,
                candidate=candidate_result, candidate_rule=case.scoped_rule() if candidate else None,
                phases=phases, trials=rows)


def print_site(report):
    mode = report['phases'].get('veto')
    flow = f"{mode['flow_ok']}/{mode['trials']}" if mode else 'not run'
    print(f"{report['name']}: intended flow {flow}; nuisance: {report['nuisance']}; "
          f"matched hosts: {report['matched_hosts']}" + (f"; {report['candidate']}" if report.get('candidate') else ''),
          flush=True)


def conclusive(report):
    """Exit status indicates measurement completeness, not which blocker 'won'."""
    if not report['phases'] or 'shared' not in report['phases']:
        return False
    if any(p['home_ok'] != p['trials'] for p in report['phases'].values()):
        return False
    if report['intended_flow'] != 'preserved':
        return False
    if any('script' in p and p['script'] not in ('allowed', 'blocked') for p in report['phases'].values()):
        return False
    if any(set(p['reasons']) - {'ok', 'flow-link-obscured'} for p in report['phases'].values()):
        return False
    if report['candidate'] == 'not-confirmed':
        return False
    return report['nuisance'] in ('covered-by-installed-policy', 'no-matching-rule', 'no-labeled-nuisance',
                                  'explicit-exception', 'labeled-popup-denied-by-veto')
