from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from data_backup import DataBackups
from data_store import DatabaseStore, copy_database
from desktop import AlreadyRunning, single_instance
import desktop_update
from tools.recover_p03_data import recover_profile


def example_record():
    return {'revision': 1, 'data': {
        'habits': [{'id': 'h1', 'name': '合成习惯'}],
        'days': {'2026-12-21': {'values': {'h1': 2}, 'body': {'dry': 3}, 'breaks': 1}},
        'settings': {'work': 12, 'rest': 8},
    }}


class DataBackupTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.profile = Path(temporary.name).resolve()
        self.store = DatabaseStore(self.profile)
        self.record = example_record()
        self.store.save(self.record, expected_revision=0)
        self.backups = DataBackups(self.profile, self.store)

    def test_manual_backup_and_preview_bind_the_exact_content(self):
        first = self.backups.create('manual')
        second = self.backups.create('before-import')
        self.assertNotEqual(first['id'], second['id'])
        self.assertEqual(self.backups.history(), [second, first])
        metadata, digest, record = self.backups.preview(first['id'])
        self.assertEqual((metadata, record), (first, self.record))
        self.assertEqual(self.backups.preview(first['id'], expected_digest=digest)[2], self.record)
        with self.assertRaisesRegex(ValueError, '内容校验失败'):
            self.backups.preview(first['id'], expected_digest='0' * 64)
        with self.assertRaisesRegex(ValueError, '未找到'):
            self.backups.preview('../../health.sqlite3')

        path = self.profile / 'backup' / 'database' / first['id'].removeprefix('local-') / 'health.sqlite3'
        with path.open('ab') as file:
            file.write(b'damaged fixture')
        with self.assertRaisesRegex(ValueError, '内容校验失败'):
            self.backups.preview(first['id'], expected_digest=digest)
        self.assertEqual(self.store.load(), self.record)

    def test_automatic_schedule_only_prunes_its_own_valid_files(self):
        now = datetime(2026, 12, 21, 12, tzinfo=timezone.utc)
        self.assertEqual(self.backups.settings(), {'enabled': True, 'intervalDays': 1})
        self.backups.configure(False, 3)
        self.assertIsNone(self.backups.run_due())
        self.assertEqual(DataBackups(self.profile, self.store).settings(), {'enabled': False, 'intervalDays': 3})
        with self.assertRaises(ValueError):
            self.backups.configure(True, 31)
        self.backups.configure(True, 2)
        with patch('data_backup.AUTO_KEEP', 2), patch('data_backup.utc_now', return_value=now) as clock:
            manual = self.backups.create()
            self.assertIsNone(self.backups.run_due())
            clock.return_value = now + timedelta(days=2)
            auto_old = self.backups.run_due()
            self.assertEqual(auto_old['reason'], 'auto')
            self.assertIsNone(self.backups.run_due())
            clock.return_value = now + timedelta(days=4)
            auto_mid = self.backups.run_due()
            clock.return_value = now + timedelta(days=6)
            auto_new = self.backups.run_due()
        self.assertEqual(self.backups.history(), [auto_new, auto_mid, manual])

    def test_migration_and_upgrade_backups_appear_and_can_be_previewed(self):
        payload = json.dumps(self.record, ensure_ascii=False).encode('utf-8')
        digest = hashlib.sha256(payload).hexdigest()
        migration = self.profile / 'backup' / 'migration' / f'health-{digest}.json'
        migration.parent.mkdir(parents=True)
        migration.write_bytes(payload)
        legacy = self.profile / 'backup' / '20261221-201222-001234-daily.json'
        legacy.write_bytes(payload)
        stage = self.profile / (desktop_update.STAGE_PREFIX + 'fixture')
        desktop_update.snapshot_profile(self.profile, stage)

        by_reason = {item['reason']: item for item in self.backups.history()}
        self.assertEqual(set(by_reason), {'legacy', 'migration', 'upgrade'})
        self.assertEqual(by_reason['migration']['format'], 'json')
        self.assertEqual(by_reason['upgrade']['format'], 'sqlite')
        for backup in by_reason.values():
            self.assertEqual(self.backups.preview(backup['id'])[2], self.record)

    @unittest.skipUnless(sys.platform == 'win32', 'Windows desktop profile lock')
    def test_offline_recovery_keeps_damaged_profile_and_creates_a_verified_new_profile(self):
        selected = self.backups.create()
        _, digest, _ = self.backups.preview(selected['id'])
        damaged = {
            self.store.database_path: b'corrupt database fixture',
            self.store.legacy_path: b'corrupt compatibility fixture',
            self.profile / 'data' / 'health.sqlite3-wal': b'old journal fixture',
        }
        for path, raw in damaged.items():
            path.write_bytes(raw)
        (self.profile / 'desktop-window.json').write_text('{"position":[12,34]}', encoding='utf-8')
        (self.profile / 'desktop-update.json').write_text('{invalid', encoding='utf-8')
        self.assertEqual(self.backups.preview(selected['id'])[2], self.record)
        with TemporaryDirectory() as temporary:
            target = Path(temporary).resolve() / 'recovered'
            with single_instance(self.profile):
                with self.assertRaises(AlreadyRunning):
                    recover_profile(self.profile, target, selected['id'], digest)
            with self.assertRaisesRegex(ValueError, '内容校验失败'):
                recover_profile(self.profile, target, selected['id'], '0' * 64)
            self.assertFalse(target.exists())
            result = recover_profile(self.profile, target, selected['id'], digest)
            self.assertEqual(result['profile'], str(target))
            self.assertEqual(result['copiedSettings'], ['desktop-window.json'])
            self.assertEqual(result['unreadableSettings'], ['desktop-update.json'])
            self.assertEqual(DatabaseStore(target).load(), self.record)
            with self.assertRaisesRegex(ValueError, '还不存在的恢复目录'):
                recover_profile(self.profile, target, selected['id'], digest)
        for path, raw in damaged.items():
            self.assertEqual(path.read_bytes(), raw)


class UpdateDatabaseBackupTests(unittest.TestCase):
    def test_native_backup_reads_committed_wal_and_omits_uncommitted_rows(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            database = root / 'source.sqlite3'
            snapshot = root / 'backup' / 'health.sqlite3'
            with closing(sqlite3.connect(database)) as source:
                source.execute('PRAGMA journal_mode=WAL')
                source.execute('PRAGMA wal_autocheckpoint=0')
                source.execute('CREATE TABLE sample (value INTEGER NOT NULL)')
                source.execute('INSERT INTO sample VALUES (42)')
                source.commit()
                source.execute('INSERT INTO sample VALUES (43)')
                self.assertTrue(database.with_suffix('.sqlite3-wal').is_file())
                copy_database(database, snapshot)
            with closing(sqlite3.connect(snapshot)) as result:
                self.assertEqual(result.execute('SELECT value FROM sample').fetchall(), [(42,)])
                self.assertEqual(result.execute('PRAGMA journal_mode').fetchone(), ('delete',))

    def test_update_rollback_restores_database_without_candidate_journals(self):
        with TemporaryDirectory() as temporary:
            profile = Path(temporary).resolve()
            database = DatabaseStore(profile)
            original = example_record()
            database.save(original, expected_revision=0)
            stage = profile / (desktop_update.STAGE_PREFIX + 'fixture')
            archive = desktop_update.snapshot_profile(profile, stage)
            changed = {'revision': 2, 'data': {**original['data'], 'days': {}}}
            database.save(changed, expected_revision=1)

            paths = [profile / name for name in desktop_update.DATABASE_SIDECARS]
            for path in paths:
                path.write_bytes(b'candidate fixture content')
            desktop_update.restore_profile(profile, archive)
            self.assertEqual(DatabaseStore(profile).load(), original)
            for path in paths:
                self.assertFalse(path.exists())
                self.assertEqual((archive / 'failed-version' / path.relative_to(profile)).read_bytes(),
                                 b'candidate fixture content')

    def test_backup_from_legacy_profile_quarantines_failed_migration_database(self):
        with TemporaryDirectory() as temporary:
            profile = Path(temporary).resolve()
            legacy = profile / 'data' / 'health.json'
            legacy.parent.mkdir()
            raw = json.dumps(example_record(), ensure_ascii=False).encode('utf-8')
            legacy.write_bytes(raw)
            stage = profile / (desktop_update.STAGE_PREFIX + 'fixture')
            archive = desktop_update.snapshot_profile(profile, stage)

            database = DatabaseStore(profile)
            self.assertEqual(database.load(), example_record())
            desktop_update.restore_profile(profile, archive)
            self.assertEqual(legacy.read_bytes(), raw)
            self.assertFalse(database.database_path.exists())
            self.assertTrue((archive / 'failed-version' / desktop_update.DATABASE_FILE).is_file())
