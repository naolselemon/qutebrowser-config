"""Run with python tests/veto_matcher_codec.py; no browser or network needed."""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'config'))
from veto import engine, matcher_codec as codec
from veto.engine import RuleSet
from veto.options import Options
from veto.page_rules import PageRules


def packed(rows):
    return b''.join(json.dumps(row).encode('ascii') + b'\n' for row in rows)


class MatcherCodecTest(unittest.TestCase):
    def test_restores_host_and_gram_indexes_without_compiling_source(self):
        local = ('veto.txt', '! ignored\n||ads.test^\n@@||safe.ads.test^\n'
                 '||CDN.Test.^$xhr,domain=example.test|~except.example.test\n'
                 '|wss://signal.test/*ping*end|\n@@/ok?\nneedle\n'
                 '||cdn.test:8080$script\n||jump.test^$redirect\n'
                 '||popup.test^$popup\n||last.test|\n^100.0+200!^\n'
                 '||party.test^$3p,~font\n@@||party.test^$1p\n'
                 '||ip.test^$domain=192.0.2.1|[::1]\n'
                 'http\n||last.test^\n||ads.test^$image')
        remote = ('list', '[Adblock Plus]\n||remote.test^\n||another.test^\n'
                  '@@/ok?\n@@||override.ads.test^\n||ports.test:80\n')
        labels = local[0], remote[0]
        original = RuleSet.from_sources((local, remote))
        # A hit may rebuild safe regex chunks, but must restore both bucket
        # maps and validated option operands rather than run the ABP compiler.
        with (patch.object(engine._Compiler, 'add', side_effect=AssertionError),
              patch.object(engine._Index, 'add', side_effect=AssertionError),
              patch.object(PageRules, 'add', side_effect=AssertionError),
              patch.object(Options, 'parse', side_effect=AssertionError)):
            warm = codec.decode(codec.encode(original), labels)
        self.assertTrue(warm.has_navigation)
        self.assertEqual(len(warm), len(original))
        for host, path, source, kind, expected in (
                ('x.remote.test', '/', '', 'image', ('list', 2)),
                ('another.test', '/', '', 'other', ('list', 3)),
                ('x.ads.test', '/needle', '', 'image', ('veto.txt', 2)),
                ('safe.ads.test', '/', '', 'image', ('veto.txt', 3)),
                ('override.ads.test', '/ok?', '', 'image', ('list', 5)),
                ('ads.test', '/ok?', '', 'image', ('veto.txt', 6)),
                ('cdn.test', '/', 'sub.example.test', 'xmlhttprequest', ('veto.txt', 4)),
                ('cdn.test', '/', 'except.example.test', 'xmlhttprequest', None),
                ('cdn.test', ':8080/file', '', 'script', ('veto.txt', 8)),
                ('cdn.test', ':80801/file', '', 'script', None),
                ('signal.test', '/ping/xend', '', 'websocket', ('veto.txt', 5)),
                ('signal.test', '/ping/xend/more', '', 'websocket', None),
                ('jump.test', '/', '', 'redirect', ('veto.txt', 9)),
                ('jump.test', '/', '', 'image', None),
                ('popup.test', '/', '', 'popup', ('veto.txt', 10)),
                ('popup.test', '/', '', 'redirect', None),
                ('last.test', '', '', 'script', ('veto.txt', 11)),
                ('last.test', '/', '', 'script', ('veto.txt', 17)),
                ('misc.test', '/100.0+200!', '', 'other', ('veto.txt', 12)),
                ('misc.test', '/100x0+200!', '', 'other', None),
                ('party.test', '/', 'other.org', 'script', ('veto.txt', 13)),
                ('party.test', '/', 'other.org', 'font', None),
                ('party.test', '/', 'sub.party.test', 'script', ('veto.txt', 14)),
                ('ip.test', '/', '::1', 'other', ('veto.txt', 15)),
                ('ip.test', '/', '192.0.2.1', 'other', ('veto.txt', 15)),
                ('ports.test', ':80/file', '', 'other', ('list', 6)),
                ('ports.test', ':800/file', '', 'other', None)):
            with self.subTest(host=host, path=path, source=source, kind=kind):
                # Use wss to avoid the 'http' rule except in the explicit tie below.
                args = 'wss://' + host + path, host, source, kind
                hit = warm.match(*args)
                self.assertEqual(hit, original.match(*args))
                self.assertEqual((hit.source, hit.line) if hit else None, expected)
        self.assertEqual(warm.match('https://misc.test/needle', 'misc.test', '', 'image').line, 7)

    def test_page_program_and_first_winning_explanations(self):
        labels = 'veto.txt', 'feed', 'dups'
        source = ((labels[0], '##.global\none.test,two.test,~skip.one.test##.ad\n'
                   'one.test##.ad\none.test##+js(rc, ad, , stay complete)\n'),
                  (labels[1], '[Adblock]\ntwo.test#@#.ad\n'
                   'one.test##+js(set-attr, #tag, data-x, 001)\n'
                   'except.one.test#@#+js(remove-class, ad, , complete stay)'),
                  (labels[2], '[Adblock]\n##.global'))
        original = RuleSet.from_sources(source)
        with patch.object(PageRules, 'add', side_effect=AssertionError):
            warm = codec.decode(codec.encode(original), labels)
        # Rewriting a warm cache must preserve the source with only duplicates.
        warm = codec.decode(codec.encode(warm), labels)
        self.assertEqual(warm.pages.payload(), original.pages.payload())
        self.assertEqual(len(warm), len(original))
        for host in ('one.test', 'two.test', 'skip.one.test', 'except.one.test', 'other.org'):
            for kind in ('cosmetic', 'scriptlet'):
                self.assertEqual(list(warm.pages.reasons(host, kind)),
                                 list(original.pages.reasons(host, kind)))
        self.assertIn((True, 'feed', 4, source[1][1].splitlines()[3]),
                      list(warm.pages.reasons('except.one.test', 'scriptlet')))

    def test_host_batches_preserve_lines_across_gaps_and_sources(self):
        lines = [f'||h{i}.test^' for i in range(1100)]
        lines.insert(530, '! intermediate comment')
        labels = 'veto.txt', 'remote'
        source = ((labels[0], '\n'.join(lines)), (labels[1], '[Adblock]\n||h1100.test^'))
        rules = codec.decode(codec.encode(RuleSet.from_sources(source)), labels)
        for i in (0, 511, 512, 529, 530, 1042, 1099, 1100):
            host = f'h{i}.test'
            hit = rules.match(f'https://{host}/', host, '', 'document')
            reason = (labels[1], 2) if i == 1100 else (labels[0], i + 1 + (i >= 530))
            self.assertEqual((hit.source, hit.line, hit.text), (*reason, f'||{host}^'))

    def test_rejects_malformed_indexes_and_unsafe_page_operands(self):
        labels = ('veto.txt',)
        header = ['veto', codec.FORMAT, labels, 1]
        for row in (
                ['h', 0, ['a.test']], ['h', True, ['a.test']], ['h', 1, ['A.Test']],
                ['h', 1, ['127.1']], ['h', 1, []], ['h', 1 << 18, ['a.test']],
                ['n', 'a.test', 1, 'reason', -1, None, 0],
                ['g', 'pat', 1, 'reason', 0, '(?P<evil>.*)', 0],
                ['g', 'bad', 1, 'reason', 0, 'not-present', 0],
                ['p', 1, 'reason', [], [], False, '.ad{background:url(//x)}'],
                ['p', 1, 'reason', [], [], False, ['remove-class', 'ad']],
                ['p', 1, 'reason', ['a.test'], [], False, ['new-scriptlet']],
                ['p', 1, 'reason', ['a.test'], [], False, ['remove-class', 'bad;alert(1)']],
                ['p', 1, 'reason', ['a.test'], [], False, ['set-attr', '#ok', 'onload', '1']],
                ['p', 1, 'reason', ['a.test'], [], False, [False]],
                ['p', 1, 'reason', [], ['x.test', 'x.test'], False, '.ad'],
                ['o', True, 0, [], [], None], ['o', 1, 1, [], [], None],
                ['o', 0, 0, [], [], 'third-party'], ['o', 0, 0, ['Bad Name'], [], None],
                ['z'], [], [False]):
            with self.subTest(row=row), self.assertRaises(ValueError):
                rows = [header, row]
                if row and row[0] == 'o':
                    rows.append(['n', 'a.test', 1, '||a.test^', 1, None, 0])
                codec.decode(packed(rows), labels)
        for data in (b'', b'\xff\n', b'not JSON\n', packed([header]),
                     packed([header, ['h', 1, ['a.test']]])[:-1],
                     packed([['veto', codec.FORMAT + 1, labels, 0]]),
                     packed([['veto', codec.FORMAT, ['veto.txt', 'other'], 0]]),
                     packed([['veto', codec.FORMAT, labels, 2], ['h', 1, ['a.test', 'a.test']]]),
                     packed([['veto', codec.FORMAT, labels, 2], ['h', 1, ['a.test']],
                             ['p', 1, '##.ad', [], [], False, '.ad']])):
            with self.subTest(data=data[:100]), self.assertRaises(ValueError):
                codec.decode(data, labels)


if __name__ == '__main__':
    unittest.main()
