"""Run with python tests/veto_page_rules.py (no Qt or browser needed)."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'config'))
from veto.page_rules import PageRules


def compile_rules(*lines):
    rules = PageRules()
    for number, line in enumerate(lines, 1):
        rules.add(line, number)
    return rules


class PageRulesTest(unittest.TestCase):
    def test_selector_scope_and_label_boundaries(self):
        selector = 'main.feed > article[data-kind="page ad"] .label#paid'
        scoped = 'Example.Org.,news.test,~private.example.org##' + selector
        all_but = '~News.Test.##[data-ad]'
        rules = compile_rules(scoped, all_but)
        for host, expected in (
                ('Shop.Example.Org.', [scoped, all_but]), ('news.test', [scoped]),
                ('sub.news.test', [scoped]), ('badnews.test', [all_but]),
                ('x.private.example.org', [all_but]), ('badexample.org', [all_but]),
                ('example.org.invalid', [all_but])):
            with self.subTest(host=host):
                self.assertEqual([text for _, _, _, text in rules.reasons(host, 'cosmetic')], expected)
        self.assertEqual(json.loads(json.dumps(rules.payload())), {
            '': [[['news.test'], False, '[data-ad]']],
            'example.org': [[['private.example.org'], False, selector]],
            'news.test': [[['private.example.org'], False, selector]],
        })

    def test_compound_selectors_and_exact_exceptions(self):
        wide = '##.sponsor'
        narrow = '##article.sponsor[data-show=ads]>[data-rank=\'12\']'
        allow = 'example.org,~ads.example.org#@#.sponsor'
        for lines in ((allow, narrow, wide), (wide, narrow, allow)):
            rules = compile_rules(*lines)
            for host, expected in (('news.example.org', {(True, allow), (False, narrow)}),
                                   ('ads.example.org', {(False, wide), (False, narrow)}),
                                   ('example.org.test', {(False, wide), (False, narrow)})):
                with self.subTest(lines=lines, host=host):
                    self.assertEqual(set(rules.reasons(host, 'cosmetic')),
                                     {(flag, 'veto.txt', lines.index(text) + 1, text) for flag, text in expected})

    def test_scriptlet_canonicalization_and_scoped_exception(self):
        call = 'example.org,sub.example.org##+js(remove-class, promoted)'
        duplicate = 'sub.example.org,EXAMPLE.ORG.##+js( rc.js , promoted )'
        other = 'example.org##+js(remove-class, highlight)'
        allow = 'news.example.org#@#+js(remove-class.js,promoted)'
        attr = 'example.org##+js(set-attr, #ad, data-hidden, true)'
        rules = compile_rules(allow, call, duplicate, other, attr, '##.ad')
        self.assertEqual(len(rules), 5)
        self.assertEqual(list(rules.reasons('sub.example.org', 'scriptlet')),
                         [(False, 'veto.txt', 2, call), (False, 'veto.txt', 4, other), (False, 'veto.txt', 5, attr)])
        self.assertEqual(list(rules.reasons('news.example.org', 'scriptlet')),
                         [(True, 'veto.txt', 1, allow), (False, 'veto.txt', 4, other), (False, 'veto.txt', 5, attr)])
        self.assertEqual(list(rules.reasons('notexample.org', 'scriptlet')), [])
        payload = json.loads(json.dumps(rules.payload()))
        self.assertEqual(payload['sub.example.org'], [[[], False, ['remove-class', 'promoted']]])
        self.assertEqual(payload['news.example.org'], [[[], True, ['remove-class', 'promoted']]])
        reordered = compile_rules(attr, other, duplicate, call, allow, '##.ad')
        self.assertEqual(payload, json.loads(json.dumps(reordered.payload())))

    def test_invalid_css_and_domains_do_not_change_compilation(self):
        rules = compile_rules('##.kept')
        for selector in ('', '.', '#', '3tag', '.2class', 'a[', '[data ad]', '[href*=ads]',
                         '[data-ad=2]', '[data-ad="oops]', '[data-ad="x" i]', '.ad, .sponsor',
                         '*', '.ad + .notice', 'body ~ div', '> .ad', '.ad >', '.ad > >p',
                         '.ads:has(img)', 'div:not(.ad)', '.ad:remove()', '.ad::before',
                         '.ad\\:x', '.ad/*x*/', '.ad {display:block}', 'p; body', '@import "a"',
                         'x</style><script>alert(1)</script>', 'div\x00x', '.ad\n.sponsor'):
            with self.subTest(selector=selector), self.assertRaises(ValueError):
                rules.add('news.test##' + selector)
        for scope in ('*.test', 'example..org', '.example.org', '~', '~~example.org',
                      'example.org,', ',example.org', 'a.test,,b.test', 'https://example.org',
                      'example.org:443', 'example.org|other.org', '[::1]', '127.0.0.1'):
            with self.subTest(scope=scope), self.assertRaises(ValueError):
                rules.add(scope + '#@#article')
        self.assertEqual(list(rules.reasons('news.test', 'cosmetic')), [(False, 'veto.txt', 1, '##.kept')])
        self.assertEqual(len(rules), 1)

    def test_scriptlet_allowlist_and_argument_boundaries(self):
        for marker in ('##', '#@#'):
            for body in ('+js()', '+js(eval, code)', '+js(trusted-set-attr, #ad, data-ad, 1)',
                         '+js(remove-class, promo|ad)', '+js(remove-class, promo, div:has(*))',
                         '+js(remove-class, promo);alert(1)', '+js(remove-class, promo',
                         '+js(set-attr, #ad, onclick, true)', '+js(set-attr, #ad, data-x, [id])',
                         '+js(set-attr, #ad, data-n, 32768)', '+js(set-attr, #ad, data-x, hi())'):
                with self.subTest(marker=marker, body=body), self.assertRaises(ValueError):
                    PageRules().add('example.org' + marker + body)
            for scope in ('', '~example.org'):
                with self.subTest(marker=marker, scope=scope), self.assertRaises(ValueError):
                    PageRules().add(scope + marker + '+js(remove-class, ad)')

    def test_snapshots_deduplicate_and_stay_immutable(self):
        rules = PageRules()
        self.assertFalse(rules.add('||example.org^$script'))
        self.assertFalse(rules.add('! example.org##.comment'))
        a = 'b.test,A.TEST.,b.test##div#hero.banner[data-slot]'
        b = 'a.test,b.test##div#hero.banner[data-slot]'
        c = 'b.test,c.test##div#hero.banner[data-slot]'
        for i, line in enumerate((a, b, c), 1):
            self.assertTrue(rules.add(line, i))
        self.assertEqual(len(rules), 2)
        first = rules.payload()
        self.assertEqual(len(first['b.test']), 1)
        self.assertEqual(list(rules.reasons('b.test', 'cosmetic')), [(False, 'veto.txt', 1, a)])
        self.assertEqual(list(rules.reasons('c.test', 'cosmetic')), [(False, 'veto.txt', 3, c)])
        with self.assertRaises(TypeError):
            first['b.test'] = ()
        with self.assertRaises(TypeError):
            first['b.test'][0][2] = 'body'
        rules.add('##.new')
        self.assertNotIn('', first)
        self.assertIn('', rules.payload())


if __name__ == '__main__':
    unittest.main()
