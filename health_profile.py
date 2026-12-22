"""Custom measurements and read-only views of existing health sources."""

from copy import deepcopy
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from math import isfinite
import re
from uuid import UUID, uuid4


KEY = 'healthProfile'
TYPES = ('score', 'number', 'duration', 'time', 'count', 'option', 'check', 'text')
NUMERIC = frozenset(('score', 'number', 'duration', 'count'))
DATE_PATTERN = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}\Z')
MINUTE_PATTERN = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}\Z')
CLOCK_PATTERN = re.compile(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]\Z')
OPTION_ID = re.compile(r'[a-zA-Z0-9_-]{1,64}\Z')
MAX_DAYS = 3660
MAX_VALUE = 10 ** 12
FREQUENCY_ANY = {'mode': 'anytime', 'days': []}
REACTIONS = (
    {'id': 'clear', 'label': '无明显刺激'}, {'id': 'brief', 'label': '短暂刺激后缓解'},
    {'id': 'persistent', 'label': '持续刺激或加重'}, {'id': 'unused', 'label': '当天未使用'},
)
LIDS = ('无明显异常', '局部眼皮跳动', '不自主闭眼', '睁眼困难', '频繁眨眼或眯眼')


def _spec(kind, unit='', minimum=None, maximum=None, precision=0, direction='neutral', options=()):
    return {'type': kind, 'unit': unit, 'min': minimum, 'max': maximum, 'precision': precision,
            'direction': direction, 'options': list(options)}


LEGACY = {
    'dry': ('眼睛干涩', '眼部健康', _spec('score', '分', 0, 10, direction='higher-worse')),
    'mouth': ('口干', '身体状态', _spec('score', '分', 0, 10, direction='higher-worse')),
    'tight': ('眉心紧张', '眼部健康', _spec('score', '分', 0, 10, direction='higher-worse')),
    'sting': ('眼睛刺激感', '眼部健康', _spec('score', '分', 0, 10, direction='higher-worse')),
    'sleep': ('昨晚睡眠', '睡眠', _spec('duration', '小时', 0, 24, 2)),
    'screen': ('屏幕时间', '生活', _spec('duration', '小时', 0, 24, 2)),
    'drops': ('人工泪液', '眼部健康', _spec('count', '次', 0, 99)),
    'reaction': ('滴眼后反应', '眼部健康', _spec('option', options=REACTIONS)),
    'lids': ('眼睑表现', '眼部健康', _spec('text')),
}
TEMPLATES = {
    'body-weight': ('体重', '身体状态', _spec('number', 'kg', 0, None, 2)),
    'fatigue': ('身体疲劳', '身体状态', _spec('score', '分', 0, 10, direction='higher-worse')),
    'eye-fatigue': ('眼睛疲劳', '眼部健康', _spec('score', '分', 0, 10, direction='higher-worse')),
    'sleep-quality': ('睡眠质量', '睡眠', _spec('option', options=(
        {'id': 'poor', 'label': '差'}, {'id': 'moderate', 'label': '一般'}, {'id': 'good', 'label': '好'},
    ))),
    'bedtime': ('入睡时间', '睡眠', _spec('time', '时:分')),
}


def empty_profile():
    return {'schemaVersion': 1, 'revision': 0, 'indicators': {}, 'records': {}}


def preserve_existing(incoming, current, *, replace=True):
    if replace and KEY in (incoming or {}):
        return incoming
    if KEY in (current or {}):
        return {**(incoming or {}), KEY: current[KEY]}
    if KEY in (incoming or {}):
        return {key: value for key, value in incoming.items() if key != KEY}
    return incoming


def refresh_restore_versions(data, current):
    """Invalidate editors opened before either a replacement or an older import."""
    if KEY not in (data or {}):
        return data
    old = (current or {}).get(KEY, empty_profile())
    profile = deepcopy(data[KEY])
    profile['revision'] = max(profile['revision'], old['revision']) + 1
    for group in ('indicators', 'records'):
        for key, item in profile[group].items():
            prior = old[group].get(key, {})
            item['version'] = max(item['version'], prior.get('version', 0)) + 1
    return {**data, KEY: profile}


def _uuid(value):
    if not isinstance(value, str) or len(value) not in (32, 36):
        raise ValueError('指标或记录编号格式不正确。')
    try:
        return UUID(value).hex
    except ValueError:
        raise ValueError('指标或记录编号格式不正确。') from None


def _day(value):
    if not isinstance(value, str) or not DATE_PATTERN.fullmatch(value):
        raise ValueError('请选择有效日期。')
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError('请选择有效日期。') from None


def _minute(value):
    if not isinstance(value, str) or not MINUTE_PATTERN.fullmatch(value):
        raise ValueError('请选择有效的记录日期和时间。')
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        raise ValueError('请选择有效的记录日期和时间。') from None


def _range(payload, fallback=90):
    end = _day(payload['to']) if payload.get('to') else date.today()
    start = _day(payload['from']) if payload.get('from') else date.fromordinal(max(1, end.toordinal() - fallback + 1))
    if start > end or (end - start).days >= MAX_DAYS:
        raise ValueError('日期范围无效，一次最多查询 10 年。')
    return start.isoformat(), end.isoformat()


def _text(value, limit, label):
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError(f'{label}最多 {limit} 个字。')
    try:
        value.encode('utf-8')
    except UnicodeError:
        raise ValueError(f'{label}包含无法读取的字符。') from None
    return value


def _numeric(value):
    if type(value) not in (int, float) or not -MAX_VALUE <= value <= MAX_VALUE:
        raise ValueError('请输入范围内的有效数值。')
    return value


def _frequency(payload):
    if payload is None:
        return dict(FREQUENCY_ANY)
    if not isinstance(payload, dict):
        raise ValueError('请选择有效的记录频率。')
    mode, days = payload.get('mode'), payload.get('days', [])
    if mode not in ('daily', 'weekly', 'custom', 'anytime') or not isinstance(days, list) or len(days) > 7:
        raise ValueError('请选择有效的记录频率。')
    if any(type(day) is not int or not 0 <= day <= 6 for day in days):
        raise ValueError('请选择有效的星期。')
    selected = sorted(set(days))
    if mode == 'weekly':
        if len(selected) > 1:
            raise ValueError('每周频率请选择一个星期。')
        return {'mode': mode, 'days': selected or [1]}
    if mode == 'custom' and not selected:
        raise ValueError('自定义频率请至少选择一天。')
    return {'mode': mode, 'days': selected if mode == 'custom' else []}


def _options(items, previous):
    if not isinstance(items, list) or not 1 <= len(items) <= 32:
        raise ValueError('选项型指标需要 1 至 32 个选项。')
    by_label = {row['label']: row['id'] for row in previous}
    results = []
    used_ids, labels = set(), set()
    for row in items:
        label = row.get('label') if isinstance(row, dict) else row
        label = _text(label, 48, '选项名称').strip()
        identifier = row.get('id') if isinstance(row, dict) else None
        identifier = identifier or by_label.get(label) or uuid4().hex
        if (not label or label.casefold() in labels or not isinstance(identifier, str)
                or not OPTION_ID.fullmatch(identifier) or identifier in used_ids):
            raise ValueError('选项名称和编号需要各自唯一。')
        labels.add(label.casefold())
        used_ids.add(identifier)
        results.append({'id': identifier, 'label': label})
    return results


def _format(payload, previous=()):
    kind = payload.get('type')
    if kind not in TYPES:
        raise ValueError('请选择有效的指标类型。')
    unit = _text(payload.get('unit', ''), 24, '单位').strip()
    precision = payload.get('precision', 0)
    if type(precision) is not int or not 0 <= precision <= 6:
        raise ValueError('小数位数须为 0 至 6。')
    minimum, maximum = payload.get('min'), payload.get('max')
    if kind == 'score':
        minimum = 0 if minimum is None else minimum
        maximum = 10 if maximum is None else maximum
    if kind in NUMERIC:
        minimum = _numeric(minimum) if minimum is not None else None
        maximum = _numeric(maximum) if maximum is not None else None
        if minimum is not None and maximum is not None and minimum >= maximum:
            raise ValueError('指标下限须小于上限。')
        if kind in ('count', 'duration') and (minimum is not None and minimum < 0 or maximum is not None and maximum < 0):
            raise ValueError('时长和次数范围须为非负数。')
        if kind == 'count' and any(item is not None and item != int(item) for item in (minimum, maximum)):
            raise ValueError('次数范围须为整数。')
    else:
        minimum = maximum = None
    direction = payload.get('direction', 'neutral') if kind == 'score' else 'neutral'
    if direction not in ('neutral', 'higher-better', 'higher-worse'):
        raise ValueError('请选择有效的评分方向。')
    options = _options(payload.get('options'), previous) if kind == 'option' else []
    return _spec(kind, unit, minimum, maximum, precision if kind in NUMERIC and kind != 'count' else 0,
                 direction, options)


def _observed(value, spec):
    kind = spec['type']
    if kind in NUMERIC:
        number = _numeric(value)
        if (kind in ('duration', 'count') and number < 0 or spec['min'] is not None and number < spec['min']
                or spec['max'] is not None and number > spec['max']):
            raise ValueError('记录超出指标设定范围。')
        try:
            decimal = Decimal(str(number))
            if decimal != decimal.quantize(Decimal(1).scaleb(-spec['precision'])):
                raise ValueError('记录的小数位超出指标精度。')
        except InvalidOperation:
            raise ValueError('记录的小数位超出指标精度。') from None
        return int(number) if spec['precision'] == 0 else number
    if kind == 'time' and isinstance(value, str) and CLOCK_PATTERN.fullmatch(value):
        return value
    if kind == 'option' and any(value == row['id'] for row in spec['options']):
        return value
    if kind == 'check' and type(value) is bool:
        return value
    if kind == 'text':
        return _text(value, 1200, '正文')
    raise ValueError('记录值与指标类型不匹配。')


def _definition(key, name, group, spec, *, enabled=True):
    return {'id': key, 'name': name, 'group': group, 'description': '', 'enabled': enabled,
            'favorite': False, 'frequency': dict(FREQUENCY_ANY), 'order': 0, 'version': 1,
            'formatVersion': 1, 'formats': {'1': spec}}


def _definitions(profile):
    legacy = {'legacy:' + field: _definition('legacy:' + field, *seed, enabled=False)
              for field, seed in LEGACY.items()}
    return {**legacy, **profile['indicators']}


def _present_indicator(item):
    legacy = item['id'].startswith('legacy:')
    indicator = {**item, **item['formats'][str(item['formatVersion'])], 'legacy': legacy}
    if legacy:
        indicator['showInDaily'] = item.get('showInDaily', True)
    return indicator


def _present_record(item):
    return {**item, 'date': item['recordedAt'][:10], 'source': 'manual'}


def _flag(payload, key, default):
    value = payload.get(key, default)
    if type(value) is not bool:
        raise ValueError('指标开关格式不正确。')
    return value


def _indicator_id(value):
    if isinstance(value, str) and value.startswith('legacy:') and value[7:] in LEGACY:
        return value
    return _uuid(value)


def _version(item, version):
    if item is None:
        raise ValueError('该指标或记录不存在，请刷新。')
    if type(version) is not int or item['version'] != version:
        raise ValueError('该指标或记录已经修改，请刷新后重试。')


def _edit_indicator(profile, payload):
    definitions = _definitions(profile)
    identifier = payload.get('id')
    previous = None
    if identifier is not None:
        identifier = _indicator_id(identifier)
        previous = definitions.get(identifier)
        _version(previous, payload.get('version'))
    if identifier is not None and identifier.startswith('legacy:'):
        return {**previous, 'enabled': _flag(payload, 'enabled', previous['enabled']),
                'favorite': _flag(payload, 'favorite', previous['favorite']),
                'showInDaily': _flag(payload, 'showInDaily', previous.get('showInDaily', True)),
                'version': previous['version'] + 1}
    fields = _present_indicator(previous) if previous else {}
    fields.update(payload)
    name = _text(fields.get('name'), 60, '指标名称').strip()
    if not name:
        raise ValueError('请填写指标名称。')
    if previous is None and len(profile['indicators']) >= 250:
        raise ValueError('自定义指标已达上限。')
    group = _text(fields.get('group', ''), 48, '分组').strip()
    description = _text(fields.get('description', ''), 300, '说明')
    old_options = previous['formats'][str(previous['formatVersion'])]['options'] if previous else ()
    spec = _format(fields, old_options)
    if previous:
        format_version = previous['formatVersion']
        formats = dict(previous['formats'])
        if formats[str(format_version)] != spec:
            format_version += 1
            formats[str(format_version)] = spec
        indicator = {**previous, 'version': previous['version'] + 1, 'formatVersion': format_version, 'formats': formats}
    else:
        indicator = _definition(uuid4().hex, name, group, spec)
        indicator['order'] = max((item['order'] for item in profile['indicators'].values()), default=0) + 1
    return {**indicator, 'name': name, 'group': group, 'description': description,
            'enabled': _flag(fields, 'enabled', True), 'favorite': _flag(fields, 'favorite', False),
            'frequency': _frequency(fields.get('frequency'))}


def _enable_template(profile, identifier):
    if not isinstance(identifier, str) or identifier not in TEMPLATES:
        raise ValueError('请选择一个可用的指标模板。')
    for item in profile['indicators'].values():
        if item.get('templateId') == identifier:
            if item['enabled']:
                return item
            return {**item, 'enabled': True, 'version': item['version'] + 1}
    name, group, spec = TEMPLATES[identifier]
    return {**_edit_indicator(profile, {'name': name, 'group': group, **spec}), 'templateId': identifier}


def _sort_indicators(profile, payload):
    ids = payload.get('ids')
    version = payload.get('revision')
    if type(version) is not int or version != profile['revision']:
        raise ValueError('指标顺序已变化，请刷新后重试。')
    definitions = _definitions(profile)
    if (not isinstance(ids, list) or len(ids) > len(definitions) or not ids
            or any(not isinstance(item, str) or item not in definitions for item in ids)
            or len(set(ids)) != len(ids)):
        raise ValueError('指标排序格式不正确。')
    existing = [row['id'] for row in sorted(definitions.values(), key=lambda row: row['order'])]
    requested = iter(ids)
    positions = set(ids)
    for order, key in enumerate((next(requested) if item in positions else item for item in existing), 1):
        item = definitions[key]
        if item['order'] != order:
            profile['indicators'][key] = {**item, 'order': order, 'version': item['version'] + 1}


def _measurement(profile, payload):
    identifier, previous = payload.get('id'), None
    if identifier is not None:
        identifier = _uuid(identifier)
        previous = profile['records'].get(identifier)
        _version(previous, payload.get('version'))
    recorded = payload.get('recordedAt')
    if _minute(recorded).date() > date.today():
        raise ValueError('记录日期不能晚于今天。')
    note = _text(payload.get('note', ''), 2000, '备注')
    raw = payload.get('values', {})
    if not isinstance(raw, dict) or len(raw) > 250:
        raise ValueError('健康记录的指标格式不正确。')
    old_values = (previous or {}).get('values', {})
    definitions = _definitions(profile)
    values = {}
    for key, candidate in raw.items():
        key = _indicator_id(key)
        item = definitions.get(key)
        if item is None or not item['enabled'] and key not in old_values:
            raise ValueError('该指标当前未启用。')
        if isinstance(candidate, dict):
            if not set(candidate) <= {'value', 'formatVersion'} or 'value' not in candidate:
                raise ValueError('记录值的格式不正确。')
            value = candidate['value']
            format_version = candidate.get('formatVersion', item['formatVersion'])
        else:
            value = candidate
            format_version = old_values.get(key, {}).get('formatVersion', item['formatVersion'])
        if (type(format_version) is not int or str(format_version) not in item['formats']
                or format_version not in (item['formatVersion'], old_values.get(key, {}).get('formatVersion'))):
            raise ValueError('该指标的定义已变化，请检查单位和范围后重试。')
        spec = item['formats'][str(format_version)]
        if value is None or value == '' or spec['type'] == 'text' and isinstance(value, str) and not value.strip():
            continue
        values[key] = {'value': _observed(value, spec), 'formatVersion': format_version}
    if not values and not note.strip():
        raise ValueError('先填写至少一项指标或备注。')
    now = datetime.now(timezone.utc).isoformat(timespec='microseconds')
    return {'id': identifier or uuid4().hex, 'version': previous['version'] + 1 if previous else 1,
            'recordedAt': recorded, 'createdAt': previous['createdAt'] if previous else now, 'updatedAt': now,
            'note': note, 'values': values}


def validate_profile(profile):
    """Validate local backups without reflecting private data in error messages."""
    try:
        if (not isinstance(profile, dict) or type(profile['schemaVersion']) is not int or profile['schemaVersion'] != 1
                or type(profile['revision']) is not int or profile['revision'] < 0):
            raise ValueError
        for key in ('indicators', 'records'):
            if not isinstance(profile[key], dict):
                raise ValueError
        for key, item in profile['indicators'].items():
            if _indicator_id(key) != key or item['id'] != key or type(item['version']) is not int or item['version'] < 1:
                raise ValueError
            if not _text(item['name'], 60, '指标').strip() or type(item['order']) is not int:
                raise ValueError
            _text(item['group'], 48, '分组')
            _text(item['description'], 300, '说明')
            _flag(item, 'favorite', False)
            _flag(item, 'enabled', True)
            if _frequency(item['frequency']) != item['frequency']:
                raise ValueError
            formats = item['formats']
            version = item['formatVersion']
            if not isinstance(formats, dict) or type(version) is not int or version < 1 or len(formats) != version:
                raise ValueError
            for number in range(1, version + 1):
                spec = formats[str(number)]
                if _format(spec) != spec:
                    raise ValueError
            if key.startswith('legacy:'):
                if version != 1 or formats['1'] != LEGACY[key[7:]][2]:
                    raise ValueError
                _flag(item, 'showInDaily', True)
        definitions = _definitions(profile)
        for key, item in profile['records'].items():
            if _uuid(key) != key or item['id'] != key or type(item['version']) is not int or item['version'] < 1:
                raise ValueError
            _minute(item['recordedAt'])
            for field in ('createdAt', 'updatedAt'):
                if datetime.fromisoformat(item[field]).tzinfo is None:
                    raise ValueError
            note = _text(item['note'], 2000, '备注')
            values = item['values']
            if not isinstance(values, dict) or not values and not note.strip():
                raise ValueError
            for key, observation in values.items():
                version = observation['formatVersion']
                if type(version) is not int:
                    raise ValueError
                _observed(observation['value'], definitions[key]['formats'][str(version)])
    except (AttributeError, KeyError, OverflowError, TypeError, ValueError):
        raise ValueError('健康指标档案格式不正确，请从有效备份恢复。') from None


def _legacy_record(day, raw):
    values = {}
    for key, (_, _, spec) in LEGACY.items():
        original = raw.get(key)
        if original is None or original == '' or original == []:
            continue
        if key == 'reaction':
            value = next((option['id'] for option in REACTIONS if option['label'] == original), None)
        elif key == 'lids':
            value = '、'.join(LIDS[item] for item in original if type(item) is int and 0 <= item < len(LIDS)) if isinstance(original, list) else None
        elif type(original) is str and spec['type'] in NUMERIC:
            try:
                value = float(original)
            except (ValueError, OverflowError):
                value = None
        else:
            value = original
        if value is None or value == '':
            continue
        try:
            values['legacy:' + key] = {'value': _observed(value, spec), 'formatVersion': 1}
        except ValueError:
            continue
    note = raw.get('note') if isinstance(raw.get('note'), str) else ''
    if not values and not note:
        return None
    return {'id': 'legacy:' + day, 'source': 'legacy', 'date': day, 'recordedAt': None,
            'createdAt': None, 'updatedAt': None, 'version': None, 'note': note, 'values': values}


def _records(data, profile, start, end):
    rows = [_present_record(row) for row in profile['records'].values() if start <= row['recordedAt'][:10] <= end]
    for day, daily in data.get('days', {}).items():
        if DATE_PATTERN.fullmatch(day) and start <= day <= end:
            record = _legacy_record(day, daily)
            if record:
                rows.append(record)
    return sorted(rows, key=lambda row: (row['date'], row['recordedAt'] or '', row['createdAt'] or '', row['id']), reverse=True)


def _sources(data):
    result = [
        {'id': 'source:rest-count', 'label': '护眼休息次数', 'type': 'count', 'unit': '次', 'source': 'timer'},
        {'id': 'source:rest-duration', 'label': '计时完成的休息时长', 'type': 'duration', 'unit': '分钟', 'source': 'timer'},
        {'id': 'source:mood', 'label': '心情评分', 'type': 'score', 'unit': '分', 'source': 'mood'},
        {'id': 'source:energy', 'label': '精力评分', 'type': 'score', 'unit': '分', 'source': 'mood'},
    ]
    for habit in data.get('habits', []):
        if not isinstance(habit, dict):
            continue
        identifier, name, kind = habit.get('id'), habit.get('n'), habit.get('type')
        if (isinstance(identifier, str) and identifier and identifier != 'h1' and isinstance(name, str)
                and kind in ('number', 'time', 'count')):
            result.append({'id': 'source:habit:' + identifier, 'label': name, 'type': 'duration' if kind == 'time' else kind,
                           'unit': habit.get('u') or '', 'source': 'habit'})
    return result


def _source_number(value):
    if type(value) not in (str, int, float) or value == '':
        return None
    try:
        candidate = float(value)
    except (ValueError, OverflowError):
        return None
    return candidate if isfinite(candidate) and abs(candidate) <= MAX_VALUE else None


def _rest(daily):
    values = daily.get('values', {})
    explicit = isinstance(values, dict) and 'h1' in values
    breaks = _source_number(daily.get('breaks', values.get('h1') if explicit else None))
    seconds = _source_number(daily.get('timedRestSeconds'))
    return {'count': breaks if explicit or breaks and breaks > 0 else None, 'seconds': seconds}


def _diaries(data, start, end):
    entries = (data.get('moodJournal') or {}).get('entries', {}).values()
    return sorted((entry for entry in entries if start <= entry['recordedAt'][:10] <= end),
                  key=lambda row: (row['recordedAt'], row['createdAt'], row['id']))


def _habit_panel(data, daily, day):
    weekday = (_day(day).weekday() + 1) % 7
    saved = daily.get('values', {})
    saved = saved if isinstance(saved, dict) else {}
    done = total = 0
    for habit in data.get('habits', []):
        if not isinstance(habit, dict) or habit.get('optional'):
            continue
        since = habit.get('since')
        archived = habit.get('archivedAt')
        frequency = habit.get('freq', 'daily')
        week = (1, 2, 3, 4, 5) if frequency == 'workday' else habit.get('week', ())
        if ((isinstance(since, str) and since and since > day)
                or (isinstance(archived, str) and archived and archived <= day)
                or (habit.get('archived') and not archived)
                or (frequency != 'daily' and (not isinstance(week, (list, tuple)) or weekday not in week))):
            continue
        goal = _source_number(habit.get('goal'))
        identifier = habit.get('id')
        if goal is None or goal <= 0 or not isinstance(identifier, str):
            continue
        actual = _source_number(saved.get(identifier))
        if identifier == 'h1' and actual is None:
            actual = _rest(daily)['count']
        total += 1
        done += bool(actual is not None and actual >= goal)
    return {'done': done, 'total': total}


def _mean(values):
    return sum(values) / len(values) if values else None


def _daily(data, profile, day):
    daily = data.get('days', {}).get(day, {})
    diaries = _diaries(data, day, day)
    scores = [item['mood'] for item in diaries if item['mood'] is not None]
    energy = [item['energy'] for item in diaries if item['energy'] is not None]
    return {'date': day, 'records': _records(data, profile, day, day), 'rest': _rest(daily),
            'habits': _habit_panel(data, daily, day),
            'mood': {'count': len(diaries), 'average': _mean(scores), 'energyAverage': _mean(energy),
                     'latest': scores[-1] if scores else None}}


def _linked_readings(data, source, start, end):
    identifier = source['id']
    if source['source'] == 'mood':
        kind = 'mood' if identifier == 'source:mood' else 'energy'
        for entry in _diaries(data, start, end):
            if entry[kind] is not None:
                yield entry['recordedAt'][:10], entry[kind]
        return
    for day, row in data.get('days', {}).items():
        if not DATE_PATTERN.fullmatch(day) or not start <= day <= end:
            continue
        if identifier == 'source:rest-count':
            value = _rest(row)['count']
        elif identifier == 'source:rest-duration':
            seconds = _rest(row)['seconds']
            value = seconds / 60 if seconds is not None else None
        else:
            stored = row.get('values', {})
            value = _source_number(stored.get(identifier[len('source:habit:'):])) if isinstance(stored, dict) else None
        if value is not None:
            yield day, value


def _series(source, version, readings):
    kind = source['type']
    aggregation = 'sum' if kind in ('duration', 'count') else 'mean' if kind in NUMERIC else 'last'
    by_day = {}
    for day, value in readings:
        by_day.setdefault(day, []).append(value)
    points = []
    for day, daily in sorted(by_day.items()):
        value = sum(daily) if aggregation == 'sum' else _mean(daily) if aggregation == 'mean' else daily[-1]
        points.append({'date': day, 'value': value, 'count': len(daily), 'readings': daily})
    all_values = [reading for daily in by_day.values() for reading in daily]
    numeric = all_values if kind in NUMERIC else []
    return {**source, 'formatVersion': version, 'aggregation': aggregation, 'points': points,
            'stats': {'days': len(points), 'count': len(all_values), 'average': _mean(numeric),
                      'sum': sum(numeric) if numeric else None, 'min': min(numeric) if numeric else None,
                      'max': max(numeric) if numeric else None}}


def _trend(data, profile, payload):
    start, end = _range(payload, fallback=30)
    chosen = payload.get('ids', [])
    if not isinstance(chosen, list) or len(chosen) > 16 or any(not isinstance(key, str) for key in chosen):
        raise ValueError('请选择有效的健康指标，一次最多 16 项。')
    definitions = _definitions(profile)
    sources = {row['id']: row for row in _sources(data)}
    records = list(reversed(_records(data, profile, start, end)))
    result = []
    for key in dict.fromkeys(chosen):
        if key in sources:
            result.append(_series(sources[key], 1, _linked_readings(data, sources[key], start, end)))
            continue
        indicator = definitions.get(key)
        if indicator is None:
            raise ValueError('所选趋势指标不存在，请刷新。')
        readings = {}
        for row in records:
            value = row['values'].get(key)
            if value is not None:
                group = value['formatVersion'], row['source']
                readings.setdefault(group, []).append((row['date'], value['value']))
        if not readings:
            source = 'legacy' if key.startswith('legacy:') else 'manual'
            readings[indicator['formatVersion'], source] = []
        for (version, source), observations in sorted(readings.items()):
            spec = indicator['formats'][str(version)]
            label = {'id': key, 'label': indicator['name'], 'type': spec['type'], 'unit': spec['unit'],
                     'options': spec['options'], 'direction': spec['direction'], 'source': source}
            result.append(_series(label, version, observations))
    return {'from': start, 'to': end, 'series': result}


def operation(state, action, payload):
    with state.lock:
        data = state.record['data'] or {}
        profile = data.get(KEY, empty_profile())
        if action == 'list':
            start, end = _range(payload)
            indicators = sorted(_definitions(profile).values(), key=lambda item: item['order'])
            templates = [{'id': key, 'name': name, 'group': group, 'description': '', 'frequency': dict(FREQUENCY_ANY), **spec}
                         for key, (name, group, spec) in TEMPLATES.items()]
            return {'revision': profile['revision'], 'indicators': [_present_indicator(item) for item in indicators],
                    'records': _records(data, profile, start, end), 'sources': _sources(data), 'templates': templates}
        if action == 'trend':
            return _trend(data, profile, payload)
        if action == 'day':
            return _daily(data, profile, _day(payload.get('date')).isoformat())
        if action == 'legacy-delete':
            state.require_writable()
            day = _day(payload.get('date')).isoformat()
            days = data.get('days', {})
            current = days.get(day, {})
            expected = _legacy_record(day, current)
            if expected is None or payload.get('expected') != expected:
                raise ValueError('原有身体记录已经修改，请刷新后重试。')
            retained = {key: value for key, value in current.items() if key not in LEGACY and key != 'note'}
            retained['lids'] = []
            revision = state.record['revision'] + 1
            state.persist_record({**state.record, 'data': {**data, 'days': {**days, day: retained}},
                                  'revision': revision})
            return {'revision': revision}
        if action not in ('indicator-save', 'template-enable', 'indicator-order', 'record-save', 'record-delete'):
            return None
        state.require_writable()
        updated = deepcopy(profile)
        result = {}
        if action in ('indicator-save', 'template-enable'):
            indicator = _edit_indicator(updated, payload) if action == 'indicator-save' else _enable_template(updated, payload.get('id'))
            updated['indicators'][indicator['id']] = indicator
            result = {'indicator': _present_indicator(indicator)}
        elif action == 'indicator-order':
            _sort_indicators(updated, payload)
        elif action == 'record-save':
            record = _measurement(updated, payload)
            updated['records'][record['id']] = record
            result = {'record': _present_record(record)}
        elif action == 'record-delete':
            identifier = _uuid(payload.get('id'))
            _version(updated['records'].get(identifier), payload.get('version'))
            del updated['records'][identifier]
        if updated != profile:
            updated['revision'] += 1
            revision = state.record['revision'] + 1
            state.persist_record({**state.record, 'data': {**data, KEY: updated}, 'revision': revision})
            state.health_only_revisions.append(revision)
        return {**result, 'revision': updated['revision']}
