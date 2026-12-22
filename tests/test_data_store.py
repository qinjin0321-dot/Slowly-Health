import copy
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import patch

import data_store
from data_store import DatabaseStore, SCHEMA_VERSION, StorageError


class DatabaseStoreTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.profile = Path(temporary.name)
        self.store = DatabaseStore(self.profile)
        self.record = {
            'revision': 5,
            'customEnvelope': {'marker': 'synthetic'},
            'data': {
                'days': {
                    '2026-12-01': {'habits': [0, 1], 'breaks': 2, 'warm': True, 'lids': [1], 'dry': '0',
                                   'values': {'h0': 1, 'h1': 2}, 'futureField': ['synthetic']},
                    '2026-12-02': {'breaks': 0, 'dry': '', 'values': {}, 'lids': []},
                    '2026-12-03': {'values': {'archived-custom': 4}, 'note': 'synthetic'},
                },
                'habits': [{'id': 'h0', 'n': 'synthetic', 'futureProperty': True},
                           {'id': 'h1', 'n': 'synthetic rest'}],
                'settings': {'work': 34, 'rest': 6, 'futureSetting': 7},
                'care': {'internal': False},
                'extension': {'previous-version': 'synthetic'},
            },
            'timer': {'phase': 'work', 'remaining': 100, 'deadline': None, 'seq': 4},
        }

    def seed(self, record=None):
        record = self.record if record is None else record
        path = self.store.legacy_path
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = b'\xef\xbb\xbf' + (json.dumps(record, ensure_ascii=False, indent=2) + '\r\n').encode('utf-8')
        path.write_bytes(raw)
        return raw

    def next_record(self, number):
        latest = copy.deepcopy(self.record)
        latest['revision'] += 1
        latest['data']['days']['2026-12-03']['breaks'] = number
        return latest

    def query(self, sql):
        db = sqlite3.connect(self.store.database_path)
        try:
            with db:
                return db.execute(sql).fetchall()
        finally:
            db.close()

    def test_migrates_legacy_once_and_preserves_exact_input_and_extensions(self):
        source = self.seed()
        self.assertEqual(self.store.load(), self.record)
        self.assertEqual(self.store.legacy_path.read_bytes(), source)
        summary = self.store.summary()
        self.assertEqual(summary['schemaVersion'], SCHEMA_VERSION)
        self.assertEqual((summary['recordDays'], summary['habitCheckIns'], summary['healthRecords']), (3, 4, 2))
        self.assertEqual(summary['migration']['unknownFields'], 5)
        self.assertEqual((self.profile / summary['migration']['backup']).read_bytes(), source)
        self.assertEqual(self.store.read_legacy_backup(self.profile / summary['migration']['backup']), self.record)
        self.assertEqual(DatabaseStore(self.profile).load(), self.record)
        self.assertEqual(len(list(self.store.migration_directory.glob('*.json'))), 1)
        self.assertEqual(self.query('SELECT count(*) FROM health_records'), [(3,)])
        self.assertEqual(self.query('SELECT count(*) FROM habit_checkins'), [(3,)])
        self.assertTrue(self.store.check_integrity()['ok'])

    def test_migration_failure_can_retry_with_same_backup(self):
        original = self.seed()
        with patch('data_store._write', side_effect=OSError('synthetic migration interruption')):
            with self.assertRaises(StorageError):
                self.store.load()
        self.assertEqual(self.store.legacy_path.read_bytes(), original)
        self.assertEqual(self.query('PRAGMA user_version'), [(0,)])
        self.assertEqual(self.store.load(), self.record)
        self.assertEqual(len(list(self.store.migration_directory.glob('*.json'))), 1)

    def test_rejects_corrupt_and_duplicate_json_without_overwriting(self):
        self.store.legacy_path.parent.mkdir()
        for raw in (b'{ incomplete', b'{"revision":5,"revision":6,"data":null}', b'{"revision":0,"data":{"days":NaN}}'):
            with self.subTest(raw=raw):
                self.store.legacy_path.write_bytes(raw)
                with self.assertRaises(StorageError):
                    self.store.load()
                self.assertEqual(self.store.legacy_path.read_bytes(), raw)
                self.assertEqual(self.query('PRAGMA user_version'), [(0,)])

    def test_new_empty_profile_accepts_same_revision_timer_changes(self):
        initial = self.store.load()
        self.assertEqual(initial, {'revision': 0, 'data': None})
        self.assertFalse(self.store.legacy_path.exists())
        next_record = {**initial, 'timer': self.record['timer']}
        self.store.save(next_record, expected_record=initial)
        self.assertEqual(json.loads(self.store.legacy_path.read_text('utf-8')), next_record)
        self.assertEqual(DatabaseStore(self.profile).load(), next_record)

    def test_failed_projection_write_rolls_back_sqlite_transaction(self):
        original = self.seed()
        self.assertEqual(self.store.load(), self.record)
        with patch('data_store._write_atomic', side_effect=OSError('synthetic disk failure')):
            with self.assertRaises(StorageError):
                self.store.save(self.next_record(7), expected_record=self.record)
        self.assertEqual(self.store.legacy_path.read_bytes(), original)
        self.assertEqual(self.store.read_backup(self.store.database_path), self.record)

    def test_failed_sqlite_commit_recovers_compatible_data_and_timer_projections(self):
        self.seed()
        before = self.store.load()
        real_open = data_store._open

        def deny_commit(action, argument, _other, _database, _trigger):
            if action == sqlite3.SQLITE_TRANSACTION and argument == 'COMMIT':
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        def interrupted_open(path, mode):
            connection = real_open(path, mode)
            connection.set_authorizer(deny_commit)
            return connection

        business = self.next_record(9)
        same_revision_timer = {**business, 'timer': {**business['timer'], 'seq': 5, 'remaining': 75}}
        for after in (business, same_revision_timer):
            with self.subTest(revision=after['revision'], timer=after['timer']['seq']):
                with patch('data_store._open', side_effect=interrupted_open):
                    with self.assertRaises(StorageError):
                        self.store.save(after, expected_record=before)
                self.assertEqual(self.store.read_backup(self.store.database_path), before)
                self.assertEqual(json.loads(self.store.legacy_path.read_text('utf-8')), after)
                self.assertEqual(DatabaseStore(self.profile).load(), after)
                before = after

    def test_reconciles_old_reader_modifications_and_interrupted_commit(self):
        self.seed()
        self.store.load()
        next_record = self.next_record(3)
        self.seed(next_record)
        self.assertEqual(DatabaseStore(self.profile).load(), next_record)
        self.assertEqual(len(list(self.store.migration_directory.glob('*.json'))), 2)
        timer_only = copy.deepcopy(next_record)
        timer_only['timer']['remaining'] -= 1
        timer_only['timer']['seq'] += 1
        self.seed(timer_only)
        self.assertEqual(DatabaseStore(self.profile).load(), timer_only)
        self.assertEqual(len(list(self.store.migration_directory.glob('*.json'))), 2)

    def test_stale_or_conflicting_mirror_is_never_silently_overwritten(self):
        old_raw = self.seed()
        self.store.load()
        next_record = self.next_record(7)
        self.store.save(next_record, expected_record=self.record)
        self.store.legacy_path.write_bytes(old_raw)
        with self.assertRaisesRegex(StorageError, '比数据库旧'):
            self.store.load()
        self.assertEqual(self.store.read_backup(self.store.database_path), next_record)
        self.assertEqual(self.store.legacy_path.read_bytes(), old_raw)

        conflicting = self.next_record(8)
        different_raw = self.seed(conflicting)
        with self.assertRaisesRegex(StorageError, '存在冲突'):
            self.store.load()
        self.assertEqual(self.store.legacy_path.read_bytes(), different_raw)
        self.assertEqual(self.store.read_backup(self.store.database_path), next_record)

    def test_newer_database_version_is_rejected_even_with_matching_json(self):
        original = self.seed()
        self.store.load()
        self.query(f'PRAGMA user_version={SCHEMA_VERSION + 1}')
        with self.assertRaisesRegex(StorageError, '更新的软件版本'):
            self.store.load()
        self.assertEqual(self.store.legacy_path.read_bytes(), original)
        self.assertEqual(self.query('PRAGMA user_version'), [(SCHEMA_VERSION + 1,)])

    def test_stable_ids_survive_updates_and_removed_entries_are_marked(self):
        self.seed()
        self.store.load()
        initial = self.query('SELECT record_key, stable_id, created_at FROM habits ORDER BY record_key')
        latest = self.next_record(7)
        latest['data']['habits'][0]['n'] = 'synthetic renamed'
        latest['data']['habits'].pop()
        self.store.save(latest, expected_record=self.record)
        self.assertEqual(initial, self.query('SELECT record_key, stable_id, created_at FROM habits ORDER BY record_key'))
        self.assertEqual(self.query('SELECT count(*) FROM habits WHERE deleted_at IS NOT NULL'), [(1,)])
        self.assertEqual(self.store.load(), latest)

    def test_consistent_backup_preserves_previous_data_and_rejects_corruption(self):
        self.seed()
        self.store.load()
        destination = self.profile / 'backup' / 'snapshot.sqlite3'
        self.store.backup_to(destination)
        self.store.save(self.next_record(7), expected_record=self.record)
        self.assertEqual(self.store.read_backup(destination), self.record)
        self.assertEqual(self.store.inspect_backup(destination)['revision'], self.record['revision'])
        destination.write_bytes(b'not a database')
        with self.assertRaises(StorageError):
            self.store.read_backup(destination)
        self.assertEqual(self.store.load(), self.next_record(7))

    def test_concurrent_writers_enforce_one_success_at_a_revision(self):
        self.seed()
        self.store.load()
        barrier = Barrier(2)

        def attempt(count):
            store = DatabaseStore(self.profile)
            barrier.wait(timeout=5)
            try:
                store.save(self.next_record(count), expected_revision=5, expected_record=self.record)
            except StorageError:
                return None
            return count

        with ThreadPoolExecutor(max_workers=2) as pool:
            successes = [result for result in pool.map(attempt, [7, 8]) if result is not None]
        self.assertEqual(len(successes), 1)
        value = self.next_record(successes[0])
        self.assertEqual(self.store.load(), value)
        self.assertEqual(json.loads(self.store.legacy_path.read_text('utf-8')), value)


if __name__ == '__main__':
    unittest.main()
