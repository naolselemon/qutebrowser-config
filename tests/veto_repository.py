"""Exercise complete subscription candidates, including recovery after compiler changes."""
from contextlib import closing, nullcontext
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'config'))
from veto import matcher_codec
from veto.engine import RuleSet
from veto.repository import RuleRepository


class RepositoryTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.repo = RuleRepository(root / 'veto.txt', root / 'data')
        self.repo.manifest.write_text('ads https://lists.example/ads\nother https://lists.example/other\n')
        self.configured = self.repo.configured()
        self.repo.local.write_text('@@||allowed.ads.example^\n||go.example^$document\n')
        self.payload = (('ads', '[Adblock Plus]\n||ads.example^\n'),
                        ('other', '[Adblock Plus]\nnews.example##.sponsor\n'
                                  'news.example##+js(remove-class, promoted)\n'))
        self.first = self.repo.update(self.configured, self.payload, None)

    def restore(self):
        return self.repo.restore(missing_ok=False, required=True)

    def assert_first_policy(self, installed):
        rules = installed.rules
        self.assertEqual(rules.match('https://ads.example/a', 'ads.example', '', 'image'),
                         (True, '||ads.example^', 2, 'ads'))
        self.assertEqual(rules.match('https://allowed.ads.example/', 'allowed.ads.example', '', 'image'),
                         (False, '@@||allowed.ads.example^', 1, 'veto.txt'))
        self.assertEqual(rules.match('https://go.example/', 'go.example', '', 'document'),
                         (True, '||go.example^$document', 2, 'veto.txt'))
        self.assertEqual(list(rules.pages.reasons('news.example', 'cosmetic')),
                         [(False, 'other', 2, 'news.example##.sponsor')])
        self.assertEqual(list(rules.pages.reasons('news.example', 'scriptlet')),
                         [(False, 'other', 3, 'news.example##+js(remove-class, promoted)')])
        self.assertEqual(installed.page_bundle.program, self.first.page_bundle.program)

    def test_offline_hit_needs_neither_source_files_nor_compiler(self):
        self.repo.local.unlink()
        self.repo.manifest.unlink()
        with patch.object(RuleSet, 'from_sources', side_effect=AssertionError('recompiled on a hit')):
            loaded = self.restore()
        self.assertTrue(loaded.cache_hit)
        self.assert_first_policy(loaded)

    def test_cache_misses_repair_without_decoding_unchecked_payloads(self):
        path = self.repo.cache.path(self.first.version)
        original = path.read_bytes()
        for fault in ('missing', 'truncated', 'bit-flip', 'obsolete', 'oversize'):
            with self.subTest(fault=fault):
                change_format = nullcontext()
                if fault == 'missing':
                    path.unlink()
                elif fault == 'truncated':
                    path.write_bytes(original[:-1])
                elif fault == 'bit-flip':
                    path.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
                elif fault == 'obsolete':
                    change_format = patch.object(matcher_codec, 'FORMAT', matcher_codec.FORMAT + 1)
                else:
                    change_format = patch.object(matcher_codec, 'MAX_BYTES', 1)
                with change_format:
                    with patch.object(matcher_codec, 'decode', side_effect=AssertionError('unchecked cache')):
                        loaded = self.restore()
                    self.assertFalse(loaded.cache_hit)
                    self.assert_first_policy(loaded)
                    if fault != 'oversize':
                        self.assertTrue(self.restore().cache_hit, 'cache miss did not repair its entry')
                path.write_bytes(original)

    def test_checksummed_but_incompatible_payload_is_rebuilt(self):
        with patch.object(matcher_codec, 'encode', return_value=b'not a matcher'):
            self.repo.update(self.configured, self.payload, self.first.version)
        loaded = self.restore()
        self.assertFalse(loaded.cache_hit)
        self.assert_first_policy(loaded)
        self.assertTrue(self.restore().cache_hit)

    def test_same_generation_from_another_source_set_is_not_authoritative(self):
        other = RuleRepository(self.repo.local, self.repo.local.parent / 'other-data')
        self.repo.local.write_text('@@||ads.example^\n')
        foreign = other.update(self.configured, self.payload, None)
        self.assertFalse(foreign.rules.match('https://ads.example/', 'ads.example', '', 'image').block)
        self.assertEqual(foreign.version, self.first.version)
        self.repo.cache.path(self.first.version).write_bytes(other.cache.path(foreign.version).read_bytes())
        loaded = self.restore()
        self.assertFalse(loaded.cache_hit)
        self.assert_first_policy(loaded)
        self.assertTrue(self.restore().cache_hit)

    def test_unwritable_cache_does_not_prevent_publication_or_restore(self):
        # A directory can't be replaced by a file, even when this test runs as root.
        self.repo.cache.path(self.first.version + 1).mkdir()
        self.repo.local.write_text('@@||ads.example^\n')
        updated = self.repo.reload(self.first.version)
        loaded = self.restore()
        self.assertFalse(loaded.cache_hit)
        self.assertEqual(loaded.version, updated.version)
        self.assertFalse(loaded.rules.match('https://ads.example/a', 'ads.example', '', 'image').block)
        self.assertEqual(self.repo.store.read(previous=True)[0], self.first.version)

    def test_late_cache_writer_cannot_roll_back_canonical_generation(self):
        # Pause a repair after it compiles generation one. Publish generation two and roll
        # it back: now generation three has the same canonical digest, and reuses the slot.
        version, _, digest = self.repo.store.read_with_digest()
        self.repo.local.write_text('@@||ads.example^\n')
        second = self.repo.reload(version)
        self.assertTrue(self.restore().cache_hit)
        third = self.repo.rollback(second.version)
        self.assertTrue(self.restore().cache_hit)
        self.repo.cache.write(version, digest, self.first.rules)
        loaded = self.restore()
        self.assertEqual(loaded.version, third.version)
        self.assertFalse(loaded.cache_hit)
        self.assert_first_policy(loaded)
        self.assertTrue(self.restore().cache_hit)
        self.assertEqual(self.repo.store.read(previous=True)[0], second.version)

    def test_cached_generation_cannot_resurrect_corrupt_sqlite_sources(self):
        self.repo.local.write_text('@@||ads.example^\n')
        second = self.repo.reload(self.first.version)
        self.assertTrue(self.restore().cache_hit)
        with closing(sqlite3.connect(self.repo.store.path)) as db, db:
            db.execute('UPDATE sources SET body=? WHERE position=1 AND slot='
                       '(SELECT slot FROM snapshots WHERE generation=?)', (b'bad', second.version))
        loaded = self.restore()
        self.assertTrue(loaded.recovered)
        self.assertEqual(loaded.version, self.first.version)
        self.assert_first_policy(loaded)
        with closing(sqlite3.connect(self.repo.store.path)) as db, db:
            db.execute('UPDATE sources SET body=? WHERE position=1', (b'bad',))
        with self.assertRaisesRegex(ValueError, 'integrity'):
            self.restore()

    def test_absent_snapshot_ignores_orphan_cache_and_creates_no_data(self):
        self.repo.store.path.unlink()
        local = self.restore()
        self.assertIsNone(local.version)
        self.assertFalse(local.cache_hit)
        self.assertIsNone(local.rules.match('https://ads.example/', 'ads.example', '', 'image'))
        fresh_data = self.repo.local.parent / 'untouched-data'
        fresh = RuleRepository(self.repo.local, fresh_data).restore(missing_ok=False, required=True)
        self.assertIsNone(fresh.version)
        self.assertFalse(fresh_data.exists())

    def test_changed_manifest_and_incompatible_second_list_leave_every_source_unchanged(self):
        first = self.first.version
        bad = (('ads', '[Adblock Plus]\n||new.example^\n'), ('other', '[Adblock Plus]\na$unknown-option\n'))
        with self.assertRaisesRegex(ValueError, 'other'):
            self.repo.update(self.configured, bad, first)
        self.repo.manifest.write_text('other https://lists.example/other\n')
        with self.assertRaisesRegex(ValueError, 'configuration changed'):
            self.repo.update(self.configured, self.payload, first)
        self.assertEqual(self.repo.store.read(), (first, (('veto.txt', self.repo.local.read_text()), *self.payload)))
        self.assertIsNone(self.repo.store.read(previous=True))

    def test_incompatible_persisted_generation_recovers_read_only_then_can_roll_back(self):
        # Model an older compiler having accepted syntax this version cannot run.
        old = (('veto.txt', ''), ('ads', '[Adblock Plus]\nsite.test##+js(unsupported-hook)\n'))
        broken = self.repo.store.save(old, expected=self.first.version)
        self.repo.local.unlink()
        self.repo.manifest.unlink()
        restored = self.repo.restore(missing_ok=False, required=True)
        self.assertTrue(restored.recovered)
        self.assertEqual(restored.version, self.first.version)
        self.assertTrue(restored.rules.match('https://ads.example/banner', 'ads.example', '', 'image').block)
        self.assertEqual(self.repo.store.head(), broken, 'Offline restore must not write to the shared profile')
        repaired = self.repo.rollback(broken)
        self.assertFalse(repaired.recovered)
        self.assertEqual(repaired.labels, ('ads', 'other'))
        self.assertEqual(self.repo.restore(missing_ok=False, required=True).version, repaired.version)

    def test_offline_local_reload_and_intentional_unsubscribe(self):
        self.repo.local.write_text('@@||ads.example^\n')
        second = self.repo.reload(self.first.version)
        self.assertFalse(second.rules.match('https://ads.example/banner', 'ads.example', '', 'image').block)
        self.repo.manifest.write_text('! Remove both subscriptions\n')
        third = self.repo.update(self.repo.configured(), (), second.version)
        self.assertEqual(third.labels, ())
        self.assertIsNone(third.page_bundle)
        self.assertEqual(tuple(name for name, _ in self.repo.store.read(previous=True)[1]),
                         ('veto.txt', 'ads', 'other'))
        self.repo.local.unlink()
        with self.assertRaisesRegex(ValueError, 'empty policy'):
            self.repo.update((), (), third.version)
        self.assertEqual(self.repo.store.head(), third.version)


if __name__ == '__main__':
    unittest.main()
