"""Pilot verdict edge cases, without contacting publishers or loading a browser."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from veto_pilot import SITES
from veto_pilot_policy import _repository, _shared_hosts
from veto_pilot_report import summarize, conclusive, staging_failure


def trial(mode, **kwargs):
    return dict(dict(mode=mode, home_ok=True, flow_ok=True, reason='ok', home_tag_seen=1, home_tag_blocked=1,
                     tag_seen=1, tag_blocked=1, policy='block', source='hagezi-light:3'), **kwargs)


class Evidence(unittest.TestCase):
    def test_unsupported_subscription_is_not_reported_as_a_browser_miss(self):
        with TemporaryDirectory() as temp:
            repo = _repository(Path(temp))
            repo.local.parent.mkdir()
            repo.manifest.write_text('hagezi-light https://feed.example.test/list\n')
            body = '[Adblock Plus]\n||ads.example.test^$not-an-option\n'
            with self.assertRaises(ValueError) as error:
                repo.update(repo.configured(), (('hagezi-light', body),), expected=None)
            self.assertEqual(staging_failure(error.exception), {
                'reason': 'incompatible-subscription', 'locations': ['hagezi-light:2']})
            self.assertIsNone(repo.store.head())

    def test_report_does_not_call_absence_or_hook_disagreement_a_list_gap(self):
        control = trial('shared')
        for changes, diagnosis in ((dict(home_tag_seen=0, home_tag_blocked=0), 'not-observed'),
                                   (dict(home_tag_seen=0, home_tag_blocked=0, home_tag_timing=True), 'timing-without-hook'),
                                   (dict(home_tag_blocked=0), 'policy-hook-disagreement'),
                                   (dict(home_tag_blocked=0, policy='except'), 'explicit-exception')):
            with self.subTest(expected=diagnosis):
                report = summarize(SITES['catalog'], [control, trial('veto', **changes)])
                self.assertEqual(report['nuisance'], diagnosis)
                self.assertEqual(report['intended_flow'], 'preserved')
                if not changes.get('home_tag_seen', 1):
                    self.assertEqual(report['matched_hosts'], 'not-comparable')
                    self.assertFalse(conclusive(report))

    def test_block_and_breakage_reported_independently(self):
        rows = [trial('shared'), trial('veto', flow_ok=False, reason='flow-link-obscured')]
        report = summarize(SITES['news'], rows)
        self.assertEqual(report['nuisance'], 'covered-by-installed-policy')
        self.assertEqual(report['matched_hosts'], 'same-decision')
        self.assertEqual(report['intended_flow'], 'fails-with-veto-control-succeeds')
        self.assertFalse(conclusive(report))

    def test_guard_gets_no_credit_for_nuisance_popup(self):
        row = trial('veto', popup_unexpected=1, popup_guard=1, popup_veto_denied=0)
        self.assertEqual(summarize(SITES['signin'], [row], nuisance_popup=True)['nuisance'],
                         'labeled-popup-not-consistently-denied-by-veto')

    def test_unrepresentable_exception_cannot_be_dropped_from_shared_hosts(self):
        with TemporaryDirectory() as temp:
            repo = _repository(Path(temp))
            repo.local.parent.mkdir()
            repo.manifest.write_text('hagezi-light https://feed.example.test/list\n')
            body = '[Adblock Plus]\n||ads.example.test^\n@@||allow.ads.example.test^\n'
            policy = repo.update(repo.configured(), (('hagezi-light', body),), expected=None)
            self.assertFalse(policy.rules.match('https://allow.ads.example.test/widget.js', 'allow.ads.example.test',
                                                'news.example.test', 'script').block)
            outcome = _shared_hosts(repo, policy)
            self.assertEqual((outcome['available'], outcome['line']), (False, 3))
            self.assertFalse(repo.local.with_name('veto-shared-hosts').exists())


if __name__ == '__main__':
    unittest.main()
