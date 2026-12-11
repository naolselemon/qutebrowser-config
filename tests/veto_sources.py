"""Run with python tests/veto_sources.py; no network, Qt or disk state required."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'config'))
from veto.engine import RuleSet


def remote(text):
    return RuleSet.from_sources((('veto.txt', ''), ('feed', text)))


def hit(rules, path='/'):
    return rules.match('https://ads.example' + path, 'ads.example', '', 'image')


class SourceTest(unittest.TestCase):
    def test_header_must_be_first_nonblank_and_followed_by_a_filter(self):
        for header in ('[Adblock]', '[Adblock Plus]', '[Adblock Plus 2.0]'):
            with self.subTest(header=header):
                match = hit(remote('\r\n \t\r' + header + '\r! Title: Example\n||ads.example^'))
                self.assertEqual((match.source, match.line), ('feed', 5))
        for body, number in (('', 1), ('\n[Adblock Plus]\n! no filters', 3),
                             ('\n404 Not Found', 2), ('<!doctype html>\n[Adblock]', 1),
                             ('[Adblock Gold]\n||ads.example^', 1),
                             ('! metadata\n[Adblock Plus]\n||ads.example^', 1),
                             ('||ads.example^', 1), ('[Adblock]\n<html>error</html>', 2)):
            with self.subTest(body=body), self.assertRaisesRegex(ValueError, f'feed line {number}:'):
                remote(body)
        with self.assertRaisesRegex(ValueError, 'line 1'):
            RuleSet.parse(['[Adblock Plus]'])  # Not the local file format.

    def test_network_order_is_not_label_order_or_per_file_line_order(self):
        local = '! title\n! note\n! note\n/last\n||ADS.example^\n'
        first = '[Adblock Plus]\n! note\n! note\n@@/tail\n||ads.example^\n'
        second = '[Adblock]\n@@/prefix\n/prefix\n'
        rules = RuleSet.from_sources((('veto.txt', local), ('Z', first), ('A', second)))
        duplicate = hit(rules)
        self.assertEqual((duplicate.source, duplicate.line, duplicate.text),
                         ('veto.txt', 5, '||ADS.example^'))
        match = hit(rules, '/prefix/tail')
        self.assertEqual((match.source, match.line, match.text, match.block), ('Z', 4, '@@/tail', False))
        other = rules.match('https://other.test/other/last', 'other.test', '', 'script')
        self.assertEqual((other.source, other.line), ('veto.txt', 4))
        # A subscription containing only duplicates is complete and usable.
        dup = RuleSet.from_sources((('veto.txt', local), ('dups', '[Adblock]\n||ads.example^')))
        self.assertEqual((len(dup), hit(dup).source), (2, 'veto.txt'))

    def test_page_exceptions_and_scriptlets_retain_physical_locations(self):
        cosmetic = '##.sponsor'
        script = 'news.test##+js(remove-class, promo)'
        allow = 'shop.news.test#@#+js(rc.js, promo)'
        local = '! 1\n! 2\n! 3\n' + cosmetic
        first = '\n'.join(('[Adblock]', '! note', '! note', script, 'news.test##.sponsor', allow))
        second = '\n'.join(('[Adblock]', 'news.test##+js(rc, promo)', allow, 'other.test##.sponsor',
                            'shop.news.test#@#.sponsor'))
        pages = RuleSet.from_sources((('veto.txt', local), ('Z', first), ('A', second))).pages
        self.assertEqual(list(pages.reasons('news.test', 'cosmetic')), [(False, 'veto.txt', 4, cosmetic)])
        self.assertEqual(list(pages.reasons('news.test', 'scriptlet')), [(False, 'Z', 4, script)])
        self.assertEqual(list(pages.reasons('shop.news.test', 'scriptlet')), [(True, 'Z', 6, allow)])
        self.assertEqual(list(pages.reasons('shop.news.test', 'cosmetic')),
                         [(True, 'A', 5, 'shop.news.test#@#.sponsor')])

    def test_remote_syntax_cannot_be_ignored_or_reinterpreted(self):
        for syntax in ('!#if cap_html_filtering', '!#endif', '!#else', '!#include more.txt',
                       '! nested !#include more.txt', '! Redirect: https://other.test/',
                       '||ads.example^$ReDiReCt', '@@||ads.example^$redirect',
                       '||ads.example^$redirect=empty', '||ads.example^$removeparam=ad',
                       '@@||ads.example^$important', '@@||ads.example^$document', 'ads.example',
                       'news.test##.advert:remove()', 'news.test#$#body {display:none}',
                       'news.test##+js(unknown, ad)', 'news.test#@#+js(trusted-set-attr, #a, data-ad, 1)',
                       'news.test##+js(set-attr, #a, onclick, true)', '##+js(remove-class, ad)',
                       'news.test##+js(remove-class, ad);alert(1)', '/regex.*/$image'):
            with self.subTest(syntax=syntax), self.assertRaisesRegex(ValueError, 'feed line 3:'):
                remote('[Adblock]\n||ads.example^\n' + syntax)
        local = RuleSet.from_sources((('veto.txt', '@@||ads.example^$redirect'),))
        self.assertFalse(local.match('https://ads.example/', 'ads.example', '', 'redirect').block)

    def test_invalid_batch_has_no_effect_on_the_last_good_rules(self):
        old = remote('[Adblock]\n@@||ads.example^')
        bad = '[Adblock]\n' + '\n'.join('@@||pay.test^$typo' for _ in range(7))
        with self.assertRaises(ValueError) as failure:
            RuleSet.from_sources((('veto.txt', '||ads.example^'), ('incompatible', bad)))
        message = str(failure.exception)
        self.assertIn('7 incompatible', message)
        self.assertIn('incompatible line 2: unsupported network modifier', message)
        self.assertNotIn('line 6:', message)
        self.assertFalse(hit(old).block)

    def test_limits_reject_the_entire_candidate_instead_of_truncating(self):
        with self.assertRaisesRegex(ValueError, 'feed line 3: line exceeds'):
            remote('[Adblock]\n||ads.example^\n!' + 'a' * 4096)
        with patch('veto.engine._MAX_LINES', 3), self.assertRaisesRegex(ValueError, 'feed line 3:'):
            RuleSet.from_sources((('veto.txt', '! one'), ('feed', '[Adblock]\n||ads.example^\n@@/pay')))
        with patch('veto.engine._MAX_PATTERN_WORK', 100), self.assertRaisesRegex(ValueError, 'feed line 3:'):
            remote('[Adblock]\n||ads.example^\n@@/pay*ment')
        with patch('veto.page_rules._MAX_PAGE_WORK', 100), self.assertRaisesRegex(ValueError, 'feed line 3:'):
            remote('[Adblock]\n||ads.example^\na.test,b.test,c.test#@#.payment')


if __name__ == '__main__':
    unittest.main()
