from datetime import date, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4

from data_store import DatabaseStore, StorageError
from desktop import desktop_runtime
from launcher import State
from mood_journal import KEY


class MoodJournalTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.profile = Path(temporary.name) / 'profile'
        self.day = date.today().isoformat()
        self.yesterday = (date.today() - timedelta(days=1)).isoformat()
        self.profile.joinpath('data').mkdir(parents=True)
        self.legacy = self.profile / 'data' / 'health.json'
        self.fixture = {'revision': 3, 'data': {
            'days': {self.yesterday: {'breaks': 2, 'lids': [], 'values': {'h1': 2}, 'dry': '2'}},
            'habits': [{'id': 'h1', 'type': 'count', 'freq': 'daily'},
                       {'id': 'writing', 'type': 'check', 'freq': 'daily', 'goal': 1},
                       {'id': 'archived', 'type': 'check', 'freq': 'daily', 'archived': True}],
            'settings': {'work': 35, 'rest': 8, 'sound': False},
        }, 'timer': {'phase': 'work', 'remaining': 490, 'deadline': None, 'seq': 5}}
        self.legacy.write_text(json.dumps(self.fixture), encoding='utf-8')
        self.opener = build_opener(ProxyHandler({}))

    def state(self):
        return State(local_root=self.profile, updates_enabled=False, shared_timer=True, sqlite_enabled=True)

    def operation(self, state, action, **payload):
        return state.mood_operation(action, payload)

    def post(self, url, endpoint, session_token=None, **payload):
        headers = {'Content-Type': 'application/json', 'Origin': url.rstrip('/')}
        if session_token is not None:
            headers['X-Slowly-Token'] = session_token
        request = Request(url + 'api/' + endpoint, data=json.dumps(payload).encode('utf-8'), headers=headers)
        with self.opener.open(request, timeout=5) as response:
            return json.load(response)

    def get(self, url, endpoint):
        with self.opener.open(url + 'api/' + endpoint, timeout=5) as response:
            return json.load(response)

    def test_daily_entries_with_optional_fields_and_valid_calendar_dates(self):
        state = self.state()
        first = self.operation(state, 'save', recordedAt=self.yesterday + 'T23:59', energy=0)['entry']
        second = self.operation(state, 'save', recordedAt=self.day + 'T00:00', mood=2)['entry']
        third = self.operation(state, 'save', recordedAt=self.day + 'T00:00', title='合成标题')['entry']
        entries = self.operation(state, 'list')['entries']
        self.assertEqual(len({row['id'] for row in entries}), 3)
        self.assertEqual(first['energy'], 0)
        self.assertIsNone(first['mood'])
        self.assertEqual(third['recordedAt'], second['recordedAt'])
        for invalid in ('2025-02-29T12:00', '2025-05-01T24:00', '2025-05-01T12:31:00',
                        (date.today() + timedelta(days=1)).isoformat() + 'T10:00'):
            with self.subTest(recorded_at=invalid), self.assertRaises(ValueError):
                self.operation(state, 'save', recordedAt=invalid, mood=4)
        for fields in ({}, {'mood': True}, {'mood': 0}, {'energy': 11}, {'tagIds': ['missing']}, {'body': '   '}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.operation(state, 'save', recordedAt=self.day + 'T10:00', **fields)
        self.assertEqual(self.operation(state, 'list')['revision'], 6)

    def test_draft_restarts_losslessly_and_stale_profile_save_does_not_drop_it(self):
        state = self.state()
        draft = {'title': '  合成草稿  ', 'body': '第一行\n第二行  ', 'recordedAt': '', 'energy': 0}
        written = self.operation(state, 'draft', id='new', draft=draft)
        self.assertEqual(self.operation(state, 'draft', id='new', draft=draft), written)
        state.save({'data': {**self.fixture['data'], 'care': {'internal': True}}, 'revision': 3})
        state = self.state()
        saved = self.operation(state, 'list')['drafts']['new']
        self.assertEqual({key: saved[key] for key in draft}, draft)
        self.assertTrue(state.record['data']['care']['internal'])
        self.assertEqual(state.timer_snapshot()['remaining'], 490)
        entry = self.operation(state, 'save', **{**saved, 'recordedAt': self.day + 'T10:00'})['entry']
        self.assertEqual(entry['title'], '合成草稿')
        self.assertEqual(entry['body'], draft['body'])
        self.assertNotIn('new', self.operation(state, 'list')['drafts'])

    def test_edit_conflicts_tags_and_delete_only_the_selected_record(self):
        state = self.state()
        tag = self.operation(state, 'tag', name=' 合成标签 ')['tag']
        with self.assertRaises(ValueError):
            self.operation(state, 'tag', name='合成标签')
        first = self.operation(state, 'save', recordedAt=self.day + 'T11:30', tagIds=[tag['id']])['entry']
        second = self.operation(state, 'save', recordedAt=self.day + 'T11:30', mood=3)['entry']
        changed = self.operation(state, 'tag', id=tag['id'], name='已更名标签')['tag']
        self.assertEqual(changed['id'], tag['id'])
        self.assertEqual(changed['version'], tag['version'] + 1)
        edited = self.operation(state, 'save', id=first['id'], version=first['version'],
                                recordedAt=self.yesterday + 'T21:00', body='合成补记', tagIds=[tag['id']])['entry']
        self.assertEqual(edited['createdAt'], first['createdAt'])
        self.assertNotEqual(edited['updatedAt'], first['updatedAt'])
        with self.assertRaisesRegex(ValueError, '已被修改'):
            self.operation(state, 'delete', id=first['id'], version=first['version'])
        self.operation(state, 'draft', id=edited['id'], draft={'body': '临时合成草稿'})
        self.operation(state, 'delete', id=edited['id'], version=edited['version'])
        latest = self.operation(state, 'list')
        self.assertEqual(latest['entries'], [second])
        self.assertEqual(latest['drafts'], {})

    def test_today_count_uses_recorded_date_and_only_saved_entries(self):
        state = self.state()
        self.assertEqual(state.mood_count_today(), 0)
        self.operation(state, 'draft', id='new', draft={'recordedAt': self.day + 'T09:00', 'body': '合成草稿'})
        self.operation(state, 'save', recordedAt=self.yesterday + 'T23:59', energy=0)
        self.assertEqual(state.mood_count_today(), 0)

        quick = self.operation(state, 'quick', recordedAt=self.day + 'T00:00', mood=3)['entry']
        written = self.operation(state, 'save', recordedAt=self.day + 'T11:00', title='合成日记')['entry']
        self.assertEqual(state.mood_count_today(), 2)
        moved = self.operation(state, 'save', id=written['id'], version=written['version'],
                               recordedAt=self.yesterday + 'T10:00', title='合成补记')['entry']
        self.assertEqual(state.mood_count_today(), 1)
        self.assertEqual(self.state().mood_count_today(), 1)

        with patch('launcher.dt') as clock:
            clock.date.today.return_value = date.fromisoformat(self.day) + timedelta(days=1)
            self.assertEqual(state.mood_count_today(), 0)

        self.operation(state, 'delete', id=quick['id'], version=quick['version'])
        self.assertEqual(state.mood_count_today(), 0)
        self.assertIn(moved, self.operation(state, 'list')['entries'])

    def test_float_retry_and_diary_habit_credit_are_idempotent_and_independent_of_timer(self):
        state = self.state()
        old_timer = state.timer_snapshot()
        for invalid in ('h1', 'archived'):
            with self.assertRaises(ValueError):
                self.operation(state, 'config', habitId=invalid)
        self.operation(state, 'config', habitId='writing')
        request = uuid4().hex
        first = self.operation(state, 'quick', mood=5, requestId=request)
        retried = self.operation(state, 'quick', mood=5, requestId=request)
        self.assertTrue(first['habitCredited'])
        self.assertEqual(retried['entry'], first['entry'])
        self.assertEqual(retried['revision'], first['revision'])
        self.assertEqual(first['entry']['source'], 'float')
        self.assertEqual(state.record['data']['days'][self.day]['values']['writing'], 1)
        current = state.record['data']
        state.save({'revision': first['revision'], 'data': {**current, 'days': {
            **current['days'], self.day: {**current['days'][self.day], 'values': {'writing': 0}},
        }}})
        self.operation(state, 'delete', id=first['entry']['id'], version=1)
        with self.assertRaisesRegex(ValueError, '已移除'):
            self.operation(state, 'quick', mood=5, requestId=request)
        next_record = self.operation(state, 'quick', mood=2, requestId=uuid4().hex)
        self.assertFalse(next_record['habitCredited'])
        self.assertEqual(state.record['data']['days'][self.day]['values']['writing'], 0)
        self.assertEqual(state.timer_snapshot()['remaining'], old_timer['remaining'])
        self.assertEqual(state.timer_snapshot()['seq'], old_timer['seq'])

    def test_link_choices_include_new_habits_with_backend_capabilities(self):
        state = self.state()
        new_habits = [
            {'id': 'new-check', 'n': '新建完成型', 'type': 'check', 'goal': 1},
            {'id': 'new-count', 'n': '新建次数型', 'type': 'count', 'goal': 4},
            {'id': 'new-time', 'n': '新建时长型', 'type': 'time', 'goal': 20},
            {'id': 'new-value', 'n': '新建数值型', 'type': 'number', 'goal': 50},
            {'id': 'invalid-count', 'n': '无效次数目标', 'type': 'count', 'goal': 'invalid'},
        ]
        self.assertNotIn('new-check', {row['id'] for row in self.operation(state, 'list')['habitOptions']})
        data = state.record['data']
        state.save({'revision': state.record['revision'], 'data': {**data, 'habits': [*data['habits'], *new_habits]}})
        choices = {row['id']: row for row in self.operation(state, 'list')['habitOptions']}
        self.assertEqual(choices['new-check'], {'id': 'new-check', 'name': '新建完成型', 'type': 'check', 'mode': 'check'})
        self.assertEqual(choices['new-count']['mode'], 'count')
        self.assertNotIn('archived', choices)
        for identifier in ('h1', 'new-time', 'new-value', 'invalid-count'):
            with self.subTest(identifier=identifier):
                self.assertIsNone(choices[identifier]['mode'])
                with self.assertRaises(ValueError):
                    self.operation(state, 'config', habitId=identifier)
        self.assertEqual(self.operation(state, 'config', habitId='new-count')['settings']['habitId'], 'new-count')
        self.assertEqual(self.operation(state, 'config', habitId='new-check')['settings']['habitId'], 'new-check')

    def test_count_link_adds_once_per_planned_day_and_preserves_manual_values(self):
        older = (date.fromisoformat(self.yesterday) - timedelta(days=1)).isoformat()
        target = {'id': 'counting', 'n': '合成次数型', 'type': 'count', 'goal': 4, 'freq': 'daily', 'since': self.yesterday}
        data = self.fixture['data']
        data['habits'].extend([target, {**target, 'id': 'already-over-goal'}])
        data['days'][self.yesterday]['values']['counting'] = 3.5
        data['days'][self.day] = {'breaks': 0, 'lids': [], 'values': {'counting': 2, 'writing': 1, 'already-over-goal': 7}}
        self.legacy.write_text(json.dumps(self.fixture), encoding='utf-8')

        state = self.state()
        self.operation(state, 'config', habitId=target['id'])
        self.assertTrue(self.operation(state, 'save', recordedAt=self.day + 'T13:00', mood=4)['habitCredited'])
        self.assertFalse(self.operation(state, 'quick', recordedAt=self.day + 'T14:00', mood=3)['habitCredited'])
        self.assertTrue(self.operation(state, 'save', recordedAt=self.yesterday + 'T13:00', mood=4)['habitCredited'])
        self.assertFalse(self.operation(state, 'save', recordedAt=older + 'T13:00', mood=4)['habitCredited'])
        self.operation(state, 'config', habitId='already-over-goal')
        self.assertFalse(self.operation(state, 'save', recordedAt=self.day + 'T18:00', mood=3)['habitCredited'])
        state = self.state()
        days = state.record['data']['days']
        self.assertEqual(days[self.day]['values'], {'counting': 3, 'writing': 1, 'already-over-goal': 7})
        self.assertEqual(days[self.yesterday]['values']['counting'], 4)
        self.assertEqual(days[self.yesterday]['breaks'], 2)
        self.assertNotIn(older, days)

    def test_authorized_api_backup_export_restore_and_private_state_boundary(self):
        with desktop_runtime(self.profile) as (url, _):
            state = self.get(url, 'state')
            self.assertTrue(state['moodJournal'])
            token = state['token']
            for endpoint in ('mood/list', 'mood/quick', 'data/export'):
                with self.subTest(endpoint=endpoint), self.assertRaises(HTTPError) as raised:
                    self.post(url, endpoint)
                with raised.exception as response:
                    self.assertEqual(response.code, 403)
            secret = '仅限本机的合成日记正文'
            saved = self.post(url, 'mood/save', token, recordedAt=self.day + 'T09:00', body=secret)['entry']
            self.assertNotIn(secret, json.dumps(self.get(url, 'state'), ensure_ascii=False))
            self.assertNotIn(secret, json.dumps(self.get(url, 'timer'), ensure_ascii=False))
            self.assertEqual(self.post(url, 'mood/list', token)['entries'], [saved])
            exported = self.post(url, 'data/export', token)['record']
            self.assertEqual(exported['data'][KEY]['entries'][saved['id']]['body'], secret)
            backup = self.post(url, 'data/backup', token)['latestBackup']['id']
            older = self.post(url, 'data/import-preview', token, json=json.dumps(self.fixture))
            self.assertIn('现有日记会保留', older['message'])
            self.post(url, 'data/restore', token, id=older['id'], token=older['token'])
            self.assertEqual(self.post(url, 'mood/list', token)['entries'], [saved])
            self.post(url, 'mood/delete', token, id=saved['id'], version=saved['version'])
            self.assertEqual(self.post(url, 'mood/list', token)['entries'], [])
            preview = self.post(url, 'data/restore-preview', token, id=backup)
            self.post(url, 'data/restore', token, id=preview['id'], token=preview['token'])
            self.assertEqual(self.post(url, 'mood/list', token)['entries'], [saved])
            self.assertTrue(self.post(url, 'data/check', token)['ok'])

    def test_legacy_rollback_write_without_diary_merges_from_authoritative_database(self):
        state = self.state()
        saved = self.operation(state, 'save', recordedAt=self.day + 'T12:30', body='合成回退日记')['entry']
        old = json.loads(self.legacy.read_text(encoding='utf-8'))
        del old['data'][KEY]
        old['data']['days'][self.yesterday]['dry'] = '4'
        old['revision'] += 1
        self.legacy.write_text(json.dumps(old), encoding='utf-8')
        state = self.state()
        self.assertEqual(self.operation(state, 'list')['entries'], [saved])
        self.assertEqual(state.record['data']['days'][self.yesterday]['dry'], '4')
        self.assertEqual(json.loads(self.legacy.read_text(encoding='utf-8')), state.record)
        malformed = json.loads(self.legacy.read_text(encoding='utf-8'))
        malformed['data'][KEY]['entries'][saved['id']]['mood'] = 100
        with self.assertRaisesRegex(StorageError, '心情日记数据格式'):
            DatabaseStore(self.profile).save(malformed)

    def test_float_and_workbench_share_draft_and_revision_tokens(self):
        app = self.state()
        empty = self.operation(app, 'float-open')
        self.assertEqual(empty, {'id': 'new', 'version': None, 'draftToken': None, 'mood': None,
                                 'body': '', 'hasDraft': False})
        fields = {'id': 'new', 'version': None, 'expectedDraftToken': None, 'mood': 3, 'body': '合成便签'}
        floating = self.operation(app, 'float-draft', **fields)
        self.assertTrue(floating['hasDraft'])
        self.assertEqual(app.mood_count_today(), 0)
        with self.assertRaisesRegex(ValueError, '另一个窗口'):
            self.operation(app, 'float-draft', **{**fields, 'body': '旧窗口的正文'})

        app = self.state()
        journal = self.operation(app, 'list')
        draft = journal['drafts']['new']
        self.assertEqual(draft['body'], '合成便签')
        self.assertEqual(floating['draftToken'], journal['draftTokens']['new'])
        delta = {'ops': [{'insert': '合成便签', 'attributes': {'bold': True}}, {'insert': '\n', 'attributes': {'header': 2}}]}
        rich = self.operation(app, 'draft', id='new', version=None, expectedDraftToken=floating['draftToken'],
                              draft={**draft, 'bodyDelta': delta})
        self.assertEqual(rich['draft']['bodyDelta'], delta)
        opened = self.operation(app, 'float-open')
        self.assertEqual(opened['draftToken'], rich['draftToken'])
        self.assertNotIn('bodyDelta', opened)
        payload = {**fields, 'expectedDraftToken': opened['draftToken'], 'requestId': uuid4().hex,
                   'body': '合成便签\n浮窗补一句'}
        saved = self.operation(app, 'float-save', **payload)['entry']
        self.assertEqual(saved['bodyDelta']['ops'][0], delta['ops'][0])
        self.assertEqual(saved['bodyDelta']['ops'][1], delta['ops'][1])
        self.assertEqual(saved['source'], 'float')
        self.assertEqual(app.mood_count_today(), 1)
        self.assertEqual(self.operation(app, 'float-save', **payload)['entry']['id'], saved['id'])
        with self.assertRaisesRegex(ValueError, '另一个窗口'):
            self.operation(app, 'draft', id='new', version=None, expectedDraftToken=rich['draftToken'], draft=draft)

    def test_float_supplements_the_quick_entry_without_counting_again(self):
        app = self.state()
        self.operation(app, 'config', habitId='writing')
        quick = self.operation(app, 'quick', mood=4)['entry']
        new_draft = self.operation(app, 'float-draft', id='new', version=None, expectedDraftToken=None,
                                   mood=None, body='单独的合成草稿')
        extra_quick = self.operation(app, 'quick', mood=1)['entry']
        self.assertEqual(extra_quick['body'], '')
        floating = self.operation(app, 'float-open', id=quick['id'])
        self.assertEqual(floating['mood'], 4)
        result = self.operation(app, 'float-save', id=quick['id'], version=quick['version'],
                                expectedDraftToken=floating['draftToken'], mood=4, body='合成补写')
        self.assertFalse(result['habitCredited'])
        self.assertEqual(result['entry']['id'], quick['id'])
        self.assertEqual(app.mood_count_today(), 2)
        self.assertEqual(app.record['data']['days'][self.day]['values']['writing'], 1)
        self.assertEqual(self.operation(app, 'float-open')['draftToken'], new_draft['draftToken'])

    def test_rich_text_formats_validate_and_preserve_legacy_append(self):
        app = self.state()
        delta = {'ops': [{'insert': '重点', 'attributes': {'bold': True, 'color': '#316d53'}},
                         {'insert': '普通\n'}]}
        timestamp = self.day + 'T10:00'
        saved = self.operation(app, 'save', recordedAt=timestamp, body='重点普通', bodyDelta=delta)['entry']
        opened = self.operation(app, 'float-open', id=saved['id'])
        with self.assertRaisesRegex(ValueError, '不同的排版'):
            self.operation(app, 'float-save', id=saved['id'], version=saved['version'],
                           expectedDraftToken=opened['draftToken'], mood=None, body='替换整段')
        self.assertEqual(self.operation(app, 'list')['entries'], [saved])
        for unsupported in ({'ops': [{'insert': {'image': 'unsupported'}}, {'insert': '\n'}]},
                            {'ops': [{'insert': '重点普通', 'attributes': {'size': 'unsupported'}}, {'insert': '\n'}]},
                            {'ops': [{'insert': '重点普通'}]},
                            {'ops': [{'insert': '不一致\n'}]}):
            with self.subTest(delta=unsupported), self.assertRaisesRegex(ValueError, '排版格式'):
                self.operation(app, 'save', body='重点普通', recordedAt=timestamp, bodyDelta=unsupported)

        # The earlier reader updates the plain entry and keeps unknown journal fields.
        source = json.loads(self.legacy.read_text(encoding='utf-8'))
        older_entry = source['data'][KEY]['entries'][saved['id']]
        older_entry['body'] += '\n合成旧版追加'
        older_entry['version'] += 1
        source['revision'] += 1
        self.legacy.write_text(json.dumps(source), encoding='utf-8')
        reopened = self.operation(self.state(), 'list')['entries'][0]
        self.assertEqual(reopened['body'], '重点普通\n合成旧版追加')
        self.assertEqual(reopened['bodyDelta']['ops'][0], delta['ops'][0])

    def test_backup_restores_formats_and_invalidates_open_editor_tokens(self):
        app = self.state()
        body_delta = {'ops': [{'insert': '合成备份', 'attributes': {'strike': True}}, {'insert': '\n'}]}
        saved = self.operation(app, 'save', recordedAt=self.day + 'T10:00', body='合成备份', bodyDelta=body_delta)['entry']
        open_note = self.operation(app, 'float-open', id=saved['id'])
        backup = app.data_management.operation('backup', {})['latestBackup']['id']
        self.operation(app, 'delete', id=saved['id'], version=saved['version'])
        preview = app.data_management.operation('restore-preview', {'id': backup})
        app.data_management.operation('restore', {'id': preview['id'], 'token': preview['token']})
        self.assertEqual(self.operation(app, 'list')['entries'], [saved])
        self.assertEqual(app.data_management.operation('export', {})['record']['data'][KEY]['entryFormats'][saved['id']],
                         body_delta)
        with self.assertRaisesRegex(ValueError, '另一个窗口'):
            self.operation(app, 'float-save', id=saved['id'], version=saved['version'],
                           expectedDraftToken=open_note['draftToken'], mood=None, body='合成旧窗口')


if __name__ == '__main__':
    unittest.main()
