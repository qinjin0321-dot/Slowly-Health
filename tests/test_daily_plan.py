from collections import deque
from copy import deepcopy
from datetime import datetime, timezone
from threading import RLock
import unittest

import daily_plan


class SyntheticState:
    def __init__(self, care):
        self.lock = RLock()
        self.plan_only_revisions = deque()
        self.record = {'revision': 17, 'data': {'days': {}, 'habits': [], 'settings': {}, 'care': deepcopy(care)}}
        self.reject_write = False

    def require_writable(self):
        if self.reject_write:
            raise ValueError('请稍后再修改。')

    def persist_record(self, record):
        daily_plan.validate_plan(record['data'][daily_plan.KEY])
        self.record = deepcopy(record)


class DailyPlanTests(unittest.TestCase):
    DAY = '2026-12-19'
    TOMORROW = '2026-12-20'
    CARE_ID = 'custom:12345678-abcd-4234-9abc-1234567890ab'

    def setUp(self):
        self.care = {'appointment': True, 'internal': False, 'futureField': {'preserved': True}, 'items': {
            'appointment': {'title': '合成眼科复诊', 'archived': True},
            self.CARE_ID: {'title': '合成历史提醒', 'details': '请携带合成材料', 'checked': True, 'archived': True},
            'unrecognized': {'title': '继续保存在旧提醒原始数据'},
        }}
        self.state = SyntheticState(self.care)

    def plan(self, action, **payload):
        return daily_plan.operation(self.state, action, payload)

    def add(self, title='合成计划', **fields):
        payload = {'title': title, 'date': self.DAY, 'quadrant': 'neither', **fields}
        return self.plan('save', **payload)['item']

    def test_crud_is_optimistic_and_updates_completion_timestamp(self):
        item = self.add(time='09:30', notes='合成备注')
        self.assertEqual(item['version'], 1)
        self.assertFalse(item['done'])
        self.assertIsNone(item['completedAt'])
        changed = self.plan('save', id=item['id'], version=1, title='修改过的计划', time='')['item']
        self.assertEqual(changed['id'], item['id'])
        self.assertEqual(changed['createdAt'], item['createdAt'])
        self.assertEqual(changed['notes'], '合成备注')
        self.assertIsNone(changed['time'])
        with self.assertRaisesRegex(ValueError, '计划已修改'):
            self.plan('complete', id=item['id'], version=1, done=True)

        completed = self.plan('complete', id=item['id'], version=2, done=True)
        moment = datetime.fromisoformat(completed['item']['completedAt'])
        self.assertEqual(moment.tzinfo, timezone.utc)
        self.assertEqual(self.plan('complete', id=item['id'], version=3, done=True), completed)
        opened = self.plan('complete', id=item['id'], version=3, done=False)['item']
        self.assertFalse(opened['done'])
        self.assertIsNone(opened['completedAt'])
        self.plan('delete', id=item['id'], version=4)
        self.assertEqual(self.plan('list', date=self.DAY)['items'], [])
        self.assertEqual(list(self.state.plan_only_revisions), [18, 19, 20, 21, 22])

    def test_daily_and_range_counts_keep_identical_titles_distinct(self):
        gray = self.add()
        blue = self.add(quadrant='urgent')
        red = self.add(quadrant='important-urgent')
        green = self.add(quadrant='important')
        later = self.add(date=self.TOMORROW)
        self.plan('complete', id=green['id'], version=1, done=True)
        view = self.plan('list', **{'from': self.DAY, 'to': self.TOMORROW})
        self.assertEqual([item['id'] for item in view['items']], [row['id'] for row in (red, gray, green, blue, later)])
        self.assertEqual(view['stats']['done'], 1)
        self.assertEqual(view['stats']['remaining'], 4)
        self.assertEqual(view['stats']['total'], 5)
        day = daily_plan.day_stats(self.state.record['data'], self.DAY)
        self.assertEqual(day['total'], 4)
        self.assertEqual(day['byQuadrant']['important'], {'total': 1, 'done': 1, 'remaining': 0})
        self.assertEqual(daily_plan.day_stats({}, self.DAY)['total'], 0)

    def test_move_next_is_explicit_and_preserves_identity_order_and_optional_fields(self):
        item = self.add(time='14:30', notes='按原时间处理', quadrant='important')
        self.add('明天原有的一项', date=self.TOMORROW, quadrant='important')
        self.assertEqual(self.plan('list', date=self.DAY)['stats']['remaining'], 1)
        moved = self.plan('move-next', id=item['id'], version=item['version'])['item']
        self.assertEqual((moved['id'], moved['createdAt'], moved['date'], moved['time'], moved['notes'], moved['order']),
                         (item['id'], item['createdAt'], self.TOMORROW, '14:30', '按原时间处理', 2))
        self.assertEqual(self.plan('list', date=self.DAY)['items'], [])
        with self.assertRaisesRegex(ValueError, '计划已修改'):
            self.plan('move-next', id=item['id'], version=item['version'])
        done = self.plan('complete', id=moved['id'], version=moved['version'], done=True)['item']
        with self.assertRaisesRegex(ValueError, '已完成'):
            self.plan('move-next', id=done['id'], version=done['version'])

    def test_reorder_is_scoped_and_optimistic_and_leaves_unselected_positions(self):
        first, second, third = [self.add() for _ in range(3)]
        other = self.add(quadrant='important')
        tomorrow = self.add(date=self.TOMORROW)
        revision = self.plan('list', date=self.DAY)['revision']
        for invalid in ([other['id']], [tomorrow['id']], [first['id']] * 2):
            with self.subTest(ids=invalid), self.assertRaisesRegex(ValueError, '同一天同一分类'):
                self.plan('reorder', date=self.DAY, quadrant='neither', ids=invalid, revision=revision)
        self.plan('reorder', date=self.DAY, quadrant='neither', ids=[third['id'], first['id']], revision=revision)
        items = self.plan('list', date=self.DAY)['items']
        self.assertEqual([item['id'] for item in items], [third['id'], second['id'], first['id'], other['id']])
        self.assertEqual([item['version'] for item in items], [2, 1, 2, 1])
        with self.assertRaisesRegex(ValueError, '顺序已修改'):
            self.plan('reorder', date=self.DAY, quadrant='neither', ids=[first['id']], revision=revision)

    def test_legacy_archive_is_read_only_and_conversion_is_idempotent(self):
        rows = self.plan('archive', date=self.DAY)['items']
        archive = {item['id']: item for item in rows}
        self.assertEqual(set(archive), {'appointment', 'internal', self.CARE_ID})
        preset = archive['appointment']
        self.assertEqual(preset['title'], '合成眼科复诊')
        self.assertEqual(preset['details'], '关注眼表、泪液、睑板腺及眼睑运动')
        self.assertTrue(preset['done'])
        self.assertTrue(preset['hidden'])
        self.assertTrue(preset['preset'])
        old = archive[self.CARE_ID]
        self.assertEqual(old['details'], '请携带合成材料')
        self.assertTrue(old['done'])
        self.assertTrue(old['hidden'])
        self.assertFalse(old['preset'])
        self.assertEqual(self.plan('list', date=self.DAY)['items'], [])
        self.assertEqual(self.state.record['revision'], 17)

        converted = self.plan('import-care', id=self.CARE_ID, date=self.DAY, quadrant='important')
        item = converted['item']
        self.assertTrue(converted['imported'])
        self.assertTrue(item['done'])
        self.assertIsNone(item['completedAt'])
        self.assertEqual(item['notes'], old['details'])
        repeated = self.plan('import-care', id=self.CARE_ID, date=self.DAY)
        self.assertTrue(repeated['alreadyImported'])
        self.assertEqual(repeated['revision'], converted['revision'])
        self.assertEqual(repeated['item'], item)
        archived_item = next(row for row in self.plan('archive', date=self.DAY)['items'] if row['id'] == self.CARE_ID)
        self.assertEqual(archived_item['planItemId'], item['id'])
        self.plan('delete', id=item['id'], version=item['version'])
        self.assertIsNone(self.plan('import-care', id=self.CARE_ID, date=self.DAY)['item'])
        self.assertTrue(self.plan('import-care', id=self.CARE_ID, date=self.TOMORROW)['imported'])
        self.assertEqual(self.state.record['data']['care'], self.care)

    def test_forwarded_care_plan_does_not_duplicate_on_either_date(self):
        original = self.plan('import-care', id='internal', date=self.DAY)['item']
        moved = self.plan('move-next', id=original['id'], version=original['version'])['item']
        for day in (self.DAY, self.TOMORROW):
            with self.subTest(day=day):
                repeated = self.plan('import-care', id='internal', date=day)
                self.assertFalse(repeated['imported'])
                self.assertEqual(repeated['item'], moved)
        self.assertEqual(self.plan('list', date=self.TOMORROW)['stats']['total'], 1)

    def test_local_schedule_settings_and_read_only_queries(self):
        settings = daily_plan.plan_settings(None)
        self.assertEqual(settings, {'enabled': False, 'start': '08:00', 'end': '09:00', 'version': 1})
        settings['enabled'] = True
        self.assertFalse(daily_plan.plan_settings({})['enabled'])
        with self.assertRaisesRegex(ValueError, '结束时间'):
            self.plan('settings', version=1, enabled=True, start='22:00', end='07:00')
        with self.assertRaisesRegex(ValueError, '有效的时间'):
            self.plan('settings', version=1, start='25:00')
        updated = self.plan('settings', version=1, enabled=True, start='08:15', end='09:30')
        self.assertEqual(updated['settings'], daily_plan.plan_settings(self.state.record['data']))
        self.assertEqual(self.plan('settings', version=2, enabled=True), updated)
        with self.assertRaisesRegex(ValueError, '设置已修改'):
            self.plan('settings', version=1, enabled=False)

        self.state.reject_write = True
        self.assertTrue(self.plan('list', date=self.DAY)['settings']['enabled'])
        self.assertEqual(len(self.plan('archive', date=self.DAY)['items']), 3)
        before = self.state.record['revision']
        with self.assertRaisesRegex(ValueError, '稍后'):
            self.add()
        self.assertEqual(self.state.record['revision'], before)

    def test_portable_profile_validation_and_restore_conflict_protection(self):
        item = self.add()
        self.plan('settings', version=1, enabled=True)
        profile = deepcopy(self.state.record['data'])
        current = self.plan('complete', id=item['id'], version=1, done=True)['item']
        self.plan('delete', id=item['id'], version=current['version'])
        restored = daily_plan.refresh_restore_versions(profile, self.state.record['data'])
        archived = restored[daily_plan.KEY]
        self.assertGreater(archived['items'][item['id']]['version'], current['version'])
        self.assertGreater(archived['settings']['version'], 2)
        daily_plan.validate_plan(archived)
        for key, invalid in [('date', '2026-02-31'), ('quadrant', 'other'), ('time', ''), ('done', True)]:
            bad = deepcopy(archived)
            bad['items'][item['id']][key] = invalid
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, '计划档案格式不正确'):
                daily_plan.validate_plan(bad)
        self.assertEqual(daily_plan.preserve_existing(self.care, profile)[daily_plan.KEY], profile[daily_plan.KEY])
        self.assertIs(daily_plan.preserve_existing(profile, None), profile)
        self.assertNotIn(daily_plan.KEY, daily_plan.preserve_existing(profile, None, replace=False))

    def test_invalid_tasks_and_out_of_range_dates_are_rejected(self):
        for fields in ({'title': ' '}, {'date': '2026-02-30'}, {'time': '9:00'}, {'notes': 'x' * 1001}, {'quadrant': 'gray'}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.add(**fields)
        self.assertEqual(self.plan('list', date=self.DAY)['revision'], 0)
        with self.assertRaisesRegex(ValueError, '日期范围'):
            self.plan('list', **{'from': self.TOMORROW, 'to': self.DAY})
        limit = self.add(date='9999-12-31')
        with self.assertRaisesRegex(ValueError, '超出范围'):
            self.plan('move-next', id=limit['id'], version=limit['version'])


if __name__ == '__main__':
    unittest.main()
