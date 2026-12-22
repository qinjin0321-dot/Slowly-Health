"""Desktop data management through the existing protected local session."""

from datetime import date
import logging
import math
import secrets
import threading
import time
from typing import NamedTuple

from data_backup import DataBackups
from data_store import DatabaseStore, StorageError, decode_legacy, summarize_record
import daily_plan
import health_profile
import mood_journal


def record_stats(record):
    data = record.get('data') or {}
    summary = summarize_record(record)
    rests = 0
    for day in data.get('days', {}).values():
        try:
            rest = float(day.get('breaks', 0))
        except (TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(rest) and rest > 0:
            rests += int(rest)
    return {'days': summary['recordDays'], 'habits': len(data.get('habits', [])), 'checkIns': summary['habitCheckIns'],
            'bodyRecords': summary['healthRecords'], 'rests': rests}


class RestorePreview(NamedTuple):
    identifier: str
    token: str
    source: object
    baseline: dict
    expires: float


class DataManagement:
    def __init__(self, state, profile):
        self.state = state
        self.store = DatabaseStore(profile, state.data)
        self.backups = DataBackups(profile, self.store)
        self.preview = None
        self.stop_signal = threading.Event()
        self.worker = None
        self.backup_warning = None

    def start(self):
        self.worker = threading.Thread(target=self._run_backups, name='slowly-backup', daemon=True)
        self.worker.start()

    def stop(self):
        self.stop_signal.set()
        if self.worker is not None:
            self.worker.join()

    def _run_backups(self):
        while not self.stop_signal.is_set():
            with self.state.lock:
                if not self.state.update_pending and self.state.record.get('data') is not None:
                    try:
                        self.backups.run_due()
                    except (OSError, ValueError) as error:
                        self.backup_warning = '自动备份暂未完成。请检查数据目录的可用空间或尝试手动备份。'
                        logging.warning('Automatic backup failed (%s)', type(error).__name__)
                    else:
                        self.backup_warning = None
            self.stop_signal.wait(600)

    def save(self, record, *, importing=False):
        if importing:
            self.backups.create('before-import')
        try:
            return self.store.save(record, expected_revision=self.state.record['revision'],
                                   expected_record=self.state.record)
        except StorageError as error:
            try:
                persisted = self.store.load()
            except StorageError:
                raise error from None
            if persisted == record:
                return persisted
            raise

    def info(self):
        summary = self.store.summary()
        history = self.backups.history()
        migration = summary.get('migration')
        if migration and migration.get('status') == 'migrated':
            migration = {
                'message': '已保留原始 JSON 数据副本。',
                'unknownFields': migration.get('unknownFields', 0),
            }
        else:
            migration = None
        return {'storage': 'SQLite', 'schemaVersion': summary['schemaVersion'], 'bytes': summary['sizeBytes'],
                'stats': record_stats(self.state.record), 'automatic': self.backups.settings(),
                'backups': history, 'latestBackup': history[0] if history else None,
                'migration': migration, 'backupWarning': self.backup_warning}

    def operation(self, action, payload):
        actions = {'info': self.info, 'check': self.check, 'export': self.export,
                   'config': lambda: self.configure(payload), 'backup': self.manual_backup,
                   'restore-preview': lambda: self.preview_restore(payload.get('id')),
                   'import-preview': lambda: self.preview_import(payload.get('json')),
                   'restore': lambda: self.restore(payload.get('id'), payload.get('token'))}
        operation = actions.get(action)
        if operation is not None:
            with self.state.lock:
                return operation()
        return None

    def check(self):
        self.store.check_integrity()
        return {'ok': True, 'message': 'SQLite 数据和记录完整性检查通过。'}

    def export(self):
        return {'filename': f'慢一点_完整记录_{date.today().isoformat()}.json', 'record': self.state.record}

    def configure(self, payload):
        self.state.require_writable()
        self.backups.configure(payload.get('enabled'), payload.get('intervalDays'))
        return self.info()

    def manual_backup(self):
        self.state.require_writable()
        self.backups.create('manual')
        self.backup_warning = None
        return self.info()

    def preview_restore(self, identifier):
        self.state.require_writable()
        self.preview = None
        metadata, digest, record = self.backups.preview(identifier)
        return self._set_preview(metadata, digest, record)

    def preview_import(self, text):
        self.state.require_writable()
        self.preview = None
        if not isinstance(text, str) or not text.strip():
            raise ValueError('请选择有效的完整 JSON 文件。')
        try:
            record = decode_legacy(text.encode('utf-8'))
        except UnicodeError:
            raise ValueError('文件含无法读取的文本。') from None
        data = record['data']
        if (data is not None and not {'days', 'settings', 'habits'} <= data.keys()
                and not {mood_journal.KEY, health_profile.KEY, daily_plan.KEY}.intersection(data)):
            raise ValueError('请选用「完整导出 JSON」生成的文件。')
        return self._set_preview({'id': 'portable-json', 'reason': 'portable', 'format': 'json'}, record, record)

    def _set_preview(self, metadata, source, record):
        self.state.timer.prepare_data_restore(record)
        token = secrets.token_urlsafe(24)
        self.preview = RestorePreview(metadata['id'], token, source, self.state.record, time.monotonic() + 300)
        message = '恢复会替换当前记录。应用会先备份当前数据并暂停计时。'
        if mood_journal.KEY in (record['data'] or {}):
            message += ' 所选备份包含心情日记，也会恢复其中的日记。'
        elif mood_journal.KEY in (self.state.record['data'] or {}):
            message += ' 所选备份没有心情日记，现有日记会保留。'
        if health_profile.KEY in (record['data'] or {}):
            message += ' 所选备份包含自定义健康档案，也会恢复其中的指标和记录。'
        elif health_profile.KEY in (self.state.record['data'] or {}):
            message += ' 所选备份没有自定义健康档案，现有指标和记录会保留。'
        if daily_plan.KEY in (record['data'] or {}):
            message += ' 所选备份包含日程，也会恢复其中的日程和规划设置。'
        elif daily_plan.KEY in (self.state.record['data'] or {}):
            message += ' 所选备份没有日程，现有日程和规划设置会保留。'
        return {**metadata, 'token': token, 'stats': record_stats(record), 'message': message}

    def restore(self, identifier, token):
        self.state.require_writable()
        if self.state.timer_snapshot()['running']:
            raise ValueError('计时正在运行，请暂停后再恢复备份。')
        expected, self.preview = self.preview, None
        if (expected is None or identifier != expected.identifier or not isinstance(token, str)
                or not secrets.compare_digest(token.encode('utf-8', 'replace'), expected.token.encode('ascii'))
                or self.state.record != expected.baseline or time.monotonic() > expected.expires):
            raise ValueError('数据已有更改或预检已过期，请重新预检备份。')
        if identifier == 'portable-json':
            record = expected.source
        else:
            _, _, record = self.backups.preview(identifier, expected_digest=expected.source)
        data = mood_journal.preserve_existing(record['data'], self.state.record['data'])
        data = mood_journal.invalidate_draft_tokens(data)
        data = health_profile.preserve_existing(data, self.state.record['data'])
        data = health_profile.refresh_restore_versions(data, self.state.record['data'])
        data = daily_plan.preserve_existing(data, self.state.record['data'])
        data = daily_plan.refresh_restore_versions(data, self.state.record['data'])
        restored = dict(record, data=data, revision=self.state.record['revision'] + 1,
                        timer=self.state.timer.prepare_data_restore(record))
        self.backups.create('before-restore')
        self.state.persist_record(restored)
        self.state.timer.automatic_writes.clear()
        self.state.mood_only_revisions.clear()
        self.state.health_only_revisions.clear()
        self.state.plan_only_revisions.clear()
        return {'ok': True, 'message': '已恢复选定备份。恢复前的当前记录已另行备份。'}
