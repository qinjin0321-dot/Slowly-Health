"""Immutable version and update trust anchor for a bundled desktop build."""

import json
from pathlib import Path
import re
import sys


SOURCE_VERSION = '2.7.1'
VERSION_PATTERN = re.compile(r'(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}\Z')
HEX = re.compile(r'(?:[0-9a-f]{2})+\Z')
ROOT = Path(__file__).resolve().parent


def read_version(path):
    value = json.loads(path.read_text('utf-8'))
    if not isinstance(value, dict) or not isinstance(value.get('version'), str) or not VERSION_PATTERN.fullmatch(value['version']):
        raise ValueError('桌面构建版本无效')
    return value['version']


def read_keys(path):
    if not path.is_file():
        return ()
    data = json.loads(path.read_text('utf-8'))
    if not isinstance(data, dict) or data.get('schema') != 1 or not isinstance(data.get('keys'), list):
        raise ValueError('桌面发布公钥配置无效')
    keys = []
    for key in data['keys']:
        if not isinstance(key, dict):
            raise ValueError('桌面发布公钥配置无效')
        exponent, modulus = key.get('exponent'), key.get('modulus')
        if (not isinstance(exponent, str) or not isinstance(modulus, str)
                or not 2 <= len(exponent) <= 8 or not 512 <= len(modulus) <= 2048
                or not HEX.fullmatch(exponent) or not HEX.fullmatch(modulus)
                or int(exponent, 16) < 3 or int(exponent, 16) % 2 == 0
                or int(modulus[0], 16) < 8 or int(modulus[-2:], 16) % 2 == 0):
            raise ValueError('桌面发布 RSA 公钥无效')
        keys.append((exponent, modulus))
    return tuple(keys)


DESKTOP_VERSION = read_version(ROOT / 'desktop-build.json') if getattr(sys, 'frozen', False) else SOURCE_VERSION
TRUSTED_RELEASE_KEYS = read_keys(ROOT / 'desktop_release_keys.json')
