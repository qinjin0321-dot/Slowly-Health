"""Verified desktop profile backups and the automatic retention policy."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import threading
from uuid import uuid4

from desktop_update import MANIFEST, SHA256, STAGE_PREFIX, atomic_copy, fingerprint, protected_path, read_json, write_json


AUTO_KEEP = 14
DEFAULT_SETTINGS = {'enabled': True, 'intervalDays': 1}
LOCAL_ID = re.compile(r'[a-f0-9]{32}\Z')
MIGRATION_NAME = re.compile(r'health-([a-f0-9]{64})\.json\Z')
LEGACY_NAME = re.compile(r'\d{8}-\d{6}-\d{6}-(?:daily|import|before-update|before-rollback)\.json\Z')
UPDATE_NAME = re.compile(re.escape(STAGE_PREFIX) + r'[a-zA-Z0-9_-]{1,80}\Z')
LOCAL_REASONS = ('auto', 'manual', 'before-restore', 'before-import')
SNAPSHOT = 'health.sqlite3'
METADATA = 'backup.json'


def utc_now():
    return datetime.now(timezone.utc)


def timestamp(value):
    return value.astimezone(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')


def file_time(path):
    return timestamp(datetime.fromtimestamp(path.stat().st_mtime, timezone.utc))


@dataclass(frozen=True)
class BackupEntry:
    id: str
    created_at: str
    reason: str
    format: str
    path: Path
    digest: str = None

    def metadata(self):
        return {'id': self.id, 'createdAt': self.created_at, 'reason': self.reason,
                'bytes': self.path.stat().st_size, 'format': self.format}


class DataBackups:
    def __init__(self, profile_dir, store):
        self.profile = Path(profile_dir).resolve()
        self.store = store
        self.lock = threading.RLock()

    def settings(self):
        path = protected_path(self.profile, 'data-backup.json')
        if not path.exists():
            return DEFAULT_SETTINGS.copy()
        try:
            settings = read_json(path)
            return self._validated_settings(settings.get('enabled'), settings.get('intervalDays'))
        except (OSError, ValueError):
            # Backups remain on by default if the device preference is unreadable.
            return DEFAULT_SETTINGS.copy()

    @staticmethod
    def _validated_settings(enabled, interval_days):
        if type(enabled) is not bool or type(interval_days) is not int or not 1 <= interval_days <= 30:
            raise ValueError('请选择是否启用自动备份，并输入 1 到 30 天的间隔。')
        return {'enabled': enabled, 'intervalDays': interval_days}

    def configure(self, enabled, interval_days):
        settings = self._validated_settings(enabled, interval_days)
        with self.lock:
            write_json(protected_path(self.profile, 'data-backup.json'), settings)
        return settings

    def create(self, reason='manual'):
        if reason not in LOCAL_REASONS:
            raise ValueError('备份用途无效。')
        with self.lock:
            directory = protected_path(self.profile, 'backup/database')
            directory.mkdir(parents=True, exist_ok=True)
            identifier = uuid4().hex
            created_at = timestamp(utc_now())
            target = protected_path(directory, identifier)
            with TemporaryDirectory(prefix='.preparing-', dir=directory) as temporary:
                staging = Path(temporary)
                self.store.backup_to(staging / SNAPSHOT)
                digest = fingerprint(staging / SNAPSHOT)
                write_json(staging / METADATA, {'createdAt': created_at, 'reason': reason, 'sha256': digest})
                staging.replace(target)
            entry = BackupEntry('local-' + identifier, created_at, reason, 'sqlite', target / SNAPSHOT, digest)
            if reason == 'auto':
                self._prune_automatic()
            return entry.metadata()

    def history(self):
        with self.lock:
            rows = []
            for entry in self._entries():
                try:
                    rows.append(entry.metadata())
                except OSError:
                    continue
            return rows

    def preview(self, backup_id, *, expected_digest=None):
        with self.lock:
            entry, digest, record = self._verified(backup_id, expected_digest)
            return entry.metadata(), digest, record

    def restore_snapshot_into(self, backup_id, expected_digest, target_store):
        """Populate a freshly staged profile, preserving full SQLite metadata."""
        from data_store import copy_database

        with self.lock:
            entry, digest, record = self._verified(backup_id, expected_digest)
            if target_store.database_path.exists() or target_store.legacy_path.exists():
                raise ValueError('恢复副本的档案目标必须为空。')
            if entry.format == 'sqlite':
                copy_database(entry.path, target_store.database_path)
            else:
                atomic_copy(entry.path, target_store.legacy_path)
            if fingerprint(entry.path) != digest or target_store.load() != record:
                raise ValueError('恢复副本与所选备份不一致。')
            return entry.metadata(), record

    def _verified(self, backup_id, expected_digest):
        if type(backup_id) is not str or len(backup_id) > 150:
            raise ValueError('备份编号无效。')
        entry = next((item for item in self._entries() if item.id == backup_id), None)
        if entry is None:
            raise ValueError('未找到所选备份，请刷新备份历史。')
        digest = fingerprint(entry.path)
        if (entry.digest is not None and digest != entry.digest or
                expected_digest is not None and digest != expected_digest):
            raise ValueError('备份内容校验失败，请重新选择备份。')
        if entry.format == 'sqlite':
            record = self.store.read_backup(entry.path)
        else:
            record = self.store.read_legacy_backup(entry.path)
        if fingerprint(entry.path) != digest:
            raise ValueError('备份读取期间已修改，请重新选择备份。')
        return entry, digest, record

    def run_due(self):
        with self.lock:
            settings = self.settings()
            if not settings['enabled'] or self.store.load()['data'] is None:
                return None
            entries = self._entries()
            if entries:
                latest = datetime.fromisoformat(entries[0].created_at.replace('Z', '+00:00'))
                if utc_now() - latest < timedelta(days=settings['intervalDays']):
                    return None
            return self.create('auto')

    def _entries(self):
        entries = list(self._local_entries())
        entries.extend(self._migration_entries())
        entries.extend(self._upgrade_entries())
        directory = protected_path(self.profile, 'backup')
        if directory.is_dir():
            for path in directory.iterdir():
                if not LEGACY_NAME.fullmatch(path.name):
                    continue
                try:
                    legacy = protected_path(directory, path.name)
                    if legacy.is_file():
                        entries.append(BackupEntry('legacy-' + path.name, file_time(legacy), 'legacy', 'json', legacy))
                except (OSError, ValueError):
                    continue
        return sorted(entries, key=lambda entry: (entry.created_at, entry.id), reverse=True)

    def _local_entries(self):
        directory = protected_path(self.profile, 'backup/database')
        if not directory.is_dir():
            return
        for item in directory.iterdir():
            if not LOCAL_ID.fullmatch(item.name):
                continue
            try:
                source = protected_path(directory, f'{item.name}/{SNAPSHOT}')
                manifest = protected_path(directory, f'{item.name}/{METADATA}')
                data = read_json(manifest)
                digest, reason, created_at = data['sha256'], data['reason'], data['createdAt']
                if not isinstance(digest, str) or not SHA256.fullmatch(digest) or reason not in LOCAL_REASONS:
                    continue
                if not isinstance(created_at, str) or not created_at.endswith('Z') or not source.is_file():
                    continue
                when = datetime.fromisoformat(created_at.removesuffix('Z') + '+00:00')
                yield BackupEntry('local-' + item.name, timestamp(when), reason, 'sqlite', source, digest)
            except (OSError, ValueError, KeyError):
                continue

    def _migration_entries(self):
        directory = protected_path(self.profile, 'backup/migration')
        if not directory.is_dir():
            return
        for item in directory.iterdir():
            match = MIGRATION_NAME.fullmatch(item.name)
            if match is None:
                continue
            try:
                source = protected_path(directory, item.name)
                if source.is_file():
                    digest = match[1]
                    yield BackupEntry('migration-' + digest, file_time(source), 'migration', 'json', source, digest)
            except (OSError, ValueError):
                continue

    def _upgrade_entries(self):
        directory = protected_path(self.profile, 'backup/desktop-updates')
        if not directory.is_dir():
            return
        for item in directory.iterdir():
            if not UPDATE_NAME.fullmatch(item.name):
                continue
            try:
                manifest = protected_path(directory, f'{item.name}/{MANIFEST}')
                entries = read_json(manifest)
                for name, kind in ((f'data/{SNAPSHOT}', 'sqlite'), ('data/health.json', 'json')):
                    digest = entries.get(name)
                    if not isinstance(digest, str) or not SHA256.fullmatch(digest):
                        continue
                    source = protected_path(directory, f'{item.name}/files/{name}')
                    if source.is_file():
                        yield BackupEntry('upgrade-' + item.name[len(STAGE_PREFIX):], file_time(manifest),
                                          'upgrade', kind, source, digest)
                        break
            except (OSError, ValueError):
                continue

    def _prune_automatic(self):
        automatic = sorted((entry for entry in self._local_entries() if entry.reason == 'auto'),
                           key=lambda entry: (entry.created_at, entry.id), reverse=True)
        for entry in automatic[AUTO_KEEP:]:
            # Leave user additions and unverified files in place. Only remove
            # the two files generated by a prior automatic backup.
            directory = entry.path.parent
            try:
                metadata = protected_path(directory, METADATA)
                if {file.name for file in directory.iterdir()} != {SNAPSHOT, METADATA}:
                    continue
                if fingerprint(entry.path) != entry.digest:
                    continue
                entry.path.unlink()
                metadata.unlink()
                directory.rmdir()
            except (OSError, ValueError):
                continue
