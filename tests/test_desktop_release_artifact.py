import hashlib
import json
from pathlib import Path
import struct
import tempfile
import unittest

from tools.desktop_release_artifact import read_artifact


class FakeArchive:
    def __init__(self, version, keys):
        self.entries = {
            'desktop-build.json': json.dumps({'version': version}).encode(),
            'desktop_release_keys.json': json.dumps({'schema': 1, 'keys': keys}).encode(),
        }
        self.toc = {name: (0, len(data), len(data), 0, 'x') for name, data in self.entries.items()}

    def extract(self, name):
        return self.entries[name]


class ReleaseArtifactTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.exe = Path(temp.name) / 'SlowlyHealth.exe'
        self.pe = bytearray(256)
        self.pe[:2] = b'MZ'
        struct.pack_into('<I', self.pe, 60, 128)
        self.pe[128:132] = b'PE\0\0'
        struct.pack_into('<HH', self.pe, 132, 0x8664, 2)
        struct.pack_into('<H', self.pe, 150, 2)
        self.exe.write_bytes(self.pe)
        self.keys = [{'exponent': '010001', 'modulus': 'b1' * 256}]

    def read(self, archive, version='2.4.1', **kwargs):
        return read_artifact(self.exe, version, archive_loader=lambda _: archive, **kwargs)

    def test_checks_version_and_returns_digest_for_exact_packaged_bytes(self):
        result = self.read(FakeArchive('2.4.1', self.keys))
        self.assertEqual(result['digest'], hashlib.sha256(self.pe).hexdigest())
        self.assertEqual(result['keys'], self.keys)
        with self.assertRaisesRegex(ValueError, '版本与发布版本不一致'):
            self.read(FakeArchive('2.4.2', self.keys))

    def test_rejects_absent_or_malformed_embedded_trust(self):
        with self.assertRaisesRegex(ValueError, '内嵌任何桌面发布公钥'):
            self.read(FakeArchive('2.4.1', []))
        with self.assertRaisesRegex(ValueError, '参数无效'):
            self.read(FakeArchive('2.4.1', [{'exponent': '010001', 'modulus': 'bad'}]))

    def test_rejects_fake_exe_before_inspecting_metadata(self):
        self.exe.write_bytes(b'MZ but not a real exe')
        with self.assertRaisesRegex(ValueError, '不是 Windows PE EXE'):
            self.read(FakeArchive('2.4.1', self.keys))

    def test_production_requires_exact_trust_and_rejects_fixture_hook(self):
        public_keys = self.exe.with_suffix('.json')
        public_keys.write_text(json.dumps({'schema': 1, 'keys': self.keys}), encoding='utf-8')
        archive = FakeArchive('2.4.1', self.keys)
        self.assertEqual(self.read(archive, production_public_keys=public_keys)['keys'], self.keys)

        archive.toc['p02_fixture_hook'] = (0, 100, 100, 0, 's')
        self.assertEqual(self.read(archive)['keys'], self.keys)
        with self.assertRaisesRegex(ValueError, 'P02 本地验收入口'):
            self.read(archive, production_public_keys=public_keys)

        archive = FakeArchive('2.4.1', self.keys + [{'exponent': '010001', 'modulus': 'bf' * 256}])
        with self.assertRaisesRegex(ValueError, '与当前正式发布配置不一致'):
            self.read(archive, production_public_keys=public_keys)
