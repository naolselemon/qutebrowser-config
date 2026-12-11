"""One field trial that contradicts the others must defeat an install recommendation."""
import unittest

from veto_promotion import blockers, PAIRS


def visits():
    return [dict(mode=m, round=n, script='blocked' if m == 'candidate' else 'allowed',
                 source='veto.txt:1' if m == 'candidate' else None, policy='block' if m == 'candidate' else 'none',
                 tag_seen=2, tag_blocked=2 if m == 'candidate' else 0, home_ok=True, section_ok=True,
                 article_ok=True, same_article=True, flow_ok=True, reason='ok')
            for n, modes in enumerate(PAIRS, 1) for m in modes]


class Promotion(unittest.TestCase):
    def test_missing_duplicate_or_unpaired_trials_never_promote(self):
        rows = visits()
        self.assertFalse(blockers(rows))
        for incomplete in (rows[:2], rows[:2] * 2, []):
            self.assertEqual(blockers(incomplete), ['incomplete-pairs'])

    def test_no_credit_for_a_missing_request_exception_or_existing_block(self):
        for index, change, reason in (
                (0, dict(script='not-observed'), 'baseline-miss-not-confirmed'),
                (0, dict(policy='except'), 'baseline-miss-not-confirmed'),
                (0, dict(script='blocked', policy='block'), 'baseline-miss-not-confirmed'),
                (1, dict(script='timing-without-hook'), 'candidate-block-not-confirmed'),
                (1, dict(source='hagezi-light:2'), 'candidate-block-not-confirmed'),
                (2, dict(tag_blocked=1), 'candidate-block-not-confirmed')):
            with self.subTest(index=index, change=change):
                rows = visits()
                rows[index].update(change)
                self.assertIn(reason, blockers(rows))

    def test_block_with_broken_flow_or_different_article_is_a_rejection(self):
        for index, change, reason in (
                (1, dict(article_ok=False, reason='article-restricted-content'), 'candidate:article-restricted-content'),
                (3, dict(home_ok=False, reason='home-consent-or-dialog'), 'veto:home-consent-or-dialog'),
                (2, dict(same_article=False), 'candidate:different-article')):
            with self.subTest(change=change):
                rows = visits()
                rows[index].update(change)
                self.assertIn(reason, blockers(rows))


if __name__ == '__main__':
    unittest.main()
