"""Run with python tests/veto_options.py; party-rule cases exercise the system PSL."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'config'))
from veto.options import Options, _load_psl, normalize_type


class OptionsTest(unittest.TestCase):
    def test_type_lists_and_unknown_metadata(self):
        allow = Options.parse('xhr,script,~image')
        exclude = Options.parse('~css,~script')
        for resource, allowed, not_excluded in (
                ('xmlhttprequest', True, True), ('XHR', True, True), ('script', True, False),
                ('image', False, True), ('stylesheet', False, False), ('other', False, True),
                ('', False, False), ('unexpected', False, False)):
            with self.subTest(resource=resource):
                self.assertIs(allow.matches('', '', resource), allowed)
                self.assertIs(exclude.matches('', '', resource), not_excluded)
        self.assertTrue(Options.parse('').matches('', '', ''))
        self.assertIsNone(normalize_type('unknown'))
        self.assertEqual(normalize_type('Frame'), 'subdocument')

    def test_domains_use_source_and_label_boundaries(self):
        rule = Options.parse('domain=Example.Org.|news.test|~ads.example.org')
        for source, matches in (('example.org', True), ('img.Example.ORG.', True),
                                ('news.test', True), ('cdn.ads.example.org', False),
                                ('badexample.org', False), ('news.test.invalid', False),
                                ('', False), ('bad..example.org', False)):
            with self.subTest(source=source):
                self.assertIs(rule.matches('example.org', source, ''), matches)
        # An explicit inclusion cannot bypass an excluded ancestor.
        self.assertFalse(Options.parse('domain=x.news.test|~news.test').matches('', 'x.news.test', ''))

    def test_exclusion_only_and_ip_domains(self):
        rule = Options.parse('domain=~example.org|~192.0.2.10|~[::1]')
        for source, matches in (('safe.test', True), ('a.example.org.', False),
                                ('', False), ('origin:443', False), ('192.0.2.10', False),
                                ('192.0.2.11', True), ('0:0:0:0:0:0:0:1', False)):
            with self.subTest(source=source):
                self.assertIs(rule.matches('', source, ''), matches)

    def test_registrable_sites_include_private_suffixes(self):
        first = Options.parse('first-party')
        third = Options.parse('third-party')
        for target, source, same in (
                ('cdn.A.Brand.co.uk.', 'shop.brand.co.uk', True),
                ('brand.co.uk', 'rival.co.uk', False),
                ('alice.github.io', 'bob.github.io', False),
                ('img.alice.github.io', 'www.alice.github.io', True),
                ('github.io', 'alice.github.io', False),
                ('one.example', 'two.example', False),
                ('cache.one.example', 'one.example', True)):
            with self.subTest(target=target, source=source):
                self.assertIs(first.matches(target, source, ''), same)
                self.assertIs(third.matches(target, source, ''), not same)

    def test_exact_sites_ip_single_label_and_unknown(self):
        first = Options.parse('~3p')
        third = Options.parse('~first-party')
        for a, b, same in (('192.0.2.1', '192.0.2.1', True),
                           ('192.0.2.1', '198.51.2.1', False),
                           ('[2001:db8::1]', '2001:0db8:0:0:0:0:0:1', True),
                           ('2001:db8::1', '2001:db8::2', False),
                           ('LocalHost.', 'localhost', True),
                           ('localhost', 'service.localhost', False),
                           ('printer', 'gateway', False)):
            with self.subTest(a=a, b=b):
                self.assertIs(first.matches(a, b, ''), same)
                self.assertIs(third.matches(a, b, ''), not same)
        for missing in ('', 'not..dns', 'name:443', '::z', 'K.example'):
            for left, right in ((missing, 'one.example'), ('one.example', missing)):
                with self.subTest(left=left, right=right):
                    self.assertFalse(first.matches(left, right, ''))
                    self.assertFalse(third.matches(left, right, ''))

    def test_intersection_and_equivalent_options(self):
        rule = Options.parse('script,domain=blog.example.org|~safe.blog.example.org,3p')
        self.assertTrue(rule.matches('cdn.other.test', 'blog.example.org', 'script'))
        for host, source, kind in (('cdn.example.org', 'blog.example.org', 'script'),
                                   ('cdn.other.test', 'safe.blog.example.org', 'script'),
                                   ('cdn.other.test', 'blog.example.org', 'image')):
            with self.subTest(host=host, source=source, kind=kind):
                self.assertFalse(rule.matches(host, source, kind))
        alias = Options.parse('~1p,domain=~safe.blog.example.org|Blog.Example.Org.,SCRIPT')
        self.assertEqual({rule: 'first matching line'}[alias], 'first matching line')
        with self.assertRaises(AttributeError):
            rule.third_party = False

    def test_party_library_failure_is_confined_to_party_rules(self):
        _load_psl.cache_clear()
        self.addCleanup(_load_psl.cache_clear)
        with patch('ctypes.CDLL', side_effect=OSError('unavailable')):
            self.assertTrue(Options.parse('image,domain=site.test').matches('', 'site.test', 'image'))
            with self.assertRaisesRegex(ValueError, 'party modifiers require libpsl'):
                Options.parse('3p')

    def test_rejects_invalid_or_conflicting_modifiers(self):
        for bad in ('script,', ',image', 'script,,image', '~', 'unknown', 'script, image',
                    '1p,3p', 'third-party,~3p', '1p,~3p', '~1p,~3p', 'script,~script',
                    'xhr,xmlhttprequest', '~~image', 'domain=', '~domain=site.test',
                    'domain=a.test||b.test', 'domain=|site.test', 'domain=a|~',
                    'domain=a,domain=b', 'domain=test|~TEST.', 'domain=*.site.test',
                    'domain=http://site.test', 'domain=site.test:80', 'domain=-bad.test',
                    'domain=K.test', 'domain=127.1', 'domain=bad..test', 'domain=[::1',
                    'domain=[127.0.0.1]', 'domain=a.test^', 'image=1'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                Options.parse(bad)


if __name__ == '__main__':
    unittest.main()
