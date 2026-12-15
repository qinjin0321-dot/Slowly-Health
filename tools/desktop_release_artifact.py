"""Read public release metadata from a packaged Windows desktop EXE."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import struct


VERSION = re.compile(r'(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}\Z')
MAX_BYTES = 256 * 1024 * 1024


def verify_pe(executable):
    with executable.open('rb') as stream:
        header = stream.read(64)
        if len(header) < 64 or header[:2] != b'MZ':
            raise ValueError('候选文件不是 Windows PE EXE')
        offset = struct.unpack_from('<I', header, 60)[0]
        if offset < 64 or offset > executable.stat().st_size - 24:
            raise ValueError('Windows EXE 文件头损坏')
        stream.seek(offset)
        pe = stream.read(24)
        if pe[:4] != b'PE\0\0':
            raise ValueError('Windows EXE 签名标记无效')
        machine, sections = struct.unpack_from('<HH', pe, 4)
        attributes = struct.unpack_from('<H', pe, 22)[0]
        if machine not in (0x014C, 0x8664, 0xAA64) or not sections or not attributes & 2 or attributes & 0x2000:
            raise ValueError('候选文件不是受支持的 Windows 应用程序 EXE')


def load_archive(executable):
    from PyInstaller.archive.readers import CArchiveReader

    return CArchiveReader(str(executable))


def key_pairs(document):
    if not isinstance(document, dict) or document.get('schema') != 1 or not isinstance(document.get('keys'), list):
        raise ValueError('桌面发布公钥配置不正确')
    pairs = []
    for entry in document['keys']:
        if not isinstance(entry, dict) or set(entry) != {'exponent', 'modulus'}:
            raise ValueError('桌面发布公钥字段不正确')
        exponent, modulus = (entry[field] for field in ('exponent', 'modulus'))
        if (not isinstance(exponent, str) or re.fullmatch(r'(?:[0-9a-f]{2}){1,8}', exponent) is None
                or not isinstance(modulus, str) or re.fullmatch(r'(?:[0-9a-f]{2}){256,512}', modulus) is None):
            raise ValueError('桌面发布公钥参数无效')
        pairs.append({'exponent': exponent, 'modulus': modulus})
    return pairs


def read_artifact(executable, version, *, production_public_keys=None, archive_loader=load_archive):
    if not VERSION.fullmatch(version):
        raise ValueError('桌面版本应为三个点分隔的非负整数')
    executable = Path(executable).resolve(strict=True)
    size = executable.stat().st_size
    if executable.name != 'SlowlyHealth.exe' or not 0 < size <= MAX_BYTES:
        raise ValueError('候选文件名须为 SlowlyHealth.exe，且大小不能超过 256 MiB')
    verify_pe(executable)
    archive = archive_loader(executable)
    for name in ('desktop-build.json', 'desktop_release_keys.json'):
        if name not in archive.toc or not 0 < archive.toc[name][2] <= 16384:
            raise ValueError(f'候选 EXE 缺少有效的 {name}')
    built = json.loads(archive.extract('desktop-build.json'))
    if not isinstance(built, dict) or built.get('version') != version:
        raise ValueError('EXE 内嵌版本与发布版本不一致')
    keys = key_pairs(json.loads(archive.extract('desktop_release_keys.json')))
    if not keys:
        raise ValueError('候选 EXE 未内嵌任何桌面发布公钥')
    if production_public_keys is not None:
        if any(Path(name).stem.casefold() == 'p02_fixture_hook' for name in archive.toc):
            raise ValueError('正式候选 EXE 包含 P02 本地验收入口')
        expected_keys = key_pairs(json.loads(Path(production_public_keys).read_text('utf-8')))
        if keys != expected_keys:
            raise ValueError('候选 EXE 的公钥与当前正式发布配置不一致')
    digest = hashlib.sha256()
    with executable.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return {'version': version, 'size': size, 'digest': digest.hexdigest(), 'keys': keys}


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('executable', type=Path)
    parser.add_argument('version')
    parser.add_argument('--production-public-keys', type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(read_artifact(args.executable, args.version, production_public_keys=args.production_public_keys)))
    except Exception as error:
        parser.exit(1, f'{error}\n')
