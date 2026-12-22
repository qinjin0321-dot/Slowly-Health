"""Local desktop records, with a compatibility projection for the 2.4.1 reader."""

from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import os
import sqlite3
import tempfile
import time
from uuid import uuid4

import daily_plan
import health_profile
import mood_journal


SCHEMA_VERSION = 1
APPLICATION_ID = 0x534C5948
DATABASE_NAME = 'health.sqlite3'
HEALTH_FIELDS = frozenset({
    'dry', 'mouth', 'tight', 'sting', 'sleep', 'screen', 'drops', 'reaction', 'note', 'lids',
})
HABIT_FIELDS = frozenset({
    'id', 'n', 'desc', 'g', 'type', 'goal', 'u', 'freq', 'week', 'optional', 'archived', 'since',
})
TIMER_FIELDS = frozenset({
    'phase', 'remaining', 'deadline', 'seq', 'message', 'event', 'parkedRemaining', 'running',
})
TABLES = ('habits', 'record_days', 'habit_checkins', 'health_records', 'rest_records', 'settings')
DAILY_TABLES = ('habit_checkins', 'health_records', 'rest_records')
EMPTY = {'revision': 0, 'data': None}


class StorageError(ValueError):
    """A safe-to-display storage error with no personal record contents."""


def _utc_now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(',', ':'))


def _digest(record):
    return hashlib.sha256(_json(record).encode('utf-8')).hexdigest()


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise StorageError('JSON 含重复字段，无法安全读取。')
        result[key] = value
    return result


def _invalid_constant(_):
    raise StorageError('JSON 含无效数值，无法安全读取。')


def _validate(record):
    if not isinstance(record, dict) or type(record.get('revision')) is not int:
        raise StorageError('记录版本格式不正确。')
    if not 0 <= record['revision'] <= (1 << 63) - 1 or 'data' not in record:
        raise StorageError('记录版本或数据格式不正确。')
    data = record['data']
    if data is not None:
        if not isinstance(data, dict):
            raise StorageError('业务数据格式不正确。')
        for key in ('days', 'settings', 'care'):
            if key in data and not isinstance(data[key], dict):
                raise StorageError('历史记录或设置格式不正确。')
        if 'habits' in data and not isinstance(data['habits'], list):
            raise StorageError('习惯历史格式不正确。')
        if any(not isinstance(day, dict) for day in data.get('days', {}).values()):
            raise StorageError('每日历史记录格式不正确。')
        for key, check in ((mood_journal.KEY, mood_journal.validate_journal),
                           (health_profile.KEY, health_profile.validate_profile),
                           (daily_plan.KEY, daily_plan.validate_plan)):
            if key not in data:
                continue
            try:
                check(data[key])
            except ValueError as error:
                raise StorageError(str(error)) from None
    if record.get('timer') is not None and not isinstance(record['timer'], dict):
        raise StorageError('计时状态格式不正确。')
    try:
        _digest(record)
    except (TypeError, ValueError, UnicodeError, RecursionError):
        raise StorageError('记录中包含无法保存为 JSON 的值。') from None
    return record


def decode_legacy(raw: bytes):
    """Validate and load the JSON record envelope used by desktop backups."""
    try:
        record = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_object, parse_constant=_invalid_constant)
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        raise StorageError('历史 JSON 无法读取，请用备份恢复后重试。') from None
    return _validate(record)


def _write_atomic(path, raw):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.writing-', delete=False) as stream:
        candidate = Path(stream.name)
        try:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            candidate.replace(path)
        finally:
            stream.close()
            candidate.unlink(missing_ok=True)


def _legacy_bytes(record):
    return json.dumps(record, ensure_ascii=False, indent=2, allow_nan=False).encode('utf-8')


def _unknown_fields(record):
    data = record['data'] or {}
    known_day = HEALTH_FIELDS | {'values', 'habits', 'breaks', 'timedRestSeconds', 'warm', 'legacyWarm', 'legacyBreakCheck'}
    groups = {
        'envelope': len(set(record) - {'revision', 'data', 'timer'}),
        'profile': len(set(data) - {'days', 'habits', 'settings', 'care', mood_journal.KEY,
                                    health_profile.KEY, daily_plan.KEY}),
        'habits': sum(len(set(habit) - HABIT_FIELDS) for habit in data.get('habits', []) if isinstance(habit, dict)),
        'days': sum(len(set(day) - known_day) for day in data.get('days', {}).values()),
        'settings': len(set(data.get('settings', {})) - {'work', 'rest', 'sound'}),
        'care': len(set(data.get('care', {})) - {'appointment', 'internal'}),
        'timer': len(set(record.get('timer') or {}) - TIMER_FIELDS),
    }
    return {name: count for name, count in groups.items() if count}


def _recorded(value):
    return value is not None and value != '' and value != []


def _positive(value):
    try:
        return type(value) in (int, float, str, bool) and float(value) > 0
    except (ValueError, OverflowError):
        return False


def summarize_record(record):
    days = (record['data'] or {}).get('days', {})
    health = 0
    checkins = 0
    for day in days.values():
        if any(_recorded(day.get(field)) for field in HEALTH_FIELDS):
            health += 1
        values = day.get('values')
        counted = {key for key, value in values.items() if _positive(value)} if isinstance(values, dict) else set()
        if isinstance(day.get('habits'), list):
            counted.update(f'h{key}' for key in day['habits'] if type(key) is int and key >= 0)
        if _positive(day.get('breaks')) or day.get('legacyBreakCheck'):
            counted.add('h1')
        if day.get('warm') or day.get('legacyWarm'):
            counted.add('warm')
        checkins += len(counted)
    return {'recordDays': len(days), 'habitCheckIns': checkins, 'healthRecords': health}


def _split(record):
    """Store typed record groups without dropping fields the current UI does not use."""
    values = {table: [] for table in TABLES}
    data = record['data']
    sections = [name for name in ('habits', 'days', 'settings', 'care') if data is not None and name in data]
    profile = {key: value for key, value in data.items() if key not in sections} if data is not None else None
    if data is None:
        return profile, sections, values

    identities = {}
    for index, habit in enumerate(data.get('habits', [])):
        identifier = habit.get('id') if isinstance(habit, dict) else None
        natural = _json(['id', identifier]) if isinstance(identifier, str) and identifier else _json(['entry', habit])
        duplicate = identities.get(natural, 0)
        identities[natural] = duplicate + 1
        values['habits'].append((_json([natural, duplicate]), None, index, _json(habit)))

    for date, row in data.get('days', {}).items():
        extra = dict(row)
        health = {field: extra.pop(field) for field in HEALTH_FIELDS if field in extra}
        if health:
            values['health_records'].append((date, date, 0, _json(health)))
        if 'breaks' in extra:
            values['rest_records'].append((date, date, 0, _json(extra.pop('breaks'))))
        normalized = isinstance(extra.get('values'), dict)
        if normalized:
            for habit, value in extra.pop('values').items():
                values['habit_checkins'].append((_json([date, habit]), date, 0, _json(value)))
        values['record_days'].append((date, None, 0, _json({'values': normalized, 'extra': extra})))

    for group in ('settings', 'care'):
        for key, value in data.get(group, {}).items():
            values['settings'].append((_json([group, key]), None, 0, _json(value)))
    return profile, sections, values


def _meta(db):
    result = db.execute('SELECT * FROM profile WHERE singleton = 1').fetchone()
    if result is None:
        raise StorageError('本地数据库缺少档案信息，请从备份恢复。')
    return result


def _active(db, table):
    return db.execute(f'SELECT record_key, day, position, value FROM {table} WHERE deleted_at IS NULL ORDER BY position')


def _read(db):
    meta = _meta(db)
    record = json.loads(meta['envelope'])
    data = json.loads(meta['data_extra'])
    sections = json.loads(meta['sections'])
    if data is not None:
        if 'habits' in sections:
            data['habits'] = [json.loads(row['value']) for row in _active(db, 'habits')]
        if 'days' in sections:
            days = {}
            for row in _active(db, 'record_days'):
                payload = json.loads(row['value'])
                entry = payload['extra']
                if payload['values']:
                    entry['values'] = {}
                days[row['record_key']] = entry
            for row in _active(db, 'habit_checkins'):
                _, habit = json.loads(row['record_key'])
                days[row['day']]['values'][habit] = json.loads(row['value'])
            for row in _active(db, 'health_records'):
                days[row['day']].update(json.loads(row['value']))
            for row in _active(db, 'rest_records'):
                days[row['day']]['breaks'] = json.loads(row['value'])
            data['days'] = days
        for group in ('settings', 'care'):
            if group in sections:
                data[group] = {}
        for row in _active(db, 'settings'):
            group, key = json.loads(row['record_key'])
            data[group][key] = json.loads(row['value'])

    timer = db.execute('SELECT value FROM timer_state WHERE singleton = 1').fetchone()
    if timer is not None:
        record['timer'] = json.loads(timer['value'])
    record.update(revision=meta['revision'], data=data)
    if _digest(_validate(record)) != meta['record_digest']:
        raise StorageError('档案校验失败，请从完整备份恢复。')
    return record


def _sync(db, table, rows, now, source):
    current = {row['record_key']: (row['day'], row['position'], row['value']) for row in _active(db, table)}
    updated = [(key, day, position, value, str(uuid4()), now, now, source)
               for key, day, position, value in rows if current.get(key) != (day, position, value)]
    db.executemany(f'''
        INSERT INTO {table}(record_key, day, position, value, stable_id, created_at, modified_at, source)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(record_key) DO UPDATE SET
            day = excluded.day, position = excluded.position, value = excluded.value,
            modified_at = excluded.modified_at, deleted_at = NULL
    ''', updated)
    obsolete = current.keys() - {row[0] for row in rows}
    db.executemany(f'UPDATE {table} SET modified_at = ?, deleted_at = ? WHERE record_key = ?',
                   [(now, now, key) for key in obsolete])


def _schema(db):
    db.execute('''
        CREATE TABLE profile (
            singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
            revision INTEGER NOT NULL CHECK(revision >= 0),
            envelope TEXT NOT NULL,
            data_extra TEXT NOT NULL,
            sections TEXT NOT NULL,
            record_digest TEXT NOT NULL CHECK(length(record_digest) = 64),
            migration TEXT NOT NULL
        )
    ''')
    db.execute('CREATE TABLE timer_state (singleton INTEGER PRIMARY KEY CHECK(singleton = 1), value TEXT NOT NULL)')
    for table in TABLES:
        day_type = 'TEXT NOT NULL REFERENCES record_days(record_key)' if table in DAILY_TABLES else 'TEXT'
        db.execute(f'''
            CREATE TABLE {table} (
                record_key TEXT NOT NULL PRIMARY KEY,
                day {day_type},
                position INTEGER NOT NULL CHECK(position >= 0),
                value TEXT NOT NULL,
                stable_id TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL,
                modified_at TEXT NOT NULL,
                source TEXT NOT NULL,
                deleted_at TEXT
            )
        ''')
    db.execute(f'PRAGMA application_id = {APPLICATION_ID}')
    db.execute(f'PRAGMA user_version = {SCHEMA_VERSION}')


def _write(db, record, migration, source, *, business_changed=True):
    if business_changed:
        profile, sections, rows = _split(record)
        now = _utc_now()
        for table in TABLES:
            _sync(db, table, rows[table], now, source)
        data_extra, serialized_sections = _json(profile), _json(sections)
    else:
        previous = _meta(db)
        data_extra, serialized_sections = previous['data_extra'], previous['sections']
    envelope = {key: value for key, value in record.items() if key not in ('revision', 'data', 'timer')}
    db.execute('''
        INSERT INTO profile VALUES (1, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(singleton) DO UPDATE SET revision = excluded.revision, envelope = excluded.envelope,
            data_extra = excluded.data_extra, sections = excluded.sections,
            record_digest = excluded.record_digest, migration = excluded.migration
    ''', (record['revision'], _json(envelope), data_extra, serialized_sections, _digest(record), _json(migration)))
    if 'timer' in record:
        db.execute('INSERT OR REPLACE INTO timer_state (singleton, value) VALUES (1, ?)', (_json(record['timer']),))
    else:
        db.execute('DELETE FROM timer_state WHERE singleton = 1')


def _open(path, mode):
    db = sqlite3.connect(path.absolute().as_uri() + '?mode=' + mode, uri=True, timeout=8)
    db.row_factory = sqlite3.Row
    try:
        db.execute('PRAGMA trusted_schema = OFF')
        db.execute('PRAGMA foreign_keys = ON')
        if mode != 'ro':
            db.execute('PRAGMA synchronous = FULL')
        return db
    except BaseException:
        db.close()
        raise


def _check_version(db):
    version = db.execute('PRAGMA user_version').fetchone()[0]
    identity = db.execute('PRAGMA application_id').fetchone()[0]
    if version == SCHEMA_VERSION and identity == APPLICATION_ID:
        return
    if identity == APPLICATION_ID and version > SCHEMA_VERSION:
        raise StorageError('该数据库来自更新的软件版本。请使用相同或更新版本，或从兼容备份恢复。')
    raise StorageError('数据库格式无法识别，请选择有效的慢一点备份。')


def _check_integrity(db):
    if ([row[0] for row in db.execute('PRAGMA integrity_check')] != ['ok']
            or db.execute('PRAGMA foreign_key_check').fetchone() is not None):
        raise StorageError('数据库校验未通过，请从有效备份恢复。')


def copy_database(source, target):
    """Copy a consistent SQLite snapshot through the native backup API."""
    source, target = Path(source), Path(target)
    if source.resolve() == target.resolve():
        raise StorageError('数据库备份必须使用独立文件。')
    deadline = time.monotonic() + 20

    def progress(status, _remaining, _total):
        if status != sqlite3.SQLITE_DONE and time.monotonic() > deadline:
            raise StorageError('数据库备份超时，请重试。')

    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with closing(_open(source, 'ro')) as original, closing(_open(target, 'rwc')) as snapshot:
            original.backup(snapshot, pages=128, progress=progress)
            snapshot.execute('PRAGMA journal_mode = DELETE')
            if [row[0] for row in snapshot.execute('PRAGMA quick_check')] != ['ok']:
                raise StorageError('SQLite 备份完整性检查未通过。')
    except (sqlite3.Error, OSError):
        raise StorageError('无法创建一致的 SQLite 备份，请检查数据库或磁盘空间。') from None


class DatabaseStore:
    def __init__(self, profile_dir, legacy_path=None):
        self.profile_dir = Path(profile_dir)
        self.legacy_path = Path(legacy_path) if legacy_path is not None else self.profile_dir / 'data' / 'health.json'
        self.database_path = self.legacy_path.with_name(DATABASE_NAME)
        self.migration_directory = self.profile_dir / 'backup' / 'migration'

    @contextmanager
    def _transaction(self):
        try:
            self.database_path.parent.mkdir(parents=True, exist_ok=True)
            with closing(_open(self.database_path, 'rwc')) as db, db:
                db.execute('BEGIN IMMEDIATE')
                current = self._reconcile(db)
                yield db, current
        except (sqlite3.Error, OSError, KeyError, IndexError, TypeError, json.JSONDecodeError):
            raise StorageError('本地档案无法安全读取或保存，请检查数据目录和备份。') from None

    def _legacy_raw(self):
        try:
            return self.legacy_path.read_bytes()
        except FileNotFoundError:
            return None

    def _archive_legacy(self, raw):
        digest = hashlib.sha256(raw).hexdigest()
        archive = self.migration_directory / f'health-{digest}.json'
        if archive.exists():
            if hashlib.sha256(archive.read_bytes()).hexdigest() != digest:
                raise StorageError('迁移原始备份校验失败，已停止写入。')
        else:
            _write_atomic(archive, raw)
        return str(archive.relative_to(self.profile_dir)).replace(os.sep, '/')

    def _reconcile(self, db):
        version = db.execute('PRAGMA user_version').fetchone()[0]
        identity = db.execute('PRAGMA application_id').fetchone()[0]
        raw = self._legacy_raw()
        if version == 0 and identity == 0 and not db.execute("""
                SELECT 1 FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' LIMIT 1
        """).fetchone():
            record = decode_legacy(raw) if raw is not None else EMPTY.copy()
            backup = self._archive_legacy(raw) if raw is not None else None
            groups = _unknown_fields(record)
            migration = {'status': 'migrated' if backup else 'new', 'backup': backup,
                         'unknownFields': sum(groups.values()), 'unknownFieldGroups': groups}
            _schema(db)
            _write(db, record, migration, 'legacy-json' if backup else 'desktop')
            return record

        _check_version(db)
        record = _read(db)
        if raw is None:
            if record != EMPTY:
                _write_atomic(self.legacy_path, _legacy_bytes(record))
            return record

        mirror = decode_legacy(raw)
        if _digest(mirror) == _digest(record):
            return record
        if mirror['revision'] < record['revision']:
            raise StorageError('兼容记录比数据库旧，已保留两份记录。请使用数据备份恢复。')
        restored_data = mood_journal.preserve_existing(mirror['data'], record['data'])
        restored_data = health_profile.preserve_existing(restored_data, record['data'])
        restored_data = daily_plan.preserve_existing(restored_data, record['data'])
        repaired_projection = restored_data is not mirror['data']
        if repaired_projection:
            mirror = {**mirror, 'data': restored_data}
        same_business = _json({key: value for key, value in mirror.items() if key != 'timer'}) == _json(
            {key: value for key, value in record.items() if key != 'timer'})
        if mirror['revision'] == record['revision'] and not same_business:
            raise StorageError('兼容记录与数据库在同一版本存在冲突，已保留两份记录。')

        migration = json.loads(_meta(db)['migration'])
        if not same_business or repaired_projection:
            migration['lastCompatibilityBackup'] = self._archive_legacy(raw)
        _write(db, mirror, migration, 'legacy-json', business_changed=_json(record['data']) != _json(mirror['data']))
        if repaired_projection:
            _write_atomic(self.legacy_path, _legacy_bytes(mirror))
        return mirror

    def load(self):
        with self._transaction() as (_, record):
            return record

    def save(self, record, *, expected_revision=None, expected_record=None):
        record = _validate(record)
        with self._transaction() as (db, current):
            if ((expected_revision is not None and current['revision'] != expected_revision)
                    or (expected_record is not None and _digest(expected_record) != _digest(current))):
                raise StorageError('记录已在其他窗口或进程修改，请重新打开后再保存。')
            if record['revision'] < current['revision']:
                raise StorageError('记录版本已过期，请重新打开后再保存。')
            business_changed = _json(record['data']) != _json(current['data'])
            if business_changed and record['revision'] == current['revision']:
                raise StorageError('业务记录变更需要新的版本号。')
            migration = json.loads(_meta(db)['migration'])
            _write(db, record, migration, 'desktop', business_changed=business_changed)
            # A committed SQLite record always has a durable projection readable
            # by 2.4.1. The next startup reconciles an interrupted SQLite commit
            # from the newer projection while holding the database write lock.
            _write_atomic(self.legacy_path, _legacy_bytes(record))
            return record

    def summary(self):
        with self._transaction() as (db, record):
            pages = db.execute('PRAGMA page_count').fetchone()[0]
            page_size = db.execute('PRAGMA page_size').fetchone()[0]
            return {**summarize_record(record), 'schemaVersion': SCHEMA_VERSION,
                    'sizeBytes': pages * page_size, 'revision': record['revision'],
                    'migration': json.loads(_meta(db)['migration'])}

    def check_integrity(self):
        with self._transaction() as (db, record):
            _check_integrity(db)
            return {'ok': True, 'schemaVersion': SCHEMA_VERSION, **summarize_record(record)}

    def read_legacy_backup(self, path):
        try:
            return decode_legacy(Path(path).read_bytes())
        except OSError:
            raise StorageError('无法读取历史备份。') from None

    def read_backup(self, path):
        try:
            with closing(_open(Path(path), 'ro')) as db, db:
                db.execute('BEGIN')
                _check_version(db)
                _check_integrity(db)
                return _read(db)
        except (sqlite3.Error, OSError, TypeError, KeyError, IndexError, json.JSONDecodeError):
            raise StorageError('无法验证所选数据库备份，请选择完好的备份。') from None

    def inspect_backup(self, path):
        path = Path(path)
        record = self.read_backup(path)
        try:
            return {**summarize_record(record), 'schemaVersion': SCHEMA_VERSION,
                    'revision': record['revision'], 'sizeBytes': path.stat().st_size}
        except OSError:
            raise StorageError('无法读取数据库备份的大小。') from None

    def backup_to(self, path):
        path = Path(path)
        if path == self.database_path or path.exists():
            raise StorageError('备份目标已存在，请使用新的备份名称。')
        self.load()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.snapshot-', delete=False) as stream:
                temporary = Path(stream.name)
            try:
                copy_database(self.database_path, temporary)
                self.read_backup(temporary)
                with temporary.open('rb+') as file:
                    os.fsync(file.fileno())
                if path.exists():
                    raise StorageError('备份目标已存在，请使用新的备份名称。')
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)
        except (sqlite3.Error, OSError):
            raise StorageError('数据库备份未生成，请检查目录和可用磁盘空间。') from None
