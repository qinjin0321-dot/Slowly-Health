"""Validate the signed static index for official Windows desktop releases."""

import base64
from datetime import datetime, timedelta, timezone
import json
import re

from desktop_update import (EXE_NAME, MAX_EXE_BYTES, OFFICIAL_REPO, RELEASES, SETUP_NAME,
                            SIGNATURE_NAME, TAG_PREFIX, exact_asset, verify_signature, version_parts)


MANIFEST_URL = f'https://raw.githubusercontent.com/{OFFICIAL_REPO}/desktop-updates/latest-desktop.json'
MAX_MANIFEST_SIZE = 32 * 1024
MANIFEST_PREFIX = b'SlowlyHealth desktop update index v1\n'
_MAX_PAYLOAD_SIZE = 16 * 1024
_MAX_SIGNATURE_SIZE = 1024
_MAX_NOTES_LENGTH = 4000
_FUTURE_ALLOWANCE = timedelta(minutes=5)
_UTC_SECONDS = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\Z')
_ENVELOPE_FIELDS = {'payload', 'signature'}
_PAYLOAD_FIELDS = {'schema', 'channel', 'version', 'publishedAt', 'notes', 'releaseUrl', 'assets'}
_ASSET_LIMITS = {EXE_NAME: MAX_EXE_BYTES, SIGNATURE_NAME: _MAX_SIGNATURE_SIZE, SETUP_NAME: MAX_EXE_BYTES}


def _unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('桌面更新清单包含重复字段。')
    return result


def _read_object(raw, fields):
    try:
        result = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_fields)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as error:
        raise ValueError('桌面更新清单格式不正确。') from error
    if not isinstance(result, dict) or result.keys() != fields:
        raise ValueError('桌面更新清单字段不完整或协议不受支持。')
    return result


def _decode_base64(value, max_size):
    if not isinstance(value, str):
        raise ValueError('桌面更新清单编码不正确。')
    try:
        decoded = base64.b64decode(value, validate=True)
    except ValueError as error:
        raise ValueError('桌面更新清单编码不正确。') from error
    if not 0 < len(decoded) <= max_size:
        raise ValueError('桌面更新清单超出大小限制。')
    return decoded


def _check_publication_time(value, now):
    try:
        if not isinstance(value, str) or not _UTC_SECONDS.fullmatch(value):
            raise ValueError
        published = datetime.strptime(value, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)
    except ValueError as error:
        raise ValueError('桌面更新清单的发布时间无效。') from error
    if published > now + _FUTURE_ALLOWANCE:
        raise ValueError('桌面更新清单的发布时间超前。')


def read_desktop_manifest(raw, keys, *, now=None):
    """Convert the authenticated index to the existing update discovery result."""
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_MANIFEST_SIZE:
        raise ValueError('桌面更新清单超出大小限制。')
    envelope = _read_object(raw, _ENVELOPE_FIELDS)
    payload = _decode_base64(envelope['payload'], _MAX_PAYLOAD_SIZE)
    signature = _decode_base64(envelope['signature'], _MAX_SIGNATURE_SIZE)
    if not verify_signature(MANIFEST_PREFIX + payload, signature, keys):
        raise ValueError('无法验证桌面更新清单的签名。')

    index = _read_object(payload, _PAYLOAD_FIELDS)
    if type(index['schema']) is not int or index['schema'] != 1 or index['channel'] != 'windows-desktop':
        raise ValueError('桌面更新清单的版本或渠道不受支持。')
    version = index['version']
    version_parts(version)
    tag = TAG_PREFIX + version
    if index['releaseUrl'] != f'{RELEASES}/tag/{tag}':
        raise ValueError('桌面更新清单的发布地址不正确。')
    _check_publication_time(index['publishedAt'], now if now is not None else datetime.now(timezone.utc))
    notes = index['notes']
    if not isinstance(notes, str) or len(notes) > _MAX_NOTES_LENGTH:
        raise ValueError('桌面更新清单的更新说明格式不正确。')
    notes.encode('utf-8')  # Reject escaped lone surrogates before using the notes in the UI or cache.

    if not isinstance(index['assets'], list) or len(index['assets']) != len(_ASSET_LIMITS):
        raise ValueError('桌面更新清单的附件不完整。')
    assets = []
    for name, max_size in _ASSET_LIMITS.items():
        asset = exact_asset(index, tag, name, max_size)
        if asset is None:
            raise ValueError('桌面更新清单的附件地址、大小或摘要不正确。')
        assets.append({'name': name, 'state': 'uploaded', 'size': asset.size,
                       'digest': 'sha256:' + asset.digest, 'browser_download_url': asset.url})

    return {'body': notes, 'assets': assets, 'published_at': index['publishedAt']}, tag, version
