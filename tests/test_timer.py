import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.request import ProxyHandler, Request, build_opener

from desktop import serve_local
from launcher import State


class TimerPersistenceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.data_dir = Path(temporary.name)
        self.data = {'days': {}, 'habits': [], 'settings': {}}
        self.running = {'phase': 'rest', 'remaining': 300, 'deadline': 1_793_160_000_000}
        self.paused = {'phase': 'rest', 'remaining': 218.375, 'deadline': None}
        self.opener = build_opener(ProxyHandler({}))

    def get_record(self, url):
        with self.opener.open(url + 'api/state', timeout=5) as response:
            return json.load(response)

    def save_record(self, url, record, **fields):
        request = Request(
            url + 'api/save',
            data=json.dumps({'revision': record['revision'], 'data': self.data, **fields}).encode(),
            headers={'Content-Type': 'application/json', 'X-Slowly-Token': record['token']},
        )
        with self.opener.open(request, timeout=5) as response:
            return json.load(response)

    def test_desktop_restores_deadline_and_pause_across_restarts(self):
        with serve_local(self.data_dir) as url:
            before = self.get_record(url)
            self.assertIsNone(before['timer'])
            self.save_record(url, before, timer=self.running)

        with serve_local(self.data_dir) as url:
            running = self.get_record(url)
            self.assertEqual(running['timer'], self.running)
            self.save_record(url, running, timer=self.paused)
            self.save_record(url, self.get_record(url))

        with serve_local(self.data_dir) as url:
            self.assertEqual(self.get_record(url)['timer'], self.paused)

    def test_completion_and_check_in_share_one_write(self):
        state = State(local_root=self.data_dir, timer_enabled=True)
        revision = state.save({'revision': 0, 'data': self.data, 'timer': self.running})['revision']
        before = state.data.read_bytes()
        transition = {
            'revision': revision,
            'data': {**self.data, 'days': {'2026-12-15': {'breaks': 1, 'values': {'h1': 1}}}},
            'timer': {'phase': 'work', 'remaining': 1800, 'deadline': None},
        }

        with patch('launcher.dump', side_effect=OSError('test write failure')):
            with self.assertRaises(OSError):
                state.save(transition)
        self.assertEqual(state.data.read_bytes(), before)
        self.assertEqual(state.record['timer'], self.running)
        self.assertEqual(state.record['data'], self.data)

        state.save(transition)
        reopened = State(local_root=self.data_dir, timer_enabled=True)
        self.assertEqual(reopened.record['timer'], transition['timer'])
        self.assertEqual(reopened.record['data'], transition['data'])
        with self.assertRaises(ValueError):
            reopened.save(transition)
        self.assertEqual(reopened.record['data']['days']['2026-12-15']['breaks'], 1)

    def test_invalid_snapshot_does_not_replace_saved_timer(self):
        state = State(local_root=self.data_dir, timer_enabled=True)
        state.save({'revision': 0, 'data': self.data, 'timer': self.paused})
        before = state.data.read_bytes()
        for invalid in (
            {**self.paused, 'phase': 'other'},
            {**self.paused, 'remaining': True},
            {**self.paused, 'remaining': float('nan')},
            {**self.paused, 'remaining': 10_801},
            {**self.paused, 'deadline': -1},
            {**self.paused, 'deadline': 1.5},
            {'phase': 'rest', 'remaining': 0},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                state.save({'revision': 1, 'data': self.data, 'timer': invalid})
        self.assertEqual(state.data.read_bytes(), before)
