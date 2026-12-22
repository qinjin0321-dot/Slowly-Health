from datetime import datetime
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from launcher import Handler, State, ThreadingHTTPServer
from timer_service import TimerService


class SharedTimerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.wall_time = datetime(2026, 12, 15, 12).timestamp()
        self.monotonic_time = 0
        self.day = datetime.fromtimestamp(self.wall_time).date().isoformat()

    def state(self):
        state = State(local_root=self.directory, updates_enabled=False, shared_timer=True)
        state.timer = TimerService(state, wall=lambda: self.wall_time, monotonic=lambda: self.monotonic_time, interval=0.01)
        return state

    def advance(self, seconds):
        self.wall_time += seconds
        self.monotonic_time += seconds

    def start_rest(self, state):
        resting = state.timer_command('switch')
        return state.timer_command('start', resting['seq'])

    def test_shared_state_is_authoritative_and_stale_toggle_is_ignored(self):
        state = self.state()
        initial = state.timer_snapshot()
        first = state.timer_command('toggle', initial['seq'])
        other_client = state.timer_command('toggle', initial['seq'])
        self.assertTrue(first['running'])
        self.assertEqual(first, other_client)
        self.advance(17.25)
        paused = state.timer_command('pause', first['seq'])
        state.save({'revision': 0, 'data': {'days': {}, 'habits': [], 'settings': {}}, 'timer': None})
        self.advance(100)
        reopened = self.state().timer_snapshot()
        self.assertEqual(reopened['remaining'], 1782.75)
        self.assertFalse(reopened['running'])
        self.assertEqual(reopened['seq'], paused['seq'])

    def test_manual_switch_preserves_both_countdowns_after_reopening(self):
        state = self.state()
        work = state.timer_command('start')
        self.advance(17.25)
        rest = state.timer_command('switch', work['seq'])
        self.assertEqual(rest['remaining'], 300)
        self.assertFalse(rest['running'])
        self.assertIn('工作剩余 29:43', rest['status'])
        self.assertEqual(state.timer_command('switch', work['seq']), rest)
        state.timer_command('start', rest['seq'])
        self.advance(24)

        work_again = state.timer_command('switch')
        self.assertEqual(work_again['remaining'], 1782.75)
        self.assertEqual(work_again['button'], '继续')
        self.assertFalse(work_again['running'])
        reopened = self.state()
        self.assertEqual(reopened.timer_snapshot(), work_again)
        rest_again = reopened.timer_command('switch')
        self.assertEqual(rest_again['remaining'], 276)
        self.assertFalse(rest_again['running'])
        self.assertEqual(rest_again['breaks'], 0)

    def test_rest_completion_restores_parked_work_without_starting_it(self):
        state = self.state()
        state.timer_command('start')
        self.advance(90)
        self.start_rest(state)
        self.advance(300)

        completed = state.timer_snapshot()
        self.assertEqual(completed['phase'], 'work')
        self.assertEqual(completed['remaining'], 1710)
        self.assertFalse(completed['running'])
        self.assertEqual(completed['breaks'], 1)
        self.assertEqual(self.state().timer_snapshot(), completed)

    def test_reset_and_skip_leave_the_other_phase_available(self):
        state = self.state()
        state.timer_command('start')
        self.advance(12)
        self.start_rest(state)
        self.advance(15)
        self.assertEqual(state.timer_command('reset')['remaining'], 300)
        state.timer_command('start')
        self.advance(5)

        skipped = state.timer_command('skip')
        self.assertEqual(skipped['remaining'], 1788)
        self.assertEqual(skipped['breaks'], 0)
        self.assertEqual(state.timer_command('switch')['remaining'], 300)

    def test_changing_inactive_phase_duration_replaces_its_parked_countdown(self):
        state = self.state()
        state.timer_command('start')
        self.advance(12)
        self.start_rest(state)
        self.advance(15)
        state.save({'revision': 0, 'data': {'days': {}, 'habits': [], 'settings': {'work': 40}}})

        self.assertEqual(state.timer_snapshot()['remaining'], 285)
        self.assertTrue(state.timer_snapshot()['running'])
        self.assertEqual(state.timer_command('switch')['remaining'], 2400)

    def test_complete_rest_commits_once_even_after_failure_or_reopen(self):
        state = self.state()
        started = self.start_rest(state)
        self.advance(301)
        old_record = state.data.read_bytes()
        with patch('launcher.dump', side_effect=OSError('test write failure')):
            with self.assertRaises(OSError):
                state.timer_snapshot()
        self.assertEqual(state.data.read_bytes(), old_record)

        completion = state.timer_snapshot()
        self.assertEqual(completion['event']['kind'], 'rest_complete')
        self.assertEqual(completion['phase'], 'work')
        self.assertEqual(state.record['data']['days'][self.day]['values']['h1'], 1)
        self.assertEqual(state.record['data']['days'][self.day]['timedRestSeconds'], 300)
        self.assertNotIn('habits', state.record['data'], 'timer replaced default habits on an empty profile')
        self.assertEqual(state.timer_command('skip', started['seq']), completion)
        reopened = self.state()
        self.assertEqual(reopened.timer_snapshot(), completion)
        self.assertEqual(reopened.record['data']['days'][self.day]['timedRestSeconds'], 300)
        self.assertEqual(completion['breaks'], 1)

    def test_graceful_and_abnormal_exit_do_not_count_downtime(self):
        state = self.state()
        self.start_rest(state)
        self.advance(10)
        state.stop_timer()
        self.advance(400)
        reopened = self.state()
        paused = reopened.timer_snapshot()
        self.assertFalse(paused['running'])
        self.assertEqual(paused['remaining'], 290)
        self.assertEqual(paused['breaks'], 0)
        reopened.timer_command('start', paused['seq'])
        self.advance(291)
        abnormal = self.state().timer_snapshot()
        self.assertFalse(abnormal['running'])
        self.assertEqual(abnormal['phase'], 'rest')
        self.assertEqual(abnormal['breaks'], 0)
        self.assertIn('中断', abnormal['status'])

    def test_lock_suspend_pause_and_skip_cannot_credit_an_incomplete_rest(self):
        for reason in ('lock', 'suspend'):
            with self.subTest(reason=reason):
                state = self.state()
                initial = self.start_rest(state)
                self.advance(45)
                paused = state.interrupt_timer(reason)
                self.assertEqual(paused['remaining'], 255)
                self.advance(500)
                self.assertEqual(state.timer_snapshot()['breaks'], 0)
                self.assertEqual(state.timer_command('start', initial['seq']), paused)
                resumed = state.timer_command('start', paused['seq'])
                skipped = state.timer_command('skip', resumed['seq'])
                self.advance(500)
                self.assertEqual(skipped['phase'], 'work')
                self.assertEqual(state.timer_snapshot()['breaks'], 0)

    def test_unobserved_overdue_timer_does_not_infer_rest_credit(self):
        state = self.state()
        self.start_rest(state)
        self.advance(361)
        overdue = state.timer_snapshot()
        self.assertFalse(overdue['running'])
        self.assertEqual(overdue['breaks'], 0)
        self.assertEqual(overdue['phase'], 'rest')

    def test_wall_clock_rollback_does_not_restore_elapsed_time(self):
        state = self.state()
        active = self.start_rest(state)
        self.wall_time -= 3600
        self.monotonic_time += 60
        self.assertEqual(state.timer_snapshot()['remaining'], 240)
        self.assertEqual(state.timer_snapshot()['deadline'], active['deadline'])

    def test_background_worker_completes_rest_without_any_consumer(self):
        state = self.state()
        state.start_timer()
        self.addCleanup(state.stop_timer)
        self.start_rest(state)
        self.advance(300)
        limit = time.monotonic() + 2
        while state.record['revision'] == 0 and time.monotonic() < limit:
            time.sleep(0.01)
        self.assertEqual(state.record['data']['days'][self.day]['breaks'], 1)
        self.assertEqual(state.record['timer']['event']['kind'], 'rest_complete')

    def test_automatic_rest_preserves_an_edit_based_on_previous_revision(self):
        state = self.state()
        original = {'days': {self.day: {'breaks': 2, 'values': {'h1': 2}}}, 'habits': [], 'settings': {}}
        state.save({'revision': 0, 'data': original})
        self.start_rest(state)
        self.advance(300)
        state.timer_snapshot()
        new_data = {**original, 'days': {self.day: {**original['days'][self.day], 'note': 'demo'}}}
        result = state.save({'revision': 1, 'data': new_data})
        self.assertEqual(result['restCredits'], [self.day])
        self.assertEqual(state.record['data']['days'][self.day], {
            'breaks': 3, 'values': {'h1': 3}, 'note': 'demo', 'timedRestSeconds': 300,
        })
        with self.assertRaises(ValueError):
            state.save({'revision': 1, 'data': original})

    def test_only_completed_rest_contributes_measured_duration(self):
        state = self.state()
        data = {'days': {self.day: {'breaks': 1}}, 'habits': [], 'settings': {'rest': 1}}
        state.save({'revision': 0, 'data': data})
        self.assertNotIn('timedRestSeconds', state.record['data']['days'][self.day])

        first = self.start_rest(state)
        self.advance(25)
        state.timer_command('pause', first['seq'])
        self.assertNotIn('timedRestSeconds', state.record['data']['days'][self.day])
        state.timer_command('start')
        self.advance(35)
        state.timer_snapshot()

        data['days'][self.day].update(breaks=3, timedRestSeconds=999)
        state.save({'revision': state.record['revision'], 'data': data})
        self.assertEqual(state.record['data']['days'][self.day]['timedRestSeconds'], 60)
        self.start_rest(state)
        self.advance(60)
        state.timer_snapshot()
        self.assertEqual(state.record['data']['days'][self.day]['timedRestSeconds'], 120)

    def test_active_duration_change_resets_timer_without_a_checkin(self):
        state = self.state()
        active = self.start_rest(state)
        state.save({'revision': 0, 'data': {'days': {}, 'habits': [], 'settings': {'rest': 3}}})
        self.advance(500)
        updated = state.timer_snapshot()
        self.assertFalse(updated['running'])
        self.assertEqual(updated['remaining'], 180)
        self.assertEqual(updated['breaks'], 0)
        self.assertGreater(updated['seq'], active['seq'])

    def test_json_charset_and_same_profile_session_recovery_contract(self):
        state = self.state()
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        server.state = state
        server.host = f'127.0.0.1:{server.server_port}'
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        opener = build_opener(ProxyHandler({}))
        url = 'http://' + server.host

        def get(path):
            with opener.open(url + path, timeout=5) as response:
                return json.load(response)

        def post(token, origin=url):
            return opener.open(Request(
                url + '/api/timer', data=b'{"action":"start","seq":0}',
                headers={'Content-Type': 'application/json; charset=utf-8', 'X-Slowly-Token': token, 'Origin': origin},
            ), timeout=5)

        try:
            identity = get('/api/ping')
            first = get('/api/state')
            self.assertTrue(first['sharedTimer'])
            self.assertEqual(identity, {key: first[key] for key in ('service', 'root_id')})
            server.state = self.state()
            with self.assertRaises(HTTPError) as expired:
                post(first['token'])
            with expired.exception as error:
                self.assertEqual(json.load(error)['code'], 'session_expired')
            fresh = get('/api/state')
            self.assertEqual(identity, {key: fresh[key] for key in identity})
            with post(fresh['token']) as response:
                self.assertTrue(json.load(response)['running'])
            with self.assertRaises(HTTPError) as denied:
                post(fresh['token'], 'http://example.invalid')
            with denied.exception as error:
                self.assertEqual(json.load(error)['code'], 'origin_denied')
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
