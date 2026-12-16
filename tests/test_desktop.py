import json
import socket
import sys
import tempfile
import unittest
from email.message import Message
from pathlib import Path
from ssl import SSLCertVerificationError
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener
from unittest.mock import patch

from desktop import AlreadyRunning, serve_local, single_instance
from launcher import BASE, OFFICIAL_RELEASES, OFFICIAL_REPO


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

    def test_loads_bundled_page_and_checks_official_releases_only(self):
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
            self.assertEqual(state['updatesMode'], 'desktop-check')
            self.assertFalse(state['auto'])
            self.assertEqual(state['repo'], OFFICIAL_REPO)
            self.assertEqual(state['releasesUrl'], OFFICIAL_RELEASES)
            web_release = {'tag_name': 'v9.0.0', 'assets': [{'name': 'slowly-health.html', 'state': 'uploaded'}]}
            with patch('launcher.read_remote', return_value=json.dumps(web_release).encode()) as fetch:
                with self.post(url, 'check', state['token'], {}) as response:
                    result = json.load(response)
                self.assertFalse(result['available'])
                self.assertEqual(result['version'], '9.0.0')
                self.assertEqual(result['releaseUrl'], OFFICIAL_RELEASES + '/tag/v9.0.0')
                fetch.assert_called_once_with(f'https://api.github.com/repos/{OFFICIAL_REPO}/releases/latest', 2*1024*1024)
            for endpoint in ('config', 'install', 'rollback'):
                with self.subTest(endpoint=endpoint):
                    with self.assertRaises(HTTPError) as raised:
                        self.post(url, endpoint, state['token'], {})
                    with raised.exception as error:
                        self.assertEqual(error.code, 403)

        self.assertEqual(config.read_text(encoding='utf-8'), config_contents)

    def test_desktop_release_check_requires_an_official_hashed_package(self):
        package_url = OFFICIAL_RELEASES + '/download/v9.0.0/SlowlyHealth.exe'
        package = {'name': 'SlowlyHealth.exe', 'state': 'uploaded', 'digest': 'sha256:' + 'a'*64}
        with serve_local(self.data_dir) as url:
            state = self.get_state(url)
            for asset_url, available in ((package_url, True), ('https://example.com/SlowlyHealth.exe', False)):
                with self.subTest(asset_url=asset_url):
                    release = {'tag_name': 'v9.0.0', 'assets': [{**package, 'browser_download_url': asset_url}]}
                    with patch('launcher.read_remote', return_value=json.dumps(release).encode()):
                        with self.post(url, 'check', state['token'], {}) as response:
                            result = json.load(response)
                    self.assertEqual(result['available'], available)
                    self.assertEqual(result['releaseUrl'], OFFICIAL_RELEASES + '/tag/v9.0.0')

    def test_desktop_release_check_keeps_official_link_after_certificate_error(self):
        with serve_local(self.data_dir) as url:
            state = self.get_state(url)
            untrusted = URLError(SSLCertVerificationError('cannot verify GitHub certificate'))
            with patch('launcher.read_remote', side_effect=untrusted):
                with self.assertRaises(HTTPError) as raised:
                    self.post(url, 'check', state['token'], {})
                with raised.exception as error:
                    self.assertEqual(error.code, 400)
                    self.assertIn('HTTPS 证书', json.load(error)['error'])
            self.assertEqual(self.get_state(url)['releasesUrl'], OFFICIAL_RELEASES)

    def test_desktop_release_check_reads_official_page_when_api_is_limited(self):
        headers = Message()
        headers['X-RateLimit-Remaining'] = '0'
        limited = HTTPError('https://api.github.com/', 403, 'rate limit exceeded', headers, None)
        page_url = OFFICIAL_RELEASES + '/tag/v9.0.0'
        with serve_local(self.data_dir) as url:
            state = self.get_state(url)
            with patch('launcher.read_remote', side_effect=limited), patch('launcher.open_remote') as fetch_page:
                page = fetch_page.return_value.__enter__.return_value
                page.geturl.return_value = page_url
                with self.post(url, 'check', state['token'], {}) as response:
                    result = json.load(response)
                self.assertEqual(result['version'], '9.0.0')
                self.assertEqual(result['releaseUrl'], page_url)
                self.assertFalse(result['available'])
                fetch_page.assert_called_once_with(OFFICIAL_RELEASES + '/latest', 'text/html')

                page.geturl.return_value = 'https://example.com/releases/tag/v9.0.0'
                with self.assertRaises(HTTPError) as raised:
                    self.post(url, 'check', state['token'], {})
                with raised.exception as error:
                    self.assertEqual(error.code, 400)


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
