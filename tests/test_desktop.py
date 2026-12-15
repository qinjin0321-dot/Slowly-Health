import json
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from desktop import AlreadyRunning, serve_local, single_instance
from launcher import BASE


class DesktopTests(unittest.TestCase):
    def setUp(self):
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.data_dir = Path(temp_dir.name) / 'desktop-data'
        self.opener = build_opener(ProxyHandler({}))

    def get_state(self, url):
        with self.opener.open(url + 'api/state', timeout=5) as response:
            return json.load(response)

    def post(self, url, endpoint, token, payload):
        request = Request(
            url + 'api/' + endpoint,
            data=json.dumps(payload).encode(),
            headers={
                'Content-Type': 'application/json',
                'X-Slowly-Token': token,
                'Origin': url.rstrip('/'),
            },
        )
        return self.opener.open(request, timeout=5)

    def test_loads_bundled_page_and_blocks_updates(self):
        runtime = self.data_dir / 'runtime'
        runtime.mkdir(parents=True)
        (runtime / 'active.json').write_text('{"current":"99.0.0"}', encoding='utf-8')
        config = self.data_dir / 'config.local.json'
        config_contents = '{"repo":"example/previous-app","auto":true}'
        config.write_text(config_contents, encoding='utf-8')

        with serve_local(self.data_dir) as url:
            with self.opener.open(url, timeout=5) as response:
                self.assertEqual(response.read(), BASE.read_bytes())

            state = self.get_state(url)
            self.assertFalse(state['updatesEnabled'])
            self.assertFalse(state['auto'])
            self.assertEqual(state['repo'], '')
            for endpoint in ('config', 'check', 'install', 'rollback'):
                with self.subTest(endpoint=endpoint):
                    with self.assertRaises(HTTPError) as raised:
                        self.post(url, endpoint, state['token'], {})
                    with raised.exception as error:
                        self.assertEqual(error.code, 403)

        self.assertEqual(config.read_text(encoding='utf-8'), config_contents)

    def test_saves_in_desktop_directory_and_restores_after_restart(self):
        data = {'days': {}, 'habits': [{'id': 'test-habit'}], 'settings': {}}
        with serve_local(self.data_dir) as url:
            address = urlsplit(url)
            self.assertEqual(address.hostname, '127.0.0.1')
            state = self.get_state(url)
            payload = {'revision': state['revision'], 'data': data}
            with self.post(url, 'save', state['token'], payload) as response:
                self.assertEqual(json.load(response), {'revision': 1})

        with socket.socket() as client:
            client.settimeout(2)
            self.assertNotEqual(client.connect_ex((address.hostname, address.port)), 0)
        record_file = self.data_dir / 'data' / 'health.json'
        self.assertEqual(json.loads(record_file.read_text(encoding='utf-8'))['data'], data)

        with serve_local(self.data_dir) as url:
            restored = self.get_state(url)
            self.assertEqual(restored['revision'], 1)
            self.assertEqual(restored['data'], data)

    @unittest.skipUnless(sys.platform == 'win32', 'Windows desktop instance lock')
    def test_excludes_a_second_instance_until_the_first_exits(self):
        with single_instance(self.data_dir):
            with self.assertRaises(AlreadyRunning), single_instance(self.data_dir):
                self.fail('A second instance acquired the active desktop lock')
        with single_instance(self.data_dir):
            self.assertTrue(self.data_dir.is_dir())
