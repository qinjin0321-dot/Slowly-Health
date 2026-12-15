import base64
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from urllib.request import ProxyHandler, Request, build_opener

import desktop_update as update
from desktop import desktop_runtime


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
        'browser_download_url': f'{update.RELEASES}/download/v{version}/{name}',
    }


@unittest.skipUnless(sys.platform == 'win32', 'Windows RSA verification')
class FullDesktopUpdateTests(unittest.TestCase):
    version = '9.8.7'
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
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.install = Path(directory.name) / 'install'
        self.data = Path(directory.name) / 'profile'
        self.install.mkdir()
        self.data.mkdir()
        self.original = self.install / update.EXE_NAME
        self.original.write_bytes(b'old app fixture')
        for name in ('health.json', 'diary.json', 'preferences.json'):
            (self.data / name).write_bytes(b'personal test data stays unchanged: ' + name.encode('ascii'))
        self.updater = update.DesktopUpdater(self.data, self.original, keys=self.keys)
        self.release = {'assets': [asset(self.version, update.EXE_NAME, self.payload),
                                   asset(self.version, update.SIGNATURE_NAME, self.signature)],
                        'body': 'Synthetic release notes'}

    def open(self, url, mime):
        raw = self.signature if url.endswith('.sig') else self.payload
        return Response(raw, url)

    def prepare(self):
        self.assertTrue(self.updater.consider(self.release, 'v' + self.version, self.version)['available'])
        self.updater.prepare(self.version, self.open)
        return self.updater.staged

    def test_exact_official_assets_and_pinned_key_required(self):
        unconfigured = update.DesktopUpdater(self.data, self.original)
        self.assertFalse(unconfigured.consider(self.release, 'v' + self.version, self.version)['available'])
        self.release['assets'].append(self.release['assets'][0])
        self.assertFalse(self.updater.consider(self.release, 'v' + self.version, self.version)['available'])
        self.release['assets'].pop()
        self.release['assets'][0]['browser_download_url'] = 'https://example.invalid/SlowlyHealth.exe'
        self.assertFalse(self.updater.consider(self.release, 'v' + self.version, self.version)['available'])

    def test_valid_hash_without_valid_signature_is_rejected_before_exe_download(self):
        bad_signature = bytes([self.signature[0] ^ 1]) + self.signature[1:]
        self.release['assets'][1] = asset(self.version, update.SIGNATURE_NAME, bad_signature)
        self.updater.consider(self.release, 'v' + self.version, self.version)
        download = Mock(side_effect=lambda url, _mime: Response(bad_signature, url))
        with self.assertRaisesRegex(ValueError, '签名无效'):
            self.updater.prepare(self.version, download)
        download.assert_called_once()
        self.assertEqual(list(self.install.iterdir()), [self.original])
        self.assertEqual(self.original.read_bytes(), b'old app fixture')

    def test_worker_revalidates_signed_payload_against_tampering(self):
        stage = self.prepare()
        (stage / update.STAGED).write_bytes(b'X' * len(self.payload))
        with patch('desktop_update.subprocess.Popen') as start:
            result = update.run_worker(stage / update.HELPER, stage, 123, keys=self.keys)
        self.assertEqual(result, 1)
        start.assert_not_called()
        self.assertIn('完整性', (stage / 'result.txt').read_text(encoding='utf-8'))
        self.assertEqual(self.original.read_bytes(), b'old app fixture')

    def test_desktop_api_configures_checks_and_stages_complete_assets(self):
        release = {**self.release, 'tag_name': 'v' + self.version}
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
            with patch('launcher.read_remote', return_value=json.dumps(release).encode()):
                self.assertTrue(post('api/check', {})['available'])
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
                snapshot = {entry.name: entry.read_bytes() for entry in self.data.iterdir()}
                with patch('desktop_update.wait_for_parent'), patch('desktop_update.subprocess.Popen') as start, \
                     patch('desktop_update.await_ready', return_value=healthy):
                    start.return_value.poll.return_value = 1
                    result = update.run_worker(stage / update.HELPER, stage, 123, keys=self.keys)
                self.assertEqual(result, 0 if healthy else 1)
                self.assertEqual(self.original.read_bytes(), self.payload if healthy else b'old app fixture')
                self.assertEqual({entry.name: entry.read_bytes() for entry in self.data.iterdir()}, snapshot)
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
                snapshot = {entry.name: entry.read_bytes() for entry in self.data.iterdir()}
                with patch('desktop_update.wait_for_parent'), patch('desktop_update.subprocess.Popen', side_effect=track):
                    result = update.run_worker(stage / update.HELPER, stage, 123, keys=self.keys)
                for process in processes:
                    process.wait(timeout=10)
                processes.clear()
                self.assertEqual(result, 0 if healthy else 1)
                self.assertEqual(self.original.read_bytes(), self.payload if healthy else old)
                self.assertEqual({entry.name: entry.read_bytes() for entry in self.data.iterdir()}, snapshot)


if __name__ == '__main__':
    unittest.main()
