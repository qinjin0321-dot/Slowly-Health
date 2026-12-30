import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from desktop_build import read_keys
from desktop_update import EXE_NAME, RELEASES, SETUP_NAME, SIGNATURE_NAME
from desktop_update_manifest import read_desktop_manifest


ROOT = Path(__file__).resolve().parents[1]
PWSH = shutil.which('pwsh')
SIGN_FIXTURE = r'''
$ErrorActionPreference = 'Stop'
$key = [System.Security.Cryptography.RSA]::Create(2048)
try {
    . ./tools/DesktopSigning.Common.ps1
    @{schema = 1; keys = @((ConvertTo-DesktopPublicKey $key))} |
        ConvertTo-Json -Depth 4 | Set-Content -LiteralPath "$env:SLOWLY_INDEX_FIXTURE/keys.json" -Encoding utf8
    $env:DESKTOP_SIGNING_KEY_PEM = $key.ExportPkcs8PrivateKeyPem()
    & ./tools/Publish-DesktopUpdateIndex.ps1 -Tag 'desktop-v2.7.2' `
        -ArtifactDirectory $env:SLOWLY_INDEX_FIXTURE -ReleaseJson "$env:SLOWLY_INDEX_FIXTURE/release.json" `
        -OutputFile "$env:SLOWLY_INDEX_FIXTURE/latest-desktop.json" `
        -PublicKeys "$env:SLOWLY_INDEX_FIXTURE/keys.json" -Python $env:SLOWLY_INDEX_FIXTURE_PYTHON
} finally {
    Remove-Item Env:DESKTOP_SIGNING_KEY_PEM -ErrorAction SilentlyContinue
    $key.Dispose()
}
'''


@unittest.skipUnless(os.name == 'nt' and PWSH, 'Windows desktop workflow needs PowerShell 7')
class DesktopIndexWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.folder = Path(self.directory.name)
        tag = 'desktop-v2.7.2'
        self.release = {'tag_name': tag, 'body': '- 改进检查更新', 'draft': False, 'prerelease': False,
                        'published_at': '2025-01-02T03:04:05Z', 'html_url': f'{RELEASES}/tag/{tag}', 'assets': []}
        for name in (EXE_NAME, SIGNATURE_NAME, SETUP_NAME):
            content = b'isolated-test ' + name.encode()
            (self.folder / name).write_bytes(content)
            self.release['assets'].append({'name': name, 'state': 'uploaded', 'size': len(content),
                                           'digest': 'sha256:' + hashlib.sha256(content).hexdigest(),
                                           'browser_download_url': f'{RELEASES}/download/{tag}/{name}'})

    def build_index(self):
        (self.folder / 'release.json').write_text(json.dumps(self.release, ensure_ascii=False), encoding='utf-8')
        env = dict(os.environ, SLOWLY_INDEX_FIXTURE=str(self.folder), SLOWLY_INDEX_FIXTURE_PYTHON=sys.executable)
        return subprocess.run([PWSH, '-NoProfile', '-NonInteractive', '-Command', SIGN_FIXTURE], cwd=ROOT, env=env,
                              check=False, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=45)

    def test_windows_publisher_output_passes_the_client_pinned_verifier(self):
        result = self.build_index()
        self.assertEqual(result.returncode, 0, result.stderr)
        raw = (self.folder / 'latest-desktop.json').read_bytes()
        keys = read_keys(self.folder / 'keys.json')
        release, tag, version = read_desktop_manifest(raw, keys)
        self.assertEqual((tag, version), ('desktop-v2.7.2', '2.7.2'))
        self.assertEqual(release['body'], self.release['body'])
        self.assertEqual(release['published_at'], self.release['published_at'])
        self.assertEqual(release['assets'], self.release['assets'])

    def test_index_is_not_created_for_an_unpublished_or_modified_release(self):
        for stage in ('draft', 'prerelease', 'mismatched attachment'):
            with self.subTest(stage=stage):
                self.release['draft'] = stage == 'draft'
                self.release['prerelease'] = stage == 'prerelease'
                if stage == 'mismatched attachment':
                    (self.folder / EXE_NAME).write_bytes(b'modified after release')
                result = self.build_index()
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertFalse((self.folder / 'latest-desktop.json').exists())
