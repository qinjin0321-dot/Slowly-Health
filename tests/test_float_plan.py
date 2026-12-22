from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from daily_plan import float_operation
from launcher import State


class FloatPlanTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix='slowly-p05-float-plan-test-')
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name)
        self.state = self.open_profile()
        self.today = date.today()

    def open_profile(self):
        return State(local_root=self.path, updates_enabled=False, shared_timer=True, sqlite_enabled=True)

    def test_quick_create_retries_create_one_task_even_after_refresh_and_deletion(self):
        key = uuid4()
        request = {'requestId': str(key), 'title': '合成浮窗待办'}
        with ThreadPoolExecutor(max_workers=2) as executor:
            snapshots = list(executor.map(lambda _: self.state.float_plan_operation('add', request), range(2)))
        for snapshot in snapshots:
            self.assertEqual(snapshot['stats']['total'], 1)
            self.assertEqual(snapshot['items'][0]['id'], key.hex)
            self.assertEqual(snapshot['items'][0]['quadrant'], 'important')
        reopened = self.open_profile()
        item = reopened.plan_operation('list', {'date': self.today.isoformat()})['items'][0]
        reopened.plan_operation('delete', {'id': item['id'], 'version': item['version']})
        retry = reopened.float_plan_operation('add', {**request, 'requestId': key.hex})
        self.assertEqual(retry['items'], [])

    def test_float_snapshot_omits_private_details_and_shares_live_revision(self):
        item = self.state.plan_operation('save', {
            'title': '合成工作台任务', 'notes': '合成工作台备注', 'date': self.today.isoformat(),
            'time': '14:20', 'quadrant': 'urgent',
        })['item']
        original = self.state.float_plan_operation('list', {})
        self.assertEqual(original['revision'], self.state.float_plan_revision())
        self.assertEqual(set(original['items'][0]), {'id', 'title', 'quadrant', 'done', 'version'})
        completed = self.state.float_plan_operation('complete', {
            'id': item['id'], 'version': item['version'], 'done': True,
        })
        self.assertEqual(completed['stats']['done'], 1)
        self.assertGreater(completed['revision'], original['revision'])
        result = self.state.plan_operation('list', {'date': self.today.isoformat()})['items'][0]
        self.assertTrue(result['done'])
        self.assertEqual((result['time'], result['notes']), ('14:20', '合成工作台备注'))
        self.assertEqual(self.state.float_plan_operation('complete', {
            'id': item['id'], 'version': item['version'], 'done': True,
        }), completed)
        with self.assertRaisesRegex(ValueError, '刷新'):
            self.state.float_plan_operation('complete', {'id': item['id'], 'version': item['version'], 'done': False})

    def test_next_day_changes_view_and_cannot_modify_previous_days_task(self):
        today = self.today
        tomorrow = today + timedelta(days=1)
        add = {'requestId': uuid4().hex, 'title': '合成日界线待办', 'quadrant': 'neither'}
        early = float_operation(self.state, 'add', add, local_today=lambda: today)
        item = early['items'][0]
        late = float_operation(self.state, 'list', {}, local_today=lambda: tomorrow)
        self.assertEqual((late['date'], late['items']), (tomorrow.isoformat(), []))
        with self.assertRaisesRegex(ValueError, '今日待办'):
            float_operation(self.state, 'complete', {'id': item['id'], 'version': item['version'], 'done': True},
                            local_today=lambda: tomorrow)
        self.assertFalse(self.state.plan_operation('list', {'date': today.isoformat()})['items'][0]['done'])
        self.assertEqual(float_operation(self.state, 'add', add, local_today=lambda: tomorrow)['items'], [])
