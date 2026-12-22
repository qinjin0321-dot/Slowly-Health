from datetime import date, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from data_store import DatabaseStore, StorageError
from desktop import desktop_runtime
from health_profile import KEY
from launcher import State


class HealthProfileTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix='slowly-p05-health-test-')
        self.addCleanup(temporary.cleanup)
        self.profile = Path(temporary.name)
        self.legacy = self.profile / 'data' / 'health.json'
        self.legacy.parent.mkdir()
        self.today = date.today().isoformat()
        self.yesterday = (date.today() - timedelta(days=1)).isoformat()
        self.before = (date.today() - timedelta(days=2)).isoformat()
        self.initial = {'revision': 3, 'data': {
            'days': {self.yesterday: {'breaks': 2, 'values': {'h1': 2, 'drink': 24}, 'lids': [1],
                                      'dry': '0', 'sleep': '7.5', 'note': '合成原始备注'},
                     self.today: {'breaks': 3, 'timedRestSeconds': 540, 'values': {'h1': 3, 'drink': 30}}},
            'habits': [{'id': 'h1', 'n': '计时休息', 'type': 'count', 'goal': 3, 'freq': 'daily'},
                       {'id': 'drink', 'n': '饮水习惯', 'type': 'number', 'goal': 30, 'freq': 'daily', 'u': 'ml'}],
            'settings': {'work': 30, 'rest': 5, 'sound': False},
        }, 'timer': {'phase': 'work', 'remaining': 600, 'deadline': None, 'seq': 2}}
        self.legacy.write_text(json.dumps(self.initial), encoding='utf-8')

    def app(self):
        return State(local_root=self.profile, updates_enabled=False, shared_timer=True, sqlite_enabled=True)

    def health(self, app, action, **payload):
        return app.health_operation(action, payload)

    def metric(self, app, name='合成指标', type='number', **details):
        return self.health(app, 'indicator-save', name=name, type=type, **details)['indicator']

    def measurement(self, app, **payload):
        return self.health(app, 'record-save', **{'recordedAt': self.today + 'T11:30', **payload})['record']

    def test_each_type_sparse_fields_and_all_valid_zeroes(self):
        app = self.app()
        specs = [
            ('score', {'min': 0}, 0), ('number', {'precision': 2}, 1.35), ('duration', {'precision': 1}, 0),
            ('time', {}, '23:05'), ('count', {}, 0), ('option', {'options': ['一般']}, None),
            ('check', {}, False), ('text', {}, '合成备注'),
        ]
        values = {}
        for kind, details, value in specs:
            indicator = self.metric(app, name='合成' + kind, type=kind, **details)
            values[indicator['id']] = indicator['options'][0]['id'] if kind == 'option' else value
        unused = self.metric(app, name='空白数值')
        row = self.measurement(app, values={**values, unused['id']: None})
        self.assertEqual({key: value['value'] for key, value in row['values'].items()}, values)
        view = self.health(self.app(), 'day', date=self.today)
        self.assertEqual(view['records'][0], row)
        self.assertNotIn(unused['id'], row['values'])
        for item in self.health(app, 'list')['indicators']:
            if not item['legacy'] and item['type'] in ('score', 'count', 'time', 'check'):
                invalid = {'score': 11, 'count': 1.5, 'time': '25:00', 'check': 1}[item['type']]
                with self.subTest(kind=item['type']), self.assertRaises(ValueError):
                    self.measurement(app, values={item['id']: invalid})

    def test_legacy_preserves_zero_and_supports_more_observations_without_duplicates(self):
        app = self.app()
        visible = {item['id']: item for item in self.health(app, 'list', **{'from': self.yesterday, 'to': self.today})['indicators']}
        dry = visible['legacy:dry']
        self.assertFalse(dry['enabled'])
        old = self.health(app, 'day', date=self.yesterday)['records'][0]
        self.assertIsNone(old['recordedAt'])
        self.assertEqual(old['values']['legacy:dry'], {'value': 0, 'formatVersion': 1})
        self.assertEqual(old['values']['legacy:lids']['value'], '局部眼皮跳动')
        with self.assertRaises(ValueError):
            self.health(app, 'record-delete', id=old['id'], version=0)
        self.health(app, 'indicator-save', id=dry['id'], version=dry['version'], enabled=True)
        second = self.measurement(app, recordedAt=self.yesterday + 'T16:00', values={dry['id']: 6})
        series = self.health(app, 'trend', **{'from': self.before, 'to': self.today}, ids=[dry['id']])['series']
        self.assertEqual([(item['source'], item['points']) for item in series], [
            ('legacy', [{'date': self.yesterday, 'value': 0.0, 'count': 1, 'readings': [0]}]),
            ('manual', [{'date': self.yesterday, 'value': 6.0, 'count': 1, 'readings': [6]}]),
        ])
        self.assertEqual(self.health(app, 'day', date=self.yesterday)['records'], [second, old])
        self.assertEqual(app.record['data']['days'][self.yesterday]['dry'], '0')

    def test_delete_original_body_row_preserves_rest_habits_and_new_observations(self):
        app = self.app()
        old = self.health(app, 'day', date=self.yesterday)['records'][0]
        dry = self.health(app, 'indicator-save', id='legacy:dry', version=1, enabled=True)['indicator']
        extra = self.measurement(app, recordedAt=self.yesterday + 'T15:30', values={dry['id']: 4})
        with self.assertRaisesRegex(ValueError, '刷新'):
            self.health(app, 'legacy-delete', date=self.yesterday, expected={**old, 'note': '旧画面'})
        self.health(app, 'legacy-delete', date=self.yesterday, expected=old)
        self.assertEqual(app.record['data']['days'][self.yesterday],
                         {'breaks': 2, 'values': {'h1': 2, 'drink': 24}, 'lids': []})
        self.assertEqual(self.health(self.app(), 'day', date=self.yesterday)['records'], [extra])

    def test_daily_visibility_is_separate_from_extra_records_and_keeps_history(self):
        app = self.app()
        metric_id = 'legacy:dry'
        daily_metric = next(item for item in self.health(app, 'list')['indicators'] if item['id'] == metric_id)
        self.assertTrue(daily_metric['showInDaily'])
        self.assertFalse(daily_metric['enabled'])
        hidden = self.health(app, 'indicator-save', id=metric_id, version=daily_metric['version'], showInDaily=False)
        self.assertFalse(hidden['indicator']['showInDaily'])
        self.assertFalse(hidden['indicator']['enabled'])
        self.assertEqual(hidden['indicator']['formatVersion'], daily_metric['formatVersion'])
        with self.assertRaisesRegex(ValueError, '已经修改'):
            self.health(app, 'indicator-save', id=metric_id, version=daily_metric['version'], showInDaily=True)
        with self.assertRaisesRegex(ValueError, '开关格式不正确'):
            self.health(app, 'indicator-save', id=metric_id, version=hidden['indicator']['version'], showInDaily='false')

        app = self.app()
        indicators = {item['id']: item for item in self.health(app, 'list')['indicators']}
        self.assertFalse(indicators[metric_id]['showInDaily'])
        self.assertTrue(indicators['legacy:lids']['showInDaily'])
        legacy = self.health(app, 'day', date=self.yesterday)['records'][0]
        self.assertEqual(legacy['values'][metric_id]['value'], 0)
        self.assertEqual(app.record['data']['days'][self.yesterday]['note'], '合成原始备注')

        enabled = self.health(app, 'indicator-save', id=metric_id, version=indicators[metric_id]['version'], enabled=True)
        self.assertFalse(enabled['indicator']['showInDaily'])
        self.assertEqual(self.measurement(app, values={metric_id: 5})['values'][metric_id]['value'], 5)
        shown = self.health(app, 'indicator-save', id=metric_id, version=enabled['indicator']['version'], showInDaily=True)
        self.assertTrue(shown['indicator']['showInDaily'])
        self.assertTrue(shown['indicator']['enabled'])
        self.assertNotIn('showInDaily', self.metric(app))

    def test_daily_visibility_accepts_older_health_archives_and_validates_new_flags(self):
        app = self.app()
        metric_id = 'legacy:lids'
        self.health(app, 'indicator-save', id=metric_id, version=1, showInDaily=False)
        manager = app.data_management
        exported = json.loads(json.dumps(manager.export()['record']))
        self.assertIs(exported['data'][KEY]['indicators'][metric_id]['showInDaily'], False)
        exported['data'][KEY]['indicators'][metric_id]['showInDaily'] = 0
        with self.assertRaisesRegex(StorageError, '健康指标档案'):
            DatabaseStore(self.profile).save(exported)
        del exported['data'][KEY]['indicators'][metric_id]['showInDaily']
        preview = manager.preview_import(json.dumps(exported))
        manager.restore(preview['id'], preview['token'])
        old = next(item for item in self.health(self.app(), 'list')['indicators'] if item['id'] == metric_id)
        self.assertTrue(old['showInDaily'])

    def test_indicator_versions_isolate_units_and_protect_stale_writes(self):
        app = self.app()
        indicator = self.metric(app, name='合成体重', unit='kg', precision=1)
        row = self.measurement(app, recordedAt=self.yesterday + 'T09:00', values={indicator['id']: 70.2})
        renamed = self.health(app, 'indicator-save', id=indicator['id'], version=indicator['version'],
                              name='已改名合成指标', unit='g', precision=0)['indicator']
        self.assertEqual(renamed['id'], indicator['id'])
        self.assertEqual(renamed['formatVersion'], 2)
        with self.assertRaisesRegex(ValueError, '已经修改'):
            self.health(app, 'indicator-save', id=indicator['id'], version=indicator['version'], enabled=False)
        new = self.measurement(app, values={indicator['id']: 70300})
        unchanged = self.measurement(app, id=row['id'], version=row['version'], recordedAt=row['recordedAt'],
                                     values={indicator['id']: {'value': 70, 'formatVersion': 1}})
        self.assertEqual(unchanged['createdAt'], row['createdAt'])
        with self.assertRaisesRegex(ValueError, '已经修改'):
            self.health(app, 'record-delete', id=row['id'], version=row['version'])
        self.health(app, 'indicator-save', id=renamed['id'], version=renamed['version'], enabled=False)
        with self.assertRaisesRegex(ValueError, '未启用'):
            self.measurement(app, values={indicator['id']: 30})
        series = self.health(app, 'trend', **{'from': self.before, 'to': self.today}, ids=[indicator['id']])['series']
        self.assertEqual([(row['unit'], row['points'][0]['value']) for row in series], [('kg', 70), ('g', 70300)])
        self.assertEqual(self.health(self.app(), 'day', date=self.today)['records'][0], new)

    def test_templates_and_order_use_the_health_revision(self):
        app = self.app()
        first = self.health(app, 'template-enable', id='sleep-quality')
        self.assertEqual(self.health(app, 'template-enable', id='sleep-quality'), first)
        second = self.metric(app, name='另一个合成指标', frequency={'mode': 'custom', 'days': [4, 2]})
        self.assertEqual(second['frequency'], {'mode': 'custom', 'days': [2, 4]})
        current = self.health(app, 'list')['revision']
        app.mood_operation('quick', {'mood': 3})
        ids = [second['id'], first['indicator']['id']]
        self.health(app, 'indicator-order', revision=current, ids=ids)
        updated = self.health(app, 'list')
        self.assertEqual([row['id'] for row in updated['indicators'] if not row['legacy']], ids)
        with self.assertRaisesRegex(ValueError, '顺序已变化'):
            self.health(app, 'indicator-order', revision=current, ids=ids[::-1])

    def test_cross_sources_read_once_and_protect_private_diary(self):
        app = self.app()
        private = '不可出现在生活回顾的合成日记正文'
        app.mood_operation('save', {'mood': 4, 'energy': 0, 'body': private, 'recordedAt': self.today + 'T08:00'})
        app.mood_operation('save', {'mood': 2, 'energy': 8, 'recordedAt': self.today + 'T11:00'})
        app.mood_operation('save', {'body': private, 'recordedAt': self.today + 'T14:00'})
        day = self.health(app, 'day', date=self.today)
        self.assertNotIn(private, json.dumps(day, ensure_ascii=False))
        self.assertEqual(day['rest'], {'count': 3, 'seconds': 540})
        self.assertEqual(day['habits'], {'done': 2, 'total': 2})
        self.assertEqual(day['mood'], {'count': 3, 'average': 3, 'energyAverage': 4, 'latest': 2})
        requested = ['source:mood', 'source:rest-duration', 'source:rest-count', 'source:habit:drink']
        trend = self.health(app, 'trend', **{'from': self.before, 'to': self.today}, ids=requested + requested)
        self.assertEqual([series['id'] for series in trend['series']], requested)
        self.assertEqual(trend['series'][0]['points'][0]['readings'], [4, 2])
        self.assertEqual(trend['series'][1]['points'], [{'date': self.today, 'value': 9, 'count': 1, 'readings': [9]}])
        self.assertEqual([row['value'] for row in trend['series'][2]['points']], [2, 3])
        self.assertEqual([row['value'] for row in trend['series'][3]['points']], [24, 30])

    def test_ordinary_old_projection_restore_and_backup_keep_health(self):
        app = self.app()
        start_revision = app.record['revision']
        metric = self.metric(app)
        row = self.measurement(app, values={metric['id']: 0})
        # Ordinary UI payload from before both new health updates omits the private extension.
        old_data = json.loads(json.dumps(self.initial['data']))
        old_data['days'][self.today].pop('timedRestSeconds')
        app.save({'revision': start_revision, 'data': old_data})
        self.assertEqual(app.record['data']['days'][self.today]['timedRestSeconds'], 540)
        self.assertEqual(self.health(app, 'day', date=self.today)['records'][0], row)

        mirror = json.loads(self.legacy.read_text(encoding='utf-8'))
        del mirror['data'][KEY]
        mirror['revision'] += 1
        mirror['data']['days'][self.yesterday]['dry'] = '2'
        self.legacy.write_text(json.dumps(mirror), encoding='utf-8')
        app = self.app()
        self.assertEqual(self.health(app, 'day', date=self.today)['records'][0], row)
        self.assertEqual(app.record['data']['days'][self.yesterday]['dry'], '2')
        manager = app.data_management
        exported = manager.export()['record']
        self.assertIn(KEY, exported['data'])
        preview = manager.preview_import(json.dumps(self.initial))
        self.assertIn('现有指标和记录会保留', preview['message'])
        manager.restore(preview['id'], preview['token'])
        restored = self.health(app, 'day', date=self.today)['records'][0]
        self.assertEqual(restored['values'], row['values'])
        self.assertGreater(restored['version'], row['version'])
        with self.assertRaisesRegex(ValueError, '已经修改'):
            self.health(app, 'record-delete', id=row['id'], version=row['version'])

        damaged = json.loads(json.dumps(app.record))
        damaged['data'][KEY]['records'][row['id']]['values'][metric['id']]['formatVersion'] = 95
        with self.assertRaisesRegex(StorageError, '健康指标档案'):
            DatabaseStore(self.profile).save(damaged)

    def test_http_session_boundary_and_export_redaction(self):
        opener = build_opener(ProxyHandler({}))
        with desktop_runtime(self.profile) as (url, app):
            indicator = self.metric(app, name='需要保密的合成指标', type='text')
            self.measurement(app, values={indicator['id']: '合成私人健康值'})
            def get(route):
                with opener.open(url + route, timeout=5) as response:
                    return json.load(response)
            def post(route, token=None):
                headers = {'Content-Type': 'application/json', 'Origin': url.rstrip('/')}
                if token is not None:
                    headers['X-Slowly-Token'] = token
                request = Request(url + route, data=b'{}', headers=headers)
                with opener.open(request, timeout=5) as response:
                    return json.load(response)
            main = get('api/state')
            self.assertTrue(main['healthProfile'])
            self.assertNotIn(KEY, main['data'])
            self.assertNotIn('合成私人健康值', json.dumps(get('api/timer'), ensure_ascii=False))
            with self.assertRaises(HTTPError) as context:
                post('api/health/list')
            self.assertEqual(context.exception.code, 403)
            updated = post('api/health/list', main['token'])
            self.assertEqual(updated['records'][0]['values'][indicator['id']]['value'], '合成私人健康值')
            self.assertIn(KEY, post('api/data/export', main['token'])['record']['data'])


if __name__ == '__main__':
    unittest.main()
