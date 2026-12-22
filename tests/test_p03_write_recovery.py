import copy
import errno
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from data_store import DatabaseStore, StorageError


INTERRUPTED_WRITE = '''
import json
import os
from pathlib import Path
import sys

from data_store import DatabaseStore

profile, boundary, original, amended = sys.argv[1:]
store = DatabaseStore(profile)
replace = Path.replace

def interrupted_replace(temporary, destination):
    if destination != store.legacy_path:
        return replace(temporary, destination)
    if boundary == 'after-replace':
        replace(temporary, destination)
    os._exit(71)

Path.replace = interrupted_replace
store.save(json.loads(amended), expected_record=json.loads(original))
'''


class P03WriteRecoveryTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.profile = Path(temporary.name)
        self.store = DatabaseStore(self.profile)
        self.baseline = {
            'revision': 9,
            'data': {
                'days': {'2026-12-20': {'values': {'focus': 1}, 'note': 'synthetic', 'breaks': 0}},
                'habits': [{'id': 'focus', 'n': 'synthetic', 'g': 'synthetic'}],
                'habitGroups': ['synthetic', 'empty synthetic'],
                'settings': {'work': 30, 'rest': 5},
                'care': {},
            },
            'timer': {'phase': 'work', 'remaining': 260, 'deadline': None, 'seq': 4},
        }
        self.store.legacy_path.parent.mkdir(parents=True)
        self.store.legacy_path.write_text(json.dumps(self.baseline), encoding='utf-8')
        self.baseline_bytes = self.store.legacy_path.read_bytes()
        self.assertEqual(self.store.load(), self.baseline)
        self.amended = copy.deepcopy(self.baseline)
        self.amended['revision'] += 1
        self.amended['data']['days']['2026-12-20']['breaks'] = 1
        self.amended['timer']['remaining'] = 249
        self.amended['timer']['seq'] += 1

    def interrupt_child(self, boundary):
        completed = subprocess.run(
            [sys.executable, '-c', INTERRUPTED_WRITE, str(self.profile), boundary,
             json.dumps(self.baseline), json.dumps(self.amended)],
            cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(completed.returncode, 71, completed.stderr)

    def assert_consistent(self, expected):
        self.assertEqual(json.loads(self.store.legacy_path.read_bytes()), expected)
        self.assertEqual(self.store.read_backup(self.store.database_path), expected)
        self.assertTrue(self.store.check_integrity()['ok'])
        migrated = self.store.summary()['migration']['backup']
        self.assertEqual((self.profile / migrated).read_bytes(), self.baseline_bytes)

    def test_process_death_before_compatibility_replace_retains_original_and_allows_retry(self):
        self.interrupt_child('before-replace')
        restarted = DatabaseStore(self.profile)
        self.assertEqual(restarted.load(), self.baseline)
        self.assertEqual(restarted.legacy_path.read_bytes(), self.baseline_bytes)
        self.assert_consistent(self.baseline)
        self.assertEqual(restarted.save(self.amended, expected_record=self.baseline), self.amended)
        self.assert_consistent(self.amended)

    def test_process_death_after_compatibility_replace_recovers_exact_mutation_once(self):
        self.interrupt_child('after-replace')
        self.assertEqual(json.loads(self.store.legacy_path.read_bytes()), self.amended)
        restarted = DatabaseStore(self.profile)
        self.assertEqual(restarted.load(), self.amended)
        self.assert_consistent(self.amended)
        with self.assertRaisesRegex(StorageError, '已在其他窗口或进程修改'):
            restarted.save(self.amended, expected_record=self.baseline)
        self.assertEqual(DatabaseStore(self.profile).load(), self.amended)
        self.assert_consistent(self.amended)

    def test_disk_full_during_mirror_flush_rolls_back_both_and_allows_retry(self):
        with patch.object(os, 'fsync', side_effect=OSError(errno.ENOSPC, 'synthetic disk full')):
            with self.assertRaises(StorageError):
                self.store.save(self.amended, expected_record=self.baseline)
        self.assertEqual(self.store.legacy_path.read_bytes(), self.baseline_bytes)
        self.assertFalse(list(self.store.legacy_path.parent.glob('.writing-*')))
        self.assert_consistent(self.baseline)
        self.assertEqual(self.store.save(self.amended, expected_record=self.baseline), self.amended)
        self.assert_consistent(self.amended)

    def test_mirror_replace_permission_failure_leaves_original_files_and_allows_retry(self):
        with patch.object(Path, 'replace', side_effect=PermissionError(errno.EACCES, 'synthetic file lock')):
            with self.assertRaises(StorageError):
                self.store.save(self.amended, expected_record=self.baseline)
        self.assertEqual(self.store.legacy_path.read_bytes(), self.baseline_bytes)
        self.assertFalse(list(self.store.legacy_path.parent.glob('.writing-*')))
        self.assert_consistent(self.baseline)
        self.assertEqual(self.store.save(self.amended, expected_record=self.baseline), self.amended)
        self.assert_consistent(self.amended)

    def test_missing_mirror_is_rebuilt_from_sqlite(self):
        self.store.save(self.amended, expected_record=self.baseline)
        self.store.legacy_path.unlink()
        self.assertEqual(DatabaseStore(self.profile).load(), self.amended)
        self.assert_consistent(self.amended)


if __name__ == '__main__':
    unittest.main()
