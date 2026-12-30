import base64
import hashlib
import io
import json
import os
from email.message import Message
from http.client import IncompleteRead
from pathlib import Path
from socket import timeout as SocketTimeout
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

import desktop_update as update
from desktop import desktop_runtime
from launcher import State, desktop_asset_size, desktop_release_feed, latest_desktop_release


class Response(io.BytesIO):
    def __init__(self, raw, url):
        super().__init__(raw)
        self.url = url

    def geturl(self):
        return self.url


def asset(version, name, data):
    return {
        'name': name, 'state': 'uploaded', 'size': len(data),
        'digest': 'sha256:' + hashlib.sha256(data).hexdigest(),
        'browser_download_url': f'{update.RELEASES}/download/{update.TAG_PREFIX}{version}/{name}',
    }


class DesktopReleaseDiscoveryTests(unittest.TestCase):
    def setUp(self):
        # Tests opt in to the new static endpoint explicitly.
        static = patch('launcher.latest_desktop_manifest', side_effect=ValueError('fixture has no static index'))
        static.start()
        self.addCleanup(static.stop)

    def test_stable_desktop_tags_are_selected_across_pages_by_version(self):
        legacy_releases = [{'tag_name': 'v9.5.0'}] * 39 + [{'tag_name': 'desktop-v2.4.9'}]
        desktop_releases = [
            {'tag_name': 'desktop-v2.5.0'}, {'tag_name': 'desktop-v2.4.10'},
            {'tag_name': 'desktop-v9.0.0', 'prerelease': True}, {'tag_name': 'desktop-v8.0.0', 'draft': True},
            {'tag_name': 'desktop-v7.0.0-rc1'}, {'tag_name': None},
        ]
        pages = [json.dumps(page).encode() for page in (legacy_releases, desktop_releases)]
        with patch('launcher.read_remote', side_effect=pages) as request:
            release, tag, version = latest_desktop_release()
        self.assertEqual(release, desktop_releases[0])
        self.assertEqual((tag, version), ('desktop-v2.5.0', '2.5.0'))
        self.assertEqual([call.args[0].split('?')[-1] for call in request.call_args_list],
                         ['per_page=40&page=1', 'per_page=40&page=2'])

    def test_public_feed_selects_the_latest_desktop_tag_from_the_exact_repository(self):
        entries = ''.join(f'<entry><link rel="alternate" href="{url}"/></entry>' for url in (
            f'{update.RELEASES}/tag/v20.0.0', f'{update.RELEASES}/tag/desktop-v2.7.0',
            f'{update.RELEASES}/tag/desktop-v2.10.0', f'{update.RELEASES}/tag/desktop-v8.0.0-rc1',
            'https://github.com/another/Slowly-Health/releases/tag/desktop-v9.1.0',
        ))
        feed = f'<feed xmlns="http://www.w3.org/2005/Atom">{entries}</feed>'.encode()
        with patch('launcher.read_remote', return_value=feed) as request:
            self.assertEqual(desktop_release_feed(), ({'body': ''}, 'desktop-v2.10.0', '2.10.0'))
        request.assert_called_once_with(update.RELEASES + '.atom', 256 * 1024)

    def test_throttled_api_offers_install_and_allows_public_retry(self):
        headers = Message()
        headers['Retry-After'] = '90'
        error = HTTPError('https://api.github.com', 403, 'rate limit exceeded', headers, None)
        version = '2.10.0'
        tag = update.TAG_PREFIX + version
        assets = [asset(version, update.EXE_NAME, b'portable'), asset(version, update.SIGNATURE_NAME, b'signature')]
        with TemporaryDirectory() as folder:
            updater = update.DesktopUpdater(folder, executable=Path(folder) / update.EXE_NAME,
                                            keys=[object()], version='2.7.0')
            state = State(local_root=folder, updates_enabled=False, desktop_updater=updater)
            with patch('launcher.latest_desktop_release', side_effect=[error, None]) as rest, \
                 patch('launcher.desktop_release_feed', side_effect=lambda: ({'body': '绿色小叶子'}, tag, version)) as feed, \
                 patch('desktop_release_web.web_release_assets', side_effect=[TimeoutError(), assets]), \
                 patch('desktop_update.time.monotonic', return_value=10) as clock:
                result = state.check_desktop()
                self.assertEqual(result['releaseUrl'], f'{update.RELEASES}/tag/{tag}')
                self.assertIn('暂时无法读取更新附件', result['message'])
                self.assertFalse(result['available'])
                self.assertIsNone(updater.candidate)
                clock.return_value = 99
                result = state.check_desktop()
                self.assertTrue(result['available'])
                self.assertEqual(result['latestVersion'], version)
                self.assertEqual(result['notes'], '绿色小叶子')
                self.assertEqual(updater.candidate[0], version)
                rest.assert_called_once_with()
                self.assertEqual(feed.call_count, 2)
                clock.return_value = 100
                self.assertNotEqual(state.check_desktop(), result)
                self.assertEqual(rest.call_count, 2)

    def test_public_feed_current_version_requires_no_asset_fetches(self):
        version = '2.7.1'
        tag = update.TAG_PREFIX + version
        with TemporaryDirectory() as folder:
            updater = update.DesktopUpdater(folder, version=version)
            state = State(local_root=folder, updates_enabled=False, desktop_updater=updater)
            with patch('launcher.latest_desktop_release', side_effect=URLError('fixture unreachable')), \
                 patch('launcher.desktop_release_feed', return_value=({'body': '绿色小叶子'}, tag, version)), \
                 patch('desktop_release_web.web_release_assets') as fetch_assets:
                result = state.check_desktop()
            self.assertFalse(result['available'])
            self.assertEqual(result['latestVersion'], version)
            self.assertEqual(result['notes'], '绿色小叶子')
            self.assertIn('已是最新', result['message'])
            fetch_assets.assert_not_called()

    def test_public_asset_metadata_checks_host_and_exact_length_without_reading_package(self):
        def open_fixture(url, _accept):
            response = Response(b'not read by release discovery', url)
            response.status = 200
            response.headers = Message()
            response.headers['Content-Length'] = '384'
            response.read = Mock(side_effect=AssertionError('must only read response headers'))
            return response

        exact_url = f'{update.RELEASES}/download/desktop-v2.7.1/{update.SIGNATURE_NAME}'
        with patch('launcher.open_remote', side_effect=open_fixture):
            self.assertEqual(desktop_asset_size(exact_url, 1024), 384)
            with self.assertRaisesRegex(ValueError, '非官方'):
                desktop_asset_size('https://unrelated.example/sig', 1024)
            with self.assertRaisesRegex(ValueError, '准确大小'):
                desktop_asset_size(exact_url, 100)

    def test_ordinary_forbidden_response_can_try_public_page_without_deferring_rest(self):
        error = HTTPError('https://api.github.com', 403, 'Forbidden', Message(), None)
        with TemporaryDirectory() as folder:
            updater = update.DesktopUpdater(folder)
            state = State(local_root=folder, updates_enabled=False, desktop_updater=updater)
            with patch('launcher.latest_desktop_release', side_effect=error), \
                 patch('launcher.desktop_release_feed', return_value=None) as feed:
                with self.assertRaisesRegex(ValueError, '拒绝了本次请求'):
                    state.check_desktop()
            feed.assert_called_once_with()
            self.assertFalse(updater.api_check_deferred())

    def test_rate_limit_uses_reset_and_safely_handles_an_unavailable_feed(self):
        headers = Message()
        headers['X-RateLimit-Remaining'] = '0'
        headers['X-RateLimit-Reset'] = '1700'
        error = HTTPError('https://api.github.com', 403, 'rate limit exceeded', headers, None)
        with patch('desktop_update.time.time', return_value=1200):
            self.assertEqual(update.rate_limit_wait(error), 500)
        with TemporaryDirectory() as folder:
            updater = update.DesktopUpdater(folder)
            state = State(local_root=folder, updates_enabled=False, desktop_updater=updater)
            with patch('launcher.latest_desktop_release', side_effect=error), \
                 patch('launcher.read_remote', return_value=b'<feed malformed'):
                result = state.check_desktop()
        self.assertIn('无法确认最新桌面版', result['message'])
        self.assertIn('离线使用', result['message'])
        self.assertFalse(result['available'])

    def test_rate_limit_without_retry_headers_waits_one_minute(self):
        error = HTTPError('https://api.github.com', 429, 'Too Many Requests', None, None)
        self.assertEqual(update.rate_limit_wait(error), 60)

    def test_signed_static_discovery_skips_rest_and_supplies_setup_link(self):
        version = '2.7.3'
        tag = update.TAG_PREFIX + version
        assets = [asset(version, name, b'fixture') for name in (update.EXE_NAME, update.SIGNATURE_NAME, update.SETUP_NAME)]
        with TemporaryDirectory() as folder:
            updater = update.DesktopUpdater(folder, executable=Path(folder) / update.EXE_NAME,
                                            keys=[object()], version='2.7.2')
            state = State(local_root=folder, updates_enabled=False, desktop_updater=updater)
            with patch('launcher.latest_desktop_manifest', return_value=({'assets': assets, 'body': '更新说明'}, tag, version)), \
                 patch('launcher.latest_desktop_release', side_effect=URLError('fixture unavailable')) as rest:
                result = state.check_desktop()
            self.assertTrue(result['available'])
            self.assertEqual(result['source'], 'manifest')
            self.assertEqual(result['notes'], '更新说明')
            self.assertTrue(result['setupUrl'].endswith('/' + update.SETUP_NAME))
            rest.assert_not_called()

    def test_offline_check_keeps_known_version_without_offering_install(self):
        version = '2.7.3'
        tag = update.TAG_PREFIX + version
        with TemporaryDirectory() as folder:
            program = Path(folder) / update.EXE_NAME
            updater = update.DesktopUpdater(folder, executable=program, keys=[object()], version='2.7.2')
            release = {'assets': [asset(version, name, b'fixture') for name in (update.EXE_NAME, update.SIGNATURE_NAME)],
                       'body': '上次的更新说明'}
            updater.record_release_check(updater.consider(release, tag, version), source='rest')
            updater = update.DesktopUpdater(folder, executable=program, keys=[object()], version='2.7.2')
            state = State(local_root=folder, updates_enabled=False, desktop_updater=updater)
            with patch('launcher.latest_desktop_release', side_effect=URLError('fixture offline')), \
                 patch('launcher.desktop_release_feed', side_effect=TimeoutError()):
                result = state.check_desktop()
            self.assertTrue(result['cached'])
            self.assertFalse(result['available'])
            self.assertFalse(result['confirmed'])
            self.assertEqual(result['latestVersion'], version)
            self.assertEqual(result['notes'], '上次的更新说明')
            self.assertNotIn('已是最新', result['message'])
            self.assertIsNone(updater.candidate)

    def test_check_intervals_backoff_clicks_and_rate_limit_survive_restart(self):
        with TemporaryDirectory() as folder, patch('desktop_update.time.time', return_value=100000), \
                patch('desktop_update.time.monotonic', return_value=300) as monotonic:
            updater = update.DesktopUpdater(folder)
            verified = {'latestVersion': '2.7.2', 'notes': '更新'}
            updater.record_release_check(verified, source='rest')
            self.assertEqual(updater.next_automatic_check(startup=True), 6 * 3600)
            self.assertEqual(updater.next_automatic_check(), 12 * 3600)
            self.assertEqual([updater.retry_automatic_check() for _ in range(7)],
                             [300, 600, 1200, 2400, 3600, 43200, 300])
            check = Mock(side_effect=lambda: updater.unavailable('fixture temporary error'))
            updater.manual_check(check)
            self.assertEqual(updater.manual_check(check), updater.latest)
            check.assert_called_once_with()
            monotonic.return_value += update.MANUAL_CHECK_INTERVAL
            updater.manual_check(check)
            self.assertEqual(check.call_count, 2)
            updater.defer_api_check(90)
            reopened = update.DesktopUpdater(folder)
            self.assertTrue(reopened.api_check_deferred())
            monotonic.return_value += 90
            self.assertFalse(reopened.api_check_deferred())


@unittest.skipUnless(sys.platform == 'win32', 'Windows RSA verification')
class FullDesktopUpdateTests(unittest.TestCase):
    version = '9.8.7'
    tag = update.TAG_PREFIX + version
    parent = 123
    payload = b'isolation-only full-app fixture'

    @classmethod
    def sign(cls, data):
        payload = update.signed_payload(cls.version, len(data), hashlib.sha256(data).hexdigest())
        powershell = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
        script = r'''
$ErrorActionPreference = 'Stop'
$bytes = [Convert]::FromBase64String($env:SLOWLY_FIXTURE_MESSAGE)
$rsa = [System.Security.Cryptography.RSA]::Create(2048)
try {
  $key = $rsa.ExportParameters($false)
  $signature = $rsa.SignData($bytes, [System.Security.Cryptography.HashAlgorithmName]::SHA256, [System.Security.Cryptography.RSASignaturePadding]::Pkcs1)
  @{
    exponent = [Convert]::ToBase64String($key.Exponent)
    modulus = [Convert]::ToBase64String($key.Modulus)
    signature = [Convert]::ToBase64String($signature)
  } | ConvertTo-Json -Compress
} finally { $rsa.Dispose() }
'''
        output = subprocess.run([str(powershell), '-NoProfile', '-NonInteractive', '-Command', script],
                                env={**os.environ, 'SLOWLY_FIXTURE_MESSAGE': base64.b64encode(payload).decode('ascii')},
                                capture_output=True, text=True, check=True, timeout=20)
        result = json.loads(output.stdout)
        keys = ((base64.b64decode(result['exponent']).hex(), base64.b64decode(result['modulus']).hex()),)
        return keys, base64.b64decode(result['signature'])

    @classmethod
    def setUpClass(cls):
        cls.keys, cls.signature = cls.sign(cls.payload)

    def setUp(self):
        static = patch('launcher.latest_desktop_manifest', side_effect=ValueError('fixture has no static index'))
        static.start()
        self.addCleanup(static.stop)
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name).resolve()
        self.install = root / 'install'
        self.data = root / 'profile'
        self.install.mkdir()
        self.data.mkdir()
        self.original = self.install / update.EXE_NAME
        self.original.write_bytes(b'old app fixture')
        self.profile_files = ('data/health.json', 'data/diary.json', 'desktop-window.json', 'desktop-update.json')
        for name in self.profile_files:
            path = self.data / name
            path.parent.mkdir(exist_ok=True)
            payload = {'revision': 0, 'data': None} if name == 'data/health.json' else {'fixture': name}
            path.write_text(json.dumps(payload), encoding='utf-8')
        self.updater = update.DesktopUpdater(self.data, self.original, keys=self.keys)
        self.release = {'assets': [asset(self.version, update.EXE_NAME, self.payload),
                                   asset(self.version, update.SIGNATURE_NAME, self.signature)],
                        'body': 'Synthetic release notes'}

    def open(self, url, mime):
        raw = self.signature if url.endswith('.sig') else self.payload
        return Response(raw, url)

    def prepare(self):
        self.assertTrue(self.updater.consider(self.release, self.tag, self.version)['available'])
        self.updater.prepare(self.version, self.open)
        return self.updater.staged

    def authorize(self, stage):
        update.write_json(self.data / update.PENDING, {'stage': str(stage), 'phase': 'waiting', 'parent': self.parent})

    def profile_snapshot(self):
        return {name: (self.data / name).read_bytes() for name in self.profile_files}

    def test_startup_checks_default_on_and_saved_opt_out_is_respected(self):
        self.updater.config.unlink()
        new_profile = update.DesktopUpdater(self.data, self.original)
        self.assertTrue(new_profile.auto)
        new_profile.configure(False, update.write_json)
        self.assertFalse(update.DesktopUpdater(self.data, self.original).auto)

    def test_exact_official_assets_and_pinned_key_required(self):
        unconfigured = update.DesktopUpdater(self.data, self.original, keys=())
        self.assertFalse(unconfigured.consider(self.release, self.tag, self.version)['available'])
        self.release['assets'].append(self.release['assets'][0])
        self.assertFalse(self.updater.consider(self.release, self.tag, self.version)['available'])
        self.release['assets'].pop()
        self.release['assets'][0]['browser_download_url'] = 'https://example.invalid/SlowlyHealth.exe'
        self.assertFalse(self.updater.consider(self.release, self.tag, self.version)['available'])

    def test_setup_release_attachment_is_not_downloaded_as_an_update(self):
        setup = asset(self.version, 'SlowlyHealth-Setup.exe', b'installer fixture')
        signature, package = self.release['assets'][1], self.release['assets'][0]
        self.release['assets'] = [setup, signature, package]
        self.assertTrue(self.updater.consider(self.release, self.tag, self.version)['available'])

        download = Mock(side_effect=self.open)
        self.updater.prepare(self.version, download)
        self.assertEqual([call.args[0] for call in download.call_args_list],
                         [signature['browser_download_url'], package['browser_download_url']])
        self.assertEqual((self.updater.staged / update.STAGED).read_bytes(), self.payload)

        self.release['assets'] = [setup, signature]
        self.assertFalse(self.updater.consider(self.release, self.tag, self.version)['available'])

    def test_valid_hash_without_valid_signature_is_rejected_before_exe_download(self):
        bad_signature = bytes([self.signature[0] ^ 1]) + self.signature[1:]
        self.release['assets'][1] = asset(self.version, update.SIGNATURE_NAME, bad_signature)
        self.updater.consider(self.release, self.tag, self.version)
        download = Mock(side_effect=lambda url, _mime: Response(bad_signature, url))
        with self.assertRaisesRegex(ValueError, '签名无效'):
            self.updater.prepare(self.version, download)
        download.assert_called_once()
        self.assertEqual(list(self.install.iterdir()), [self.original])
        self.assertEqual(self.original.read_bytes(), b'old app fixture')

    def test_interrupted_and_timed_out_downloads_clean_partial_files(self):
        self.updater.consider(self.release, self.tag, self.version)
        for error, message in ((IncompleteRead(b'partial'), '下载中断'),
                               (TimeoutError(), '超时'), (SocketTimeout('timed out'), '超时')):
            with self.subTest(error=type(error).__name__):
                def open_fixture(url, mime):
                    if url.endswith('.sig'):
                        return self.open(url, mime)
                    response = Mock(wraps=Response(self.payload, url))
                    response.__enter__ = Mock(return_value=response)
                    response.__exit__ = Mock(return_value=False)
                    response.read1 = Mock(side_effect=[self.payload[:3], error])
                    return response

                with self.assertRaisesRegex(ValueError, message):
                    self.updater.prepare(self.version, open_fixture)
                self.assertIsNone(self.updater.staged)
                self.assertEqual(list(self.install.iterdir()), [self.original])

    def test_empty_channel_and_network_failure_invalidate_candidate(self):
        self.updater.consider(self.release, self.tag, self.version)
        with desktop_runtime(self.data, self.updater) as (_, state):
            releases = json.dumps([{'tag_name': 'v99.9.9'}]).encode()
            with patch('launcher.read_remote', return_value=releases):
                result = state.check_desktop()
            self.assertEqual(result['currentVersion'], update.DESKTOP_VERSION)
            self.assertIsNone(result['latestVersion'])
            self.assertIsNone(result['version'])
            self.assertFalse(result['available'])
            self.assertIsNone(self.updater.candidate)
            for error, message in ((URLError('fixture offline'), '离线使用'),
                                   (URLError(SocketTimeout('timed out')), '超时'),
                                   (HTTPError('fixture URL', 403, '', None, None), '拒绝')):
                with self.subTest(error=type(error).__name__):
                    with patch('launcher.read_remote', side_effect=error):
                        with self.assertRaisesRegex(ValueError, message):
                            state.check_desktop()
                    self.assertIn(message, state.info()['desktopUpdate']['message'])

    def test_timer_prevents_download_and_final_start_then_reservation_blocks_duplicates(self):
        with desktop_runtime(self.data, self.updater) as (_, state):
            self.updater.consider(self.release, self.tag, self.version)
            state.timer_command('start')
            with patch('launcher.open_remote', side_effect=self.open) as request:
                with self.assertRaisesRegex(ValueError, '暂停计时'):
                    state.prepare_desktop_update(self.version)
                request.assert_not_called()
                state.timer_command('pause')
                state.prepare_desktop_update(self.version)
            state.timer_command('start')
            with patch('desktop_update.start_helper', return_value=Mock(pid=321)) as launch:
                with self.assertRaisesRegex(ValueError, '暂停计时'):
                    state.launch_desktop_update()
                launch.assert_not_called()
                state.timer_command('pause')
                self.assertTrue(state.launch_desktop_update())
                launch.assert_called_once()
            with self.assertRaisesRegex(ValueError, '等待应用重启'):
                state.timer_command('start')
            with self.assertRaisesRegex(ValueError, '等待应用重启'):
                state.save({})
            with self.assertRaisesRegex(ValueError, '已在安装'):
                self.updater.launch()
            self.assertEqual(update.read_json(self.data / update.PENDING)['worker'], 321)

    def test_pending_startup_requires_ready_target_and_owner(self):
        stage = self.prepare()
        self.authorize(stage)
        self.assertFalse(update.startup_update_permitted(self.data, stage / update.READY,
                                                        executable=self.original))
        pending = self.data / update.PENDING
        marker = update.read_json(pending)
        update.write_json(pending, {**marker, 'phase': 'verifying', 'worker': 321})
        with patch('desktop_update.process_alive', return_value=True):
            self.assertFalse(update.startup_update_permitted(self.data, None, executable=self.original))
            self.assertFalse(update.startup_update_permitted(self.data, stage / update.READY,
                                                            executable=self.install / 'Other.exe'))
            self.assertTrue(update.startup_update_permitted(self.data, stage / update.READY,
                                                           executable=self.original))

    def test_interrupted_waiting_update_resumes_old_app_with_missing_stage(self):
        stage = self.install / (update.STAGE_PREFIX + 'missing')
        self.authorize(stage)
        with patch('desktop_update.process_alive', return_value=False):
            self.assertTrue(update.startup_update_permitted(self.data, None, executable=self.original))
        self.assertFalse((self.data / update.PENDING).exists())
        self.assertEqual(self.updater.result()['status'], 'failed')
        self.assertEqual(self.original.read_bytes(), b'old app fixture')

    def test_next_normal_start_resumes_interrupted_upgrade_rollback(self):
        stage = self.prepare()
        self.authorize(stage)
        archive = update.snapshot_profile(self.data, stage)
        old = self.original.read_bytes()
        original_data = self.profile_snapshot()
        (stage / update.BACKUP).write_bytes(old)
        self.original.write_bytes(self.payload)
        (self.data / 'data/health.json').write_bytes(b'possible incomplete migration')
        pending = self.data / update.PENDING
        marker = update.read_json(pending)
        update.write_json(pending, {**marker, 'phase': 'verifying', 'worker': 321,
                                    'backupSha256': hashlib.sha256(old).hexdigest()})
        with patch('desktop_update.process_alive', return_value=False), \
             patch('desktop_update.start_helper', return_value=Mock(pid=os.getpid())) as helper:
            self.assertFalse(update.startup_update_permitted(self.data, None, executable=self.original))
        helper.assert_called_once_with(stage / update.HELPER, stage)
        self.assertEqual(update.read_json(pending)['phase'], 'restoring')
        with patch('desktop_update.wait_for_parent'), patch('desktop_update.subprocess.Popen') as restart:
            result = update.run_worker(stage / update.HELPER, stage, os.getpid(), keys=self.keys)
        restart.assert_called_once()
        self.assertEqual(result, 1)
        self.assertFalse(pending.exists())
        self.assertEqual(self.updater.result()['status'], 'rolled-back')
        self.assertEqual(Path(self.updater.result()['backup']), archive)
        self.assertEqual(self.original.read_bytes(), old)
        self.assertEqual(self.profile_snapshot(), original_data)

    def test_worker_revalidates_signed_payload_against_tampering(self):
        stage = self.prepare()
        self.authorize(stage)
        (stage / update.STAGED).write_bytes(b'X' * len(self.payload))
        with patch('desktop_update.wait_for_parent'), patch('desktop_update.process_alive', return_value=False), \
             patch('desktop_update.subprocess.Popen') as start:
            result = update.run_worker(stage / update.HELPER, stage, self.parent, keys=self.keys)
        self.assertEqual(result, 1)
        start.assert_called_once()
        self.assertIn('完整性', (stage / 'result.txt').read_text(encoding='utf-8'))
        self.assertEqual(self.original.read_bytes(), b'old app fixture')

    def test_desktop_api_configures_checks_and_stages_complete_assets(self):
        release = {**self.release, 'tag_name': self.tag}
        opener = build_opener(ProxyHandler({}))
        with desktop_runtime(self.data, self.updater) as (url, _):
            with opener.open(url + 'api/state', timeout=5) as response:
                session = json.load(response)
            self.assertEqual(session['version'], update.DESKTOP_VERSION)
            self.assertEqual(session['updatesMode'], 'desktop-full')

            def post(path, payload):
                request = Request(url + path, data=json.dumps(payload).encode(), headers={
                    'Content-Type': 'application/json', 'X-Slowly-Token': session['token'],
                })
                with opener.open(request, timeout=5) as response:
                    return json.load(response)

            self.assertTrue(post('api/config', {'auto': True})['auto'])
            with patch('launcher.read_remote', return_value=json.dumps([release]).encode()):
                checked = post('api/check', {})
                self.assertTrue(checked['available'])
                self.assertEqual(checked['latestVersion'], self.version)
            with patch('launcher.open_remote', side_effect=self.open):
                self.assertEqual(post('api/desktop-install', {'version': self.version}),
                                 {'prepared': True, 'version': self.version})
            self.assertEqual(self.original.read_bytes(), b'old app fixture')
        self.assertTrue(update.DesktopUpdater(self.data, self.original).auto)

    def test_install_and_failed_start_rollback_preserve_data(self):
        for healthy in (True, False):
            with self.subTest(healthy=healthy):
                self.original.write_bytes(b'old app fixture')
                self.updater.staged = None
                stage = self.prepare()
                self.authorize(stage)
                snapshot = self.profile_snapshot()
                process = Mock(**{'poll.return_value': 1})

                def spawn(args, **kwargs):
                    if '--desktop-update-ready' in args and not healthy:
                        (self.data / 'data/health.json').write_bytes(b'mutated by failed new version')
                        (self.data / 'config.local.json').write_bytes(b'new data from failed version')
                    return process

                with patch('desktop_update.wait_for_parent'), \
                     patch('desktop_update.subprocess.Popen', side_effect=spawn) as start, \
                     patch('desktop_update.await_ready', return_value=healthy):
                    result = update.run_worker(stage / update.HELPER, stage, self.parent, keys=self.keys)
                self.assertEqual(result, 0 if healthy else 1)
                self.assertEqual(self.original.read_bytes(), self.payload if healthy else b'old app fixture')
                self.assertEqual(self.profile_snapshot(), snapshot)
                self.assertFalse((self.data / 'config.local.json').exists())
                terminal = self.updater.result()
                self.assertEqual(terminal['status'], 'installed' if healthy else 'rolled-back')
                backup = Path(terminal['backup'])
                for name, expected in snapshot.items():
                    self.assertEqual((backup / 'files' / name).read_bytes(), expected)
                    self.assertEqual(update.read_json(backup / update.MANIFEST)[name], hashlib.sha256(expected).hexdigest())
                if not healthy:
                    self.assertEqual((backup / 'failed-version/config.local.json').read_bytes(),
                                     b'new data from failed version')
                self.assertFalse((self.data / update.PENDING).exists())
                self.assertEqual(start.call_count, 1 if healthy else 2)
                for call in start.call_args_list:
                    self.assertEqual(call.args[0][:3], [str(self.original), '--data-dir', str(self.data)])

    def test_windows_process_signals_health_or_leaves_old_exe_on_disk(self):
        powershell = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
        source = '''using System; using System.IO; using System.Threading;
class Fixture {
  public static int Main(string[] args) {
    int index = Array.IndexOf(args, "--desktop-update-ready");
    if (index >= 0 && HEALTHY) {
      File.WriteAllText(args[index + 1], "9.8.7");
      Thread.Sleep(1000);
    }
    return HEALTHY ? 0 : 1;
  }
}'''
        script = "$ErrorActionPreference='Stop'; Add-Type -TypeDefinition $env:SLOWLY_QA_SOURCE " \
                 "-OutputAssembly $env:SLOWLY_QA_EXE -OutputType WindowsApplication"

        def compile_fixture(healthy, target):
            subprocess.run([str(powershell), '-NoProfile', '-NonInteractive', '-Command', script],
                           env={**os.environ, 'SLOWLY_QA_SOURCE': source.replace('HEALTHY', str(healthy).lower()),
                                'SLOWLY_QA_EXE': str(target)}, capture_output=True, check=True, timeout=20)
            return target.read_bytes()

        old = compile_fixture(True, self.original)
        original_spawn = subprocess.Popen
        processes = []

        def track(*args, **kwargs):
            process = original_spawn(*args, **kwargs)
            processes.append(process)
            return process

        for healthy in (True, False):
            with self.subTest(healthy=healthy):
                self.original.write_bytes(old)
                self.payload = compile_fixture(healthy, self.install.parent / f'fixture-{healthy}.exe')
                self.keys, self.signature = self.sign(self.payload)
                self.updater = update.DesktopUpdater(self.data, self.original, keys=self.keys)
                self.release = {'assets': [asset(self.version, update.EXE_NAME, self.payload),
                                           asset(self.version, update.SIGNATURE_NAME, self.signature)]}
                stage = self.prepare()
                self.authorize(stage)
                snapshot = self.profile_snapshot()
                with patch('desktop_update.wait_for_parent'), patch('desktop_update.subprocess.Popen', side_effect=track):
                    result = update.run_worker(stage / update.HELPER, stage, self.parent, keys=self.keys)
                for process in processes:
                    process.wait(timeout=10)
                processes.clear()
                self.assertEqual(result, 0 if healthy else 1)
                self.assertEqual(self.original.read_bytes(), self.payload if healthy else old)
                self.assertEqual(self.profile_snapshot(), snapshot)


if __name__ == '__main__':
    unittest.main()
