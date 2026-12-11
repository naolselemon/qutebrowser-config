"""Run with python tests/veto_rules.py; no Qt or qutebrowser required."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'config'))
from veto.engine import RuleSet


def at_host(rules, host):
    return rules.match(f'https://{host}/', host, '', 'document')


class RuleSetTest(unittest.TestCase):
    def test_dns_boundaries_and_explanations(self):
        text = '||Ad-Network.Example.^'
        rules = RuleSet.parse(iter(['! heading\n', ' \t\r\n', text + '\r\n']))
        self.assertEqual(len(rules), 1)
        for host in ('ad-network.example', 'Images.Ad-Network.EXAMPLE.'):
            with self.subTest(host=host):
                hit = at_host(rules, host)
                self.assertIsNotNone(hit)
                self.assertTrue(hit.block)
                self.assertEqual((hit.text, hit.line), (text, 3))
        for host in ('notad-network.example', 'ad-network.example.net', 'example'):
            with self.subTest(host=host):
                self.assertIsNone(at_host(rules, host))

    def test_precedence_and_specificity_in_both_orders(self):
        entries = ['||example^', '||img.example^', '@@||safe.example^',
                   '@@||api.safe.example^', '||private.api.safe.example^',
                   '||safe.example^']
        for lines in (entries, entries[::-1]):
            rules = RuleSet.parse(lines)
            for host, expected in (
                    ('cdn.img.example', '||img.example^'),
                    ('safe.example', '@@||safe.example^'),
                    ('private.api.safe.example', '@@||api.safe.example^'),
                    ('ads.example', '||example^')):
                with self.subTest(host=host, first=lines[0]):
                    hit = at_host(rules, host)
                    self.assertIsNotNone(hit)
                    self.assertEqual((hit.text, hit.block, hit.line),
                                     (expected, not expected.startswith('@@'), lines.index(expected) + 1))

    def test_first_duplicate_preserves_spelling_and_location(self):
        rules = RuleSet.parse(['! header', '@@||ImG.Example.^', '@@||img.example^'])
        self.assertEqual(len(rules), 1)
        hit = at_host(rules, 'img.example')
        self.assertEqual((hit.text, hit.line), ('@@||ImG.Example.^', 2))
        with self.assertRaises(AttributeError):
            hit.line = 4

    def test_rejects_whole_candidate_with_line_number(self):
        for bad in ('||example.org', '@||example.org^', '||a.test/|/x',
                    ' ||example.org^', '||example.org^ ', '/ads.*/', '/ads.*/$image',
                    '||example.org^$', 'x$script,important', 'x$image$script', '$script',
                    'example.org##.ad{color:red}', 'example.org#@#:unsupported', 'example.org#$#selector',
                    '[Adblock Plus]', r'\*ads', '@@', '*', '^*^', '||example/**#x',
                    '||https://example.org^', '||example.org:65536^', '||*.example.org^',
                    '||example.org:*', '||example.org:foo/', '||example.org:12x^',
                    '||^', '||.^', '||.a^', '||a..b^', '||a..^', '||-a.test^',
                    '||a-.test^', '||a_b^', '||K.test^', '||bücher.example^',
                    '||' + 'a' * 64 + '^', '||' + '.'.join(['a' * 63] * 4) + '^',
                    '||127.0.0.1^', '@@||192.0.2.1.^', '||127.1^', '||0x7f000001^',
                    '||::1^', '||[::1]^'):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(ValueError, r'\bline 4\b'):
                    RuleSet.parse(['', '||valid.example^', '! comment', bad])

    def test_ignores_ip_and_malformed_request_hosts(self):
        rules = RuleSet.parse(['||example^', '@@||k.example^'])
        for host in ('127.0.0.1', '192.0.2.1.', '::1', '[::ffff:192.0.2.1]',
                     'fe80::1%25eth.example', '', 'a..example', 'a.example..',
                     'K.example', 'user@other.example', 'a/b.example', 'host:80.example'):
            with self.subTest(host=host):
                self.assertIsNone(at_host(rules, host))

    def test_allows_alabels_single_labels_and_dns_length_limit(self):
        longest = '.'.join(['a' * 63] * 3 + ['a' * 61])
        for name in ('xn--bcher-kva.example', '3com.example', 'localhost', 'co.uk', longest):
            with self.subTest(name=name):
                rules = RuleSet.parse([f'||{name}.^'])
                self.assertTrue(at_host(rules, name.upper() + '.').block)

    def test_substring_index_does_not_require_a_token_boundary(self):
        for pattern, path in (('xy', '/axyz'), ('K', '/aKb'), ('BeAcOn', '/abeaconz'),
                              ('/collect?', '/collect?a=1'), ('%2f', '/p%2Fq')):
            with self.subTest(pattern=pattern):
                rules = RuleSet.parse([pattern])
                url = 'https://127.0.0.1' + path
                self.assertEqual(rules.match(url, '127.0.0.1', '', 'script').text, pattern)
        rules = RuleSet.parse(['/path?x=a.b'])
        self.assertIsNone(rules.match('https://example/path?x=aXb', 'example', '', 'script'))

    def test_url_anchors_and_ordered_globs(self):
        pattern = '|WSS://signal.test/*ping*end|'
        rules = RuleSet.parse([pattern])
        for url, matches in (
                ('wss://signal.test/beg/Ping123END', True),
                ('wss://signal.test/pingendend', True),
                ('wss://signal.test/pingend?', False),
                ('wss://signal.test/end/ping', False),
                ('https://other.test/?u=wss://signal.test/pingend', False)):
            with self.subTest(url=url):
                self.assertEqual(rules.match(url, url.split('/')[2], '', 'websocket') is not None,
                                 matches)

    def test_separator_or_eof_is_not_a_word_boundary(self):
        rules = RuleSet.parse(['/ad^'])
        for tail in ('', '/', '?x', '&z=1', ':a', '='):
            with self.subTest(tail=tail):
                self.assertTrue(rules.match('https://example/ad' + tail, 'example', '', '').block)
        for tail in ('z', '0', '_x', '-log', '.png', '%2F'):
            with self.subTest(tail=tail):
                self.assertIsNone(rules.match('https://example/ad' + tail, 'example', '', ''))

    def test_host_anchored_tail_starts_at_the_real_authority_boundary(self):
        lines = ['||ads.test/tracker^', '||ads.test?campaign=', '||ads.test:81/other',
                 '||img.test^track*pixel', '||name.test|']
        rules = RuleSet.parse(lines)
        for host, tail, expected in (
                ('a.ADS.test.', '/Tracker?q', 0),
                ('ads.test', '?campaign=sale', 1),
                ('ads.test', ':81/OTHER', 2),
                ('img.test', '/track-long-pixel', 3),
                ('sub.name.test.', '', 4),
                ('name.test', '/', None),
                ('ads.test', ':80/tracker', None),
                ('ads.test', '/tracker.gif', None),
                ('notads.test', '/tracker', None),
                ('ads.test.evil', '/tracker', None),
                ('ads.test', '/also/ads.test/tracker', None),
                ('evil', '/ads.test/tracker', None),
                ('evil', '/?url=https://ads.test/tracker', None),
                ('evil', '/%40ads.test/tracker', None)):
            with self.subTest(host=host, tail=tail):
                hit = rules.match('https://' + host + tail, host, '', 'other')
                self.assertEqual(hit.text if hit else None,
                                 lines[expected] if expected is not None else None)

    def test_explicit_port_requires_the_entire_written_port(self):
        rules = RuleSet.parse(['||example.test:80'])
        for tail, expected in ((':80', True), (':80/', True), (':80?q', True),
                               (':8080/', False), (':8', False), ('/', False)):
            with self.subTest(tail=tail):
                self.assertEqual(rules.match('http://example.test' + tail, 'example.test',
                                             '', '') is not None, expected)

    def test_exceptions_beat_blocks_across_indexes_with_options(self):
        site_block = '||cdn.example^$script,domain=news.test|~paid.news.test'
        url_exception = '@@/allow?*$script,domain=news.test'
        url_block = 'pixel$image'
        site_exception = '@@||safe.cdn.example^$image'
        lines = [site_block, url_exception, url_block, site_exception]
        for ordered in (lines, lines[::-1]):
            rules = RuleSet.parse(ordered)
            for host, tail, source, kind, expected in (
                    ('cdn.example', '/allow?v', 'news.test', 'script', url_exception),
                    ('cdn.example', '/x', 'news.test', 'script', site_block),
                    ('cdn.example', '/x', 'paid.news.test', 'script', None),
                    ('cdn.example', '/x', 'fakenews.test', 'script', None),
                    ('cdn.example', '/x', '', 'script', None),
                    ('safe.cdn.example', '/pixel', '', 'image', site_exception),
                    ('cdn.example', '/pixel', 'news.test', 'image', url_block),
                    ('cdn.example', '/pixel', 'news.test', 'font', None)):
                with self.subTest(host=host, tail=tail, source=source, kind=kind, first=ordered[0]):
                    hit = rules.match('https://' + host + tail, host, source, kind)
                    self.assertEqual(hit.text if hit else None, expected)
                    if hit:
                        self.assertEqual((hit.line, hit.block),
                                         (ordered.index(expected) + 1, not expected.startswith('@@')))

    def test_navigation_exceptions_and_network_rules_are_independent(self):
        rules = RuleSet.parse(['||sink.test^', '@@/pay-popup$popup',
                                    '||sink.test^$popup,redirect,domain=shop.test',
                                    '@@/network-only$document'])
        for path, source, kind, line in (
                ('/pay-popup', 'shop.test', 'popup', 2),
                ('/pay-popup', 'shop.test', 'redirect', 3),
                ('/pay-popup', 'shop.test', 'document', 1),
                ('/network-only', 'shop.test', 'popup', 3),
                ('/network-only', 'shop.test', 'document', 4),
                ('/else', 'another.test', 'popup', None),
                ('/else', 'another.test', 'image', 1)):
            with self.subTest(path=path, source=source, kind=kind):
                rule = rules.match('https://sink.test' + path, 'sink.test', source, kind)
                self.assertEqual(rule.line if rule else None, line)

    def test_navigation_options_cannot_broaden_network_rules(self):
        for bad in ('image,redirect', 'popup,~image', '~popup', '~redirect', 'redirect=empty'):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, 'line 1'):
                RuleSet.parse(['||shop.test^$' + bad])

    def test_generic_reason_follows_file_order_not_gram_order(self):
        rules = RuleSet.parse(['tail', 'prefix', 'TAIL'])
        self.assertEqual(len(rules), 2)
        hit = rules.match('https://example/prefix-tail', 'example', '', 'image')
        self.assertEqual((hit.line, hit.text), (1, 'tail'))


if __name__ == '__main__':
    unittest.main()
