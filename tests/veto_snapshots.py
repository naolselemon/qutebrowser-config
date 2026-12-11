"""Run with python tests/veto_snapshots.py; uses disposable offline profiles only."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from textwrap import dedent
from threading import Barrier
import unittest
from unittest.mock import patch

CONFIG = Path(__file__).resolve().parents[1] / 'config'
sys.path.insert(0, str(CONFIG))
from veto import snapshots


LOCAL = (('veto.txt', '! local\r\n||é.example^\n'),)
ONE = LOCAL + (('ads', ''), ('track', '! ☃\nfoo\x00bar'))
TWO = LOCAL + (('track', '! ☃\nfoo\x00bar'), ('ads', ''))
THREE = (('veto.txt', '! replacement'),)


class SnapshotTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'my ?profile#' / 'rules.sqlite'
        self.store = snapshots.SnapshotStore(self.path)

    def test_absent_store_is_not_created_by_reads_or_stale_operations(self):
        self.assertIsNone(self.store.head())
        self.assertIsNone(self.store.read())
        self.assertIsNone(self.store.read(previous=True))
        with self.assertRaises(ValueError):
            self.store.save(ONE, expected=3)
        with self.assertRaises(ValueError):
            self.store.rollback(expected=3)
        with self.assertRaises(ValueError):
            self.store.save((), expected=None)
        self.assertFalse(self.path.parent.exists())

    def test_offline_reopen_preserves_exact_sources_and_rollback_slot(self):
        first = self.store.save(ONE, expected=None)
        with self.assertRaisesRegex(ValueError, 'No previous'):
            self.store.rollback(first)
        second = self.store.save(TWO, expected=first)
        reopened = snapshots.SnapshotStore(self.path)
        self.assertEqual(reopened.read(), (second, TWO))
        self.assertEqual(reopened.save(TWO, expected=second), second)
        self.assertEqual(reopened.read(previous=True), (first, ONE))
        third = reopened.save(THREE, expected=second)
        self.assertEqual(reopened.read(previous=True), (second, TWO))
        restored = reopened.rollback(third)
        self.assertGreater(restored, third)
        self.assertEqual(self.store.read(), (restored, TWO))
        self.assertEqual(self.store.read(previous=True), (third, THREE))
        # The active bytes match generation two, but neither stale update nor rollback may pass.
        with self.assertRaises(ValueError):
            self.store.save(ONE, expected=second)
        with self.assertRaises(ValueError):
            self.store.rollback(expected=second)
        self.assertEqual(self.store.head(), restored)

    def test_only_one_writer_can_publish_against_the_same_generation(self):
        first = self.store.save(ONE, expected=None)
        barrier = Barrier(2)

        def update(payload):
            store = snapshots.SnapshotStore(self.path)
            barrier.wait(timeout=5)
            try:
                return store.save(payload, expected=first), payload
            except ValueError as error:
                self.assertIn('changed', str(error))
                return None

        with ThreadPoolExecutor(2) as pool:
            winners = [r for r in pool.map(update, (TWO, THREE)) if r is not None]
        self.assertEqual(winners, [self.store.read()])
        self.assertEqual(self.store.read(previous=True), (first, ONE))

    def test_process_dying_between_row_writes_and_commit_publishes_nothing(self):
        first = self.store.save(ONE, expected=None)
        second = self.store.save(TWO, expected=first)
        child = dedent('''\
            from pathlib import Path
            import os, sys
            sys.path.insert(0, sys.argv[1])
            from veto import snapshots
            connect = snapshots.sqlite3.connect
            def armed_connect(*args, **kwargs):
                db = connect(*args, **kwargs)
                db.execute('PRAGMA cache_size=4')  # Spill dirty pages before COMMIT.
                db.set_trace_callback(lambda sql: os._exit(73) if sql == 'COMMIT' else None)
                return db
            snapshots.sqlite3.connect = armed_connect
            store = snapshots.SnapshotStore(Path(sys.argv[2]))
            store.save((('veto.txt', 'x' * 1024**2),), expected=int(sys.argv[3]))
            ''')
        result = subprocess.run([sys.executable, '-c', child, str(CONFIG), str(self.path),
                                 str(second)], timeout=10, capture_output=True, text=True)
        self.assertEqual(result.returncode, 73, result.stderr)
        reopened = snapshots.SnapshotStore(self.path)
        self.assertEqual(reopened.read(), (second, TWO))
        self.assertEqual(reopened.read(previous=True), (first, ONE))

    def test_integrity_failure_allows_recovery_without_loading_broken_active_rules(self):
        first = self.store.save(ONE, expected=None)
        second = self.store.save(TWO, expected=first)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('UPDATE sources SET body=? WHERE position=1 AND slot='
                       '(SELECT slot FROM snapshots WHERE generation=?)', (b'tampered', second))
        with self.assertRaisesRegex(ValueError, 'integrity'):
            self.store.read()
        with self.assertRaisesRegex(ValueError, 'integrity'):
            self.store.save(TWO, expected=second)
        self.assertEqual(self.store.read(previous=True), (first, ONE))
        restored = self.store.rollback(self.store.head())
        self.assertEqual(self.store.read(), (restored, ONE))

    def test_bounded_read_of_corrupt_oversized_record(self):
        first = self.store.save(ONE, expected=None)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('UPDATE sources SET body=zeroblob(65536) WHERE position=0')
        # Enforce a small bound in SQLite so this doesn't need a large test fixture.
        with patch.object(snapshots, '_MAX_BYTES', 4096):
            with self.assertRaisesRegex((OSError, ValueError), 'too big|size limit'):
                self.store.read()
        self.assertEqual(self.store.head(), first)

    def test_unrelated_database_is_not_claimed_or_modified(self):
        self.path.parent.mkdir()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('CREATE TABLE unrelated (value)')
            db.execute('INSERT INTO unrelated VALUES (42)')
        with self.assertRaisesRegex(ValueError, 'Incompatible'):
            self.store.save(ONE, expected=None)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('SELECT * FROM unrelated').fetchall(), [(42,)])
            self.assertEqual(db.execute('PRAGMA application_id').fetchone(), (0,))


if __name__ == '__main__':
    unittest.main()
