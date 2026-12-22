import copy
import json
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from data_store import DATABASE_NAME
from desktop import desktop_runtime, serve_local
from launcher import BASE, Handler, State, ThreadingHTTPServer


class DataManagementHttpTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.profile = Path(temporary.name).resolve() / 'desktop'
        self.legacy = self.profile / 'data' / 'health.json'
        self.opener = build_opener(ProxyHandler({}))
        self.record = {
            'revision': 7,
            'olderExtension': {'marker': 'synthetic'},
            'data': {
                'habits': [{'id': 'h0', 'n': '合成习惯'}, {'id': 'h1', 'n': '合成休息'}],
                'days': {
                    '2026-12-01': {'values': {'h0': 1, 'h1': 2}, 'breaks': 2, 'dry': '0',
                                   'olderField': {'marker': '合成'}},
                    '2026-12-02': {'values': {'h0': 0}, 'lids': []},
                },
                'settings': {'work': 30, 'rest': 5, 'sound': False},
                'care': {'appointment': False},
            },
            'timer': {'phase': 'work', 'remaining': 487, 'deadline': None, 'seq': 6},
        }
        self.stats = {'days': 2, 'habits': 2, 'checkIns': 2, 'bodyRecords': 1, 'rests': 2}

    def seed_legacy(self):
        self.legacy.parent.mkdir(parents=True)
        raw = b'\xef\xbb\xbf' + json.dumps(self.record, ensure_ascii=False, indent=4).encode('utf-8')
        self.legacy.write_bytes(raw)
        return raw

    def get(self, url, endpoint):
        with self.opener.open(url + 'api/' + endpoint, timeout=5) as response:
            return json.load(response)

    def post(self, url, endpoint, token, payload=None, headers=None):
        request = Request(
            url + 'api/' + endpoint,
            data=json.dumps({} if payload is None else payload).encode('utf-8'),
            headers={
                'Content-Type': 'application/json',
                'X-Slowly-Token': token,
                'Origin': url.rstrip('/'),
                **(headers or {}),
            },
        )
        with self.opener.open(request, timeout=5) as response:
            return json.load(response)

    def post_error(self, code, url, endpoint, token, payload=None, headers=None):
        with self.assertRaises(HTTPError) as raised:
            self.post(url, endpoint, token, payload, headers)
        with raised.exception as response:
            self.assertEqual(response.code, code)
            return json.load(response)

    def change_note(self, url, note):
        state = self.get(url, 'state')
        state['data']['days']['2026-12-01']['note'] = note
        return self.post(url, 'save', state['token'], {'revision': state['revision'], 'data': state['data']})

    def test_desktop_data_endpoints_require_the_local_session_and_origin(self):
        with desktop_runtime(self.profile) as (url, _):
            state = self.get(url, 'state')
            self.assertIs(state['dataManagement'], True)
            token = state['token']
            accepted = self.post(url, 'data/info', token)
            self.assertEqual(accepted['storage'], 'SQLite')
            self.assertEqual(accepted['automatic'], {'enabled': True, 'intervalDays': 1})
            self.assertIsNone(accepted['migration'])
            self.assertEqual(self.post_error(403, url, 'data/info', '')['code'], 'session_expired')
            for headers in ({'Origin': 'https://example.invalid'}, {'Sec-Fetch-Site': 'cross-site'},
                            {'Host': 'example.invalid'}):
                with self.subTest(headers=headers):
                    rejected = self.post_error(403, url, 'data/export', token, headers=headers)
                    self.assertEqual(rejected['code'], 'origin_denied')
            self.post_error(415, url, 'data/config', token, headers={'Content-Type': 'text/plain'})
            self.post_error(404, url, 'data/unsupported', token)

    def test_migration_writes_restart_and_full_export_preserve_legacy_fields_and_timer(self):
        source = self.seed_legacy()
        with serve_local(self.profile) as url:
            state = self.get(url, 'state')
            self.assertEqual(state['revision'], self.record['revision'])
            self.assertEqual(state['data'], self.record['data'])
            self.assertEqual(state['timer']['remaining'], 487)
            self.assertEqual(self.legacy.read_bytes(), source)
            self.assertTrue(self.legacy.with_name(DATABASE_NAME).is_file())
            token = state['token']
            info = self.post(url, 'data/info', token)
            self.assertEqual(info['stats'], self.stats)
            self.assertGreater(info['migration']['unknownFields'], 0)
            self.assertTrue(any(item['reason'] == 'migration' for item in info['backups']))
            archive = next((self.profile / 'backup' / 'migration').glob('*.json'))
            self.assertEqual(archive.read_bytes(), source)
            self.assertEqual(self.post(url, 'data/export', token)['record'], self.record)
            self.assertEqual(self.change_note(url, '写入合成数据')['revision'], 8)

        expected = copy.deepcopy(self.record)
        expected['revision'] = 8
        expected['data']['days']['2026-12-01']['note'] = '写入合成数据'
        self.assertEqual(json.loads(self.legacy.read_bytes()), expected)
        with serve_local(self.profile) as url:
            state = self.get(url, 'state')
            self.assertEqual(state['data'], expected['data'])
            self.assertEqual(state['timer']['remaining'], 487)
            exported = self.post(url, 'data/export', state['token'])
            self.assertTrue(exported['filename'].endswith('.json'))
            self.assertEqual(exported['record'], expected)
            checked = self.post(url, 'data/check', state['token'])
            self.assertIs(checked['ok'], True)

    def test_manual_backup_preflight_and_restore_preserve_previous_state_in_a_backup(self):
        self.seed_legacy()
        with serve_local(self.profile) as url:
            token = self.get(url, 'state')['token']
            configured = self.post(url, 'data/config', token, {'enabled': False, 'intervalDays': 7})
            self.assertEqual(configured['automatic'], {'enabled': False, 'intervalDays': 7})
            backup = self.post(url, 'data/backup', token)['latestBackup']
            self.assertEqual((backup['reason'], backup['format']), ('manual', 'sqlite'))
            self.assertGreater(backup['bytes'], 0)
            changed = self.change_note(url, '恢复前新记录')
            preview = self.post(url, 'data/restore-preview', token, {'id': backup['id']})
            self.assertEqual(preview['stats'], self.stats)
            self.assertIn('恢复前新记录', self.get(url, 'state')['data']['days']['2026-12-01']['note'])
            result = self.post(url, 'data/restore', token, {'id': backup['id'], 'token': preview['token']})
            self.assertIs(result['ok'], True)
            state = self.get(url, 'state')
            self.assertEqual(state['data'], self.record['data'])
            self.assertEqual(state['revision'], changed['revision'] + 1)
            self.assertEqual(state['timer']['remaining'], 487)
            self.assertFalse(state['timer']['running'])
            before_restore = self.post(url, 'data/info', token)['latestBackup']
            self.assertEqual(before_restore['reason'], 'before-restore')
            undo = self.post(url, 'data/restore-preview', token, {'id': before_restore['id']})
            self.post(url, 'data/restore', token, {'id': before_restore['id'], 'token': undo['token']})
            self.assertEqual(self.get(url, 'state')['data']['days']['2026-12-01']['note'], '恢复前新记录')

    def test_invalid_backup_selection_confirmation_and_stale_preview_leave_data_available(self):
        self.seed_legacy()
        with serve_local(self.profile) as url:
            token = self.get(url, 'state')['token']
            self.post_error(400, url, 'data/config', token, {'enabled': True, 'intervalDays': 31})
            self.post_error(400, url, 'data/config', token, {'enabled': True, 'intervalDays': True})
            self.post_error(400, url, 'data/restore-preview', token, {'id': '../data/health.json'})
            backup = self.post(url, 'data/backup', token)['latestBackup']
            selection = {'id': backup['id']}
            self.post_error(400, url, 'data/restore', token, {**selection, 'token': 'not-previewed'})
            preview = self.post(url, 'data/restore-preview', token, selection)
            self.change_note(url, '预检之后继续写入')
            stale = self.post_error(400, url, 'data/restore', token, {**selection, 'token': preview['token']})
            self.assertIn('重新预检', stale['error'])
            preview = self.post(url, 'data/restore-preview', token, selection)
            path = self.profile / 'backup' / 'database' / backup['id'].removeprefix('local-') / DATABASE_NAME
            with path.open('ab') as file:
                file.write(b'synthetic corruption')
            invalid = self.post_error(400, url, 'data/restore', token, {**selection, 'token': preview['token']})
            self.assertIn('校验失败', invalid['error'])
            self.assertEqual(self.get(url, 'state')['data']['days']['2026-12-01']['note'], '预检之后继续写入')
            self.assertTrue(self.post(url, 'data/check', token)['ok'])

    def test_portable_import_preflight_preserves_fields_and_never_resumes_an_old_deadline(self):
        self.seed_legacy()
        portable = copy.deepcopy(self.record)
        portable['revision'] = 99
        portable['data']['days']['2026-12-01']['olderField'] = {'imported': ['合成', 0]}
        portable['timer'] = {'phase': 'rest', 'remaining': 167, 'deadline': 4_092_599_365_110, 'seq': 60}
        with serve_local(self.profile) as url:
            token = self.get(url, 'state')['token']
            self.post_error(400, url, 'data/import-preview', token, {'json': '{"revision":7,"data":{"days":[]}}'})
            preview = self.post(url, 'data/import-preview', token, {'json': json.dumps(portable, ensure_ascii=False)})
            self.assertEqual(preview['id'], 'portable-json')
            self.assertEqual(preview['stats'], self.stats)
            self.assertEqual(self.post(url, 'data/export', token)['record'], self.record)
            confirmed = self.post(url, 'data/restore', token, {'id': preview['id'], 'token': preview['token']})
            self.assertIs(confirmed['ok'], True)
            exported = self.post(url, 'data/export', token)['record']
            self.assertEqual(exported['revision'], self.record['revision'] + 1)
            self.assertEqual(exported['data'], portable['data'])
            self.assertEqual(exported['olderExtension'], portable['olderExtension'])
            timer = self.get(url, 'state')['timer']
            self.assertEqual((timer['phase'], timer['remaining'], timer['running']), ('rest', 167, False))

    def test_legacy_browser_uses_json_without_desktop_data_endpoints(self):
        root = self.profile.parent / 'browser'
        (root / 'app').mkdir(parents=True)
        shutil.copyfile(BASE, root / 'app' / 'index.html')
        with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
            server.state = State(root)
            server.host = f'127.0.0.1:{server.server_port}'
            url = f'http://{server.host}/'
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                state = self.get(url, 'state')
                self.assertFalse(state.get('dataManagement', False))
                self.post_error(404, url, 'data/info', state['token'])
                self.post_error(404, url, 'data/import-preview', state['token'], {'json': '{}'})
                self.post(url, 'save', state['token'], {'revision': 0, 'data': self.record['data']})
                self.assertEqual(self.get(url, 'state')['data'], self.record['data'])
                self.assertTrue((root / 'data' / 'health.json').is_file())
                self.assertFalse((root / 'data' / DATABASE_NAME).exists())
            finally:
                server.shutdown()
                thread.join()
