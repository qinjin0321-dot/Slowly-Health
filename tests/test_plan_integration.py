from datetime import date, datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from daily_plan import KEY
from desktop import desktop_runtime
from launcher import State


class PlanIntegrationTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix='slowly-plan-integration-')
        self.addCleanup(temporary.cleanup)
        self.profile = Path(temporary.name)
        self.day = date.today().isoformat()
        fixture = self.profile / 'data' / 'health.json'
        fixture.parent.mkdir()
        self.original = {
            'days': {self.day: {'breaks': 2, 'lids': [], 'values': {'h1': 2}, 'dry': '4'}},
            'habits': [{'id': 'h1', 'n': '合成护眼', 'type': 'count', 'goal': 2}],
            'settings': {'work': 30, 'rest': 5}, 'care': {'appointment': True},
        }
        fixture.write_text(json.dumps({'revision': 1, 'data': self.original}), encoding='utf-8')

    def state(self):
        return State(local_root=self.profile, updates_enabled=False, shared_timer=True, sqlite_enabled=True)

    def test_local_http_schedule_is_private_and_review_does_not_change_habit_credit(self):
        with desktop_runtime(self.profile) as (url, _):
            opener = build_opener(ProxyHandler({}))

            def get(path):
                with opener.open(url + path, timeout=3) as response:
                    return json.load(response)

            def post(path, payload, token=None):
                headers = {'Content-Type': 'application/json'}
                if token:
                    headers['X-Slowly-Token'] = token
                request = Request(url + path, json.dumps(payload).encode(), headers=headers)
                with opener.open(request, timeout=3) as response:
                    return json.load(response)

            session = get('api/state')
            self.assertTrue(session['dailyPlan'])
            with self.assertRaises(HTTPError) as denied:
                post('api/plan/list', {'date': self.day})
            self.assertEqual(denied.exception.code, 403)

            token = session['token']
            item = post('api/plan/save', {'title': '合成计划', 'date': self.day,
                                          'quadrant': 'important-urgent'}, token)['item']
            post('api/plan/complete', {'id': item['id'], 'version': item['version'], 'done': True}, token)
            refreshed = get('api/state')
            self.assertNotIn(KEY, refreshed['data'])
            self.assertEqual(refreshed['data']['days'], self.original['days'])
            day = post('api/health/day', {'date': self.day}, token)
            self.assertEqual((day['plan']['done'], day['plan']['total']), (1, 1))
            self.assertEqual(day['habits'], {'done': 1, 'total': 1})
            self.assertNotIn('合成计划', json.dumps(day, ensure_ascii=False))

    def test_complete_backups_restore_plans_and_older_portable_backups_preserve_them(self):
        state = self.state()
        self.addCleanup(state.stop_services)
        item = state.plan_operation('save', {'title': '合成待办', 'date': self.day, 'quadrant': 'important'})['item']
        details = state.data_management
        exported = details.operation('export', {})['record']
        self.assertEqual(exported['data'][KEY]['items'][item['id']]['title'], '合成待办')
        details.operation('backup', {})
        archive = next(row for row in details.operation('info', {})['backups'] if row['reason'] == 'manual')
        state.plan_operation('delete', {'id': item['id'], 'version': item['version']})
        preview = details.operation('restore-preview', {'id': archive['id']})
        details.operation('restore', {'id': preview['id'], 'token': preview['token']})
        result = self.state().plan_operation('list', {'date': self.day})
        self.assertEqual([row['id'] for row in result['items']], [item['id']])
        self.assertNotEqual(result['items'][0]['version'], item['version'])

        legacy = json.dumps({'revision': 1, 'data': self.original})
        preview = details.operation('import-preview', {'json': legacy})
        self.assertIn('现有日程', preview['message'])
        details.operation('restore', {'id': preview['id'], 'token': preview['token']})
        self.assertEqual(self.state().plan_operation('list', {'date': self.day})['stats']['total'], 1)

    def test_planning_reminder_is_opt_in_local_window_and_once_per_day_across_restart(self):
        state = self.state()
        first = datetime.fromisoformat(self.day + 'T08:15:00')
        self.assertFalse(state.claim_planning_reminder(first))
        state.plan_operation('settings', {'enabled': True, 'start': '08:00', 'end': '09:00', 'version': 1})
        self.assertFalse(state.claim_planning_reminder(first.replace(hour=7)))
        revision = state.record['revision']
        self.assertTrue(state.claim_planning_reminder(first))
        self.assertEqual(state.record['revision'], revision)
        self.assertFalse(self.state().claim_planning_reminder(first))
        self.assertFalse(self.state().claim_planning_reminder(first.replace(hour=9, minute=0)))
        self.assertTrue(self.state().claim_planning_reminder(first + timedelta(days=1)))
