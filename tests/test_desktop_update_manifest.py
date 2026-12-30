import base64
from datetime import datetime, timezone
import json
import unittest
from unittest.mock import patch

import desktop_update as update
from desktop_update_manifest import MANIFEST_PREFIX, MAX_MANIFEST_SIZE, read_desktop_manifest


class DesktopUpdateManifestTests(unittest.TestCase):
    version = '2.7.2'
    tag = 'desktop-v' + version
    checked_at = datetime(2026, 12, 22, 8, tzinfo=timezone.utc)
    publication = '2026-12-22T07:30:00Z'
    keys = ('test public key',)
    signature = b'synthetic detached signature'

    def index(self):
        names = (update.EXE_NAME, update.SIGNATURE_NAME, update.SETUP_NAME)
        return {
            'schema': 1, 'channel': 'windows-desktop', 'version': self.version,
            'publishedAt': self.publication, 'notes': '系统托盘及更新检查',
            'releaseUrl': f'{update.RELEASES}/tag/{self.tag}',
            'assets': [{'name': name, 'state': 'uploaded', 'digest': 'sha256:' + '1a' * 32,
                        'size': 384 if name == update.SIGNATURE_NAME else 12_000_000,
                        'browser_download_url': f'{update.RELEASES}/download/{self.tag}/{name}'}
                       for name in names],
        }

    def envelope(self, payload):
        return json.dumps({'payload': base64.b64encode(payload).decode('ascii'),
                           'signature': base64.b64encode(self.signature).decode('ascii')}).encode('ascii')

    def read_index(self, index):
        payload = json.dumps(index, ensure_ascii=False).encode('utf-8')
        return read_desktop_manifest(self.envelope(payload), self.keys, now=self.checked_at)

    def test_authenticates_exact_payload_and_reuses_the_existing_release_contract(self):
        index = self.index()
        payload = json.dumps(index, ensure_ascii=False).encode('utf-8')
        with patch('desktop_update_manifest.verify_signature', return_value=True) as verify:
            release, tag, version = read_desktop_manifest(self.envelope(payload), self.keys, now=self.checked_at)
        verify.assert_called_once_with(MANIFEST_PREFIX + payload, self.signature, self.keys)
        self.assertEqual((tag, version), (self.tag, self.version))
        self.assertEqual(release['body'], index['notes'])
        self.assertEqual(release['published_at'], self.publication)
        for asset in index['assets']:
            self.assertIsNotNone(update.exact_asset(release, tag, asset['name'], update.MAX_EXE_BYTES))

    def test_requires_a_trusted_signature_before_accepting_release_information(self):
        with patch('desktop_update_manifest.verify_signature', return_value=False):
            with self.assertRaisesRegex(ValueError, '签名'):
                self.read_index(self.index())

    def test_rejects_oversized_duplicate_or_unparseable_envelope_before_verification(self):
        invalid_envelopes = (b' ' * (MAX_MANIFEST_SIZE + 1),
                             b'{"payload":"AA==","payload":"AA==","signature":"AA=="}',
                             b'{"payload":"?","signature":"AA=="}', b'[' * 8192)
        with patch('desktop_update_manifest.verify_signature') as verify:
            for raw in invalid_envelopes:
                with self.subTest(raw=raw[:60]), self.assertRaises(ValueError):
                    read_desktop_manifest(raw, self.keys, now=self.checked_at)
        verify.assert_not_called()

    def test_rejects_duplicate_fields_inside_authenticated_payload(self):
        payload = (b'{"version":"2.7.2",' + json.dumps(self.index()).encode('utf-8')[1:])
        with patch('desktop_update_manifest.verify_signature', return_value=True):
            with self.assertRaisesRegex(ValueError, '重复字段'):
                read_desktop_manifest(self.envelope(payload), self.keys, now=self.checked_at)

    def test_rejects_incompatible_or_future_release_metadata(self):
        wrong_fields = {'schema': (True, 2), 'channel': ('webpage',), 'version': ('2.7.2-beta', '2.7.02'),
                        'publishedAt': ('2026-12-22T08:10:00Z', '2026-02-31T07:00:00Z'),
                        'releaseUrl': (f'{update.RELEASES}/latest',), 'notes': ('数' * 4001,)}
        with patch('desktop_update_manifest.verify_signature', return_value=True):
            for field, values in wrong_fields.items():
                for value in values:
                    with self.subTest(field=field, value=str(value)[:35]), self.assertRaises(ValueError):
                        self.read_index({**self.index(), field: value})

    def test_rejects_incomplete_wrong_version_or_untrusted_attachments(self):
        index = self.index()
        exe, signature, setup = index['assets']
        invalid_assets = (index['assets'][:2], [exe, exe, setup], [exe, {**signature, 'size': 1025}, setup],
                          [{**exe, 'state': 'new'}, signature, setup],
                          [{**exe, 'digest': 'sha256:invalid'}, signature, setup],
                          [{**exe, 'browser_download_url': f'{update.RELEASES}/download/desktop-v2.7.0/{update.EXE_NAME}'},
                           signature, setup],
                          [exe, signature, {**setup, 'browser_download_url': 'https://other.example/setup.exe'}])
        with patch('desktop_update_manifest.verify_signature', return_value=True):
            for assets in invalid_assets:
                with self.subTest(assets=assets), self.assertRaisesRegex(ValueError, '附件'):
                    self.read_index({**index, 'assets': assets})


if __name__ == '__main__':
    unittest.main()
