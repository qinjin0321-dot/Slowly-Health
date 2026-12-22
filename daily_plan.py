"""Local daily planning, independent of the reminder and workbench UI."""

from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
import re
from uuid import UUID, uuid4


KEY = 'dailyPlan'
QUADRANTS = ('important-urgent', 'neither', 'important', 'urgent')
DEFAULT_SETTINGS = {'enabled': False, 'start': '08:00', 'end': '09:00', 'version': 1}
PRESET_CARE = {
    'appointment': ('已安排眼科检查', '关注眼表、泪液、睑板腺及眼睑运动'),
    'internal': ('已安排口干相关评估', '向内科医生说明持续眼干与口干'),
}
CARE_ID = re.compile(r'custom:[0-9a-f-]{36}', re.IGNORECASE)
DATE = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}')
CLOCK = re.compile(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]')
MAX_RANGE = 366
QUICK_REQUEST_LIMIT = 128
FLOAT_FIELDS = ('id', 'title', 'quadrant', 'done', 'version')


def empty_plan():
    return {'schemaVersion': 1, 'revision': 0, 'settings': dict(DEFAULT_SETTINGS), 'items': {}, 'careImports': {}}


def preserve_existing(incoming, current, *, replace=True):
    if replace and KEY in (incoming or {}):
        return incoming
    if KEY in (current or {}):
        return {**(incoming or {}), KEY: current[KEY]}
    if KEY in (incoming or {}):
        return {key: value for key, value in incoming.items() if key != KEY}
    return incoming


def refresh_restore_versions(data, current):
    if KEY not in (data or {}):
        return data
    plan = deepcopy(data[KEY])
    old = (current or {}).get(KEY, empty_plan())
    plan['revision'] = max(plan['revision'], old['revision']) + 1
    version = plan['revision'] + 1
    plan['settings']['version'] = version
    for item in plan['items'].values():
        item['version'] = version
    return {**data, KEY: plan}


def plan_settings(data):
    return dict((data or {}).get(KEY, {}).get('settings', DEFAULT_SETTINGS))


def _date(value):
    if isinstance(value, str) and DATE.fullmatch(value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise ValueError('请选择有效的计划日期。')


def _range(payload):
    selected = payload.get('date')
    if selected is not None:
        day = _date(selected).isoformat()
        return day, day
    start = _date(payload['from']) if 'from' in payload else date.today()
    end = _date(payload['to']) if 'to' in payload else start
    if start > end or (end - start).days >= MAX_RANGE:
        raise ValueError('日期范围无效，一次最多查询 366 天。')
    return start.isoformat(), end.isoformat()


def _clock(value, *, optional=False):
    if optional and (value is None or value == ''):
        return None
    if not isinstance(value, str) or not CLOCK.fullmatch(value):
        raise ValueError('请输入有效的时间。')
    return value


def _id(value):
    if isinstance(value, str) and len(value) in (32, 36):
        try:
            return UUID(value).hex
        except ValueError:
            pass
    raise ValueError('计划编号无效，请刷新后重试。')


def _care_id(value):
    return isinstance(value, str) and (value in PRESET_CARE or CARE_ID.fullmatch(value) is not None)


def _quadrant(value):
    if value not in QUADRANTS:
        raise ValueError('请选择一个计划分类。')
    return value


def _flag(value):
    if type(value) is not bool:
        raise ValueError('计划开关格式不正确。')
    return value


def _text(value, size, label):
    if not isinstance(value, str) or len(value) > size:
        raise ValueError(f'{label}最多 {size} 个字。')
    try:
        value.encode('utf-8')
    except UnicodeError:
        raise ValueError(f'{label}包含无法读取的字符。') from None
    return value


def _required_title(value):
    title = _text(value, 100, '计划名称').strip()
    if not title:
        raise ValueError('请填写计划名称。')
    return title


def _now():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


def _checked_version(value):
    return type(value) is int and value > 0


def _settings_values(payload):
    enabled = _flag(payload['enabled'])
    start, end = _clock(payload['start']), _clock(payload['end'])
    if start >= end:
        raise ValueError('计划时段的结束时间应晚于开始时间。')
    return {'enabled': enabled, 'start': start, 'end': end}


def validate_plan(plan):
    """Check portable backups before exposing any stored task data."""
    try:
        if not isinstance(plan, dict):
            raise ValueError
        revision = plan['revision']
        if (type(plan['schemaVersion']) is not int or plan['schemaVersion'] != 1
                or type(revision) is not int or revision < 0
                or not all(isinstance(plan[key], dict) for key in ('settings', 'items', 'careImports'))):
            raise ValueError
        settings = plan['settings']
        _settings_values(settings)
        if not _checked_version(settings['version']) or settings['version'] > revision + 1:
            raise ValueError
        positions = set()
        for key, item in plan['items'].items():
            if (_id(key) != key or item['id'] != key or not _checked_version(item['version'])
                    or item['version'] > revision + 1 or _required_title(item['title']) != item['title']):
                raise ValueError
            _date(item['date'])
            _quadrant(item['quadrant'])
            if _clock(item['time'], optional=True) != item['time']:
                raise ValueError
            _text(item['notes'], 1000, '备注')
            done = _flag(item['done'])
            source = item.get('sourceCareId')
            if 'sourceCareId' in item and not _care_id(source):
                raise ValueError
            completed = item['completedAt']
            if (not done and completed is not None) or (done and completed is None and source is None):
                raise ValueError
            timestamps = [item['createdAt'], item['updatedAt']]
            if completed is not None:
                timestamps.append(completed)
            if any(datetime.fromisoformat(timestamp).utcoffset() != timedelta(0) for timestamp in timestamps):
                raise ValueError
            order = item['order']
            position = (item['date'], item['quadrant'], order)
            if type(order) is not int or order < 1 or position in positions:
                raise ValueError
            positions.add(position)
        for day, imports in plan['careImports'].items():
            _date(day)
            for source, identifier in imports.items():
                task = plan['items'].get(identifier)
                if not _care_id(source) or _id(identifier) != identifier or task and task.get('sourceCareId') != source:
                    raise ValueError
        requests = plan.get('quickRequests', {})
        if not isinstance(requests, dict) or len(requests) > QUICK_REQUEST_LIMIT:
            raise ValueError
        for key, timestamp in requests.items():
            if _id(key) != key or datetime.fromisoformat(timestamp).utcoffset() != timedelta(0):
                raise ValueError
    except (AttributeError, KeyError, OverflowError, TypeError, ValueError):
        raise ValueError('每日计划档案格式不正确，请从有效备份恢复。') from None


def _items(plan, start, end):
    selected = (item for item in plan['items'].values() if start <= item['date'] <= end)
    return sorted(selected, key=lambda item: (item['date'], QUADRANTS.index(item['quadrant']), item['order']))


def _counts(items):
    total = len(items)
    done = sum(item['done'] for item in items)
    return {'total': total, 'done': done, 'remaining': total - done}


def _stats(items):
    by_quadrant = {key: [] for key in QUADRANTS}
    for item in items:
        by_quadrant[item['quadrant']].append(item)
    return {**_counts(items), 'byQuadrant': {key: _counts(rows) for key, rows in by_quadrant.items()}}


def day_stats(data, date_string):
    day = _date(date_string).isoformat()
    return _stats(_items((data or {}).get(KEY, empty_plan()), day, day))


def _append_order(plan, day, quadrant):
    return max((item['order'] for item in plan['items'].values()
                if item['date'] == day and item['quadrant'] == quadrant), default=0) + 1


def _new_item(plan, day, quadrant, title, *, time=None, notes='', done=False):
    now = _now()
    return {'id': uuid4().hex, 'version': 1, 'title': title, 'date': day, 'time': time, 'notes': notes,
            'quadrant': quadrant, 'done': done, 'completedAt': None, 'createdAt': now, 'updatedAt': now,
            'order': _append_order(plan, day, quadrant)}


def _checked_item(plan, payload):
    item = plan['items'].get(_id(payload.get('id')))
    if item is None:
        raise ValueError('这项计划已不存在，请刷新。')
    version = payload.get('version')
    if type(version) is not int or version != item['version']:
        raise ValueError('这项计划已修改，请刷新后重试。')
    return item


def _update(item, changes):
    if all(item[key] == value for key, value in changes.items()):
        return item
    return {**item, **changes, 'version': item['version'] + 1, 'updatedAt': _now()}


def _save_item(plan, payload):
    prior = _checked_item(plan, payload) if payload.get('id') is not None else {}
    day = _date(payload.get('date', prior.get('date'))).isoformat()
    quadrant = _quadrant(payload.get('quadrant', prior.get('quadrant')))
    title = _required_title(payload.get('title', prior.get('title', '')))
    time = _clock(payload.get('time', prior.get('time')), optional=True)
    notes = _text(payload.get('notes', prior.get('notes', '')), 1000, '备注')
    if not prior:
        return _new_item(plan, day, quadrant, title, time=time, notes=notes)
    order = prior['order'] if (day, quadrant) == (prior['date'], prior['quadrant']) else _append_order(plan, day, quadrant)
    return _update(prior, {'date': day, 'quadrant': quadrant, 'title': title, 'time': time, 'notes': notes, 'order': order})


def _next_day(plan, item):
    if item['done']:
        raise ValueError('已完成的计划不能移到明天。')
    try:
        tomorrow = (_date(item['date']) + timedelta(days=1)).isoformat()
    except OverflowError:
        raise ValueError('计划日期已超出范围。') from None
    return _update(item, {'date': tomorrow, 'order': _append_order(plan, tomorrow, item['quadrant'])})


def _reorder(plan, payload):
    day = _date(payload.get('date')).isoformat()
    quadrant = _quadrant(payload.get('quadrant'))
    version = payload.get('revision')
    if type(version) is not int or version != plan['revision']:
        raise ValueError('计划顺序已修改，请刷新后重试。')
    ids = payload.get('ids')
    rows = [item for item in _items(plan, day, day) if item['quadrant'] == quadrant]
    eligible = {item['id'] for item in rows}
    if not isinstance(ids, list) or any(not isinstance(key, str) or key not in eligible for key in ids) or len(set(ids)) != len(ids):
        raise ValueError('只能调整同一天同一分类下的计划顺序。')
    selected = set(ids)
    order = iter(ids)
    for row in rows:
        if row['id'] in selected:
            item = plan['items'][next(order)]
            plan['items'][item['id']] = _update(item, {'order': row['order']})


def _settings(plan, payload):
    settings = plan['settings']
    version = payload.get('version')
    if type(version) is not int or version != settings['version']:
        raise ValueError('计划时段设置已修改，请刷新后重试。')
    values = _settings_values({**settings, **payload})
    if any(settings[key] != value for key, value in values.items()):
        plan['settings'] = {**values, 'version': version + 1}
    return plan['settings']


def _care_text(value, length):
    return value.strip()[:length] if isinstance(value, str) else ''


def _care(data):
    care = data.get('care', {})
    saved = care.get('items', {})
    if not isinstance(saved, dict):
        saved = {}
    for key in dict.fromkeys((*PRESET_CARE, *saved)):
        if not _care_id(key):
            continue
        preset = key in PRESET_CARE
        title, details = PRESET_CARE.get(key, ('', ''))
        item = saved.get(key)
        item = item if isinstance(item, dict) else {}
        title = _care_text(item.get('title'), 80) or title
        if title:
            yield {'id': key, 'title': title, 'details': _care_text(item.get('details'), 800) or details,
                   'done': (care.get(key) if preset else item.get('checked')) is True,
                   'hidden': item.get('archived') is True or item.get('hidden') is True, 'preset': preset}


def _imports_on(plan, day):
    items = {item['sourceCareId']: item['id'] for item in plan['items'].values()
             if item['date'] == day and 'sourceCareId' in item}
    return {**items, **plan['careImports'].get(day, {})}


def _archive(plan, data, day):
    imports = _imports_on(plan, day)
    rows = []
    for item in _care(data):
        identifier = imports.get(item['id'])
        rows.append({**item, 'imported': identifier is not None,
                     'planItemId': identifier if identifier in plan['items'] else None})
    return rows


def _import_care(plan, data, payload):
    day = _date(payload.get('date')).isoformat()
    source = payload.get('id')
    selected = next((item for item in _care(data) if item['id'] == source), None)
    if selected is None:
        raise ValueError('旧提醒原记录已不存在，请刷新。')
    imports = _imports_on(plan, day)
    if source in imports:
        return {'item': plan['items'].get(imports[source]), 'imported': False, 'alreadyImported': True}
    quadrant = _quadrant(payload.get('quadrant', 'neither'))
    item = _new_item(plan, day, quadrant, selected['title'], notes=selected['details'], done=selected['done'])
    item['sourceCareId'] = source
    plan['items'][item['id']] = item
    plan['careImports'].setdefault(day, {})[source] = item['id']
    return {'item': item, 'imported': True, 'alreadyImported': False}


def _persist(state, data, plan, updated):
    if updated != plan:
        updated['revision'] += 1
        revision = state.record['revision'] + 1
        state.persist_record({**state.record, 'data': {**data, KEY: updated}, 'revision': revision})
        state.plan_only_revisions.append(revision)


def revision(data):
    return (data or {}).get(KEY, {}).get('revision', 0)


def float_operation(state, action, payload, *, local_today=date.today):
    if not isinstance(payload, dict) or action not in ('list', 'add', 'complete'):
        raise ValueError('今日待办操作无效。')
    with state.lock:
        day = local_today().isoformat()
        data = state.record['data'] or {}
        plan = data.get(KEY, empty_plan())
        if action == 'add':
            request_id = _id(payload.get('requestId'))
            title = _required_title(payload.get('title'))
            quadrant = _quadrant(payload.get('quadrant', 'important'))
            if request_id not in plan.get('quickRequests', {}) and request_id not in plan['items']:
                state.require_writable()
                updated = deepcopy(plan)
                item = _new_item(updated, day, quadrant, title)
                item['id'] = request_id
                updated['items'][request_id] = item
                requests = {**updated.get('quickRequests', {}), request_id: item['createdAt']}
                recent = sorted(requests.items(), key=lambda row: (row[1], row[0]))[-QUICK_REQUEST_LIMIT:]
                updated['quickRequests'] = dict(recent)
                _persist(state, data, plan, updated)
                plan = updated
        elif action == 'complete':
            task = plan['items'].get(_id(payload.get('id')))
            if task is None or task['date'] != day:
                raise ValueError('今日待办已变化，请刷新后再试。')
            if _flag(payload.get('done')) != task['done']:
                operation(state, 'complete', payload)
                plan = state.record['data'][KEY]
        items = _items(plan, day, day)
        return {'date': day, 'revision': plan['revision'], 'stats': _counts(items),
                'items': [{key: item[key] for key in FLOAT_FIELDS} for item in items]}


def operation(state, action, payload):
    with state.lock:
        data = state.record['data'] or {}
        plan = data.get(KEY, empty_plan())
        if action == 'list':
            start, end = _range(payload)
            items = _items(plan, start, end)
            return {'from': start, 'to': end, 'items': items, 'stats': _stats(items),
                    'settings': plan['settings'], 'revision': plan['revision']}
        if action == 'archive':
            day = _date(payload['date']).isoformat() if 'date' in payload else date.today().isoformat()
            return {'date': day, 'items': _archive(plan, data, day), 'revision': plan['revision']}
        if action not in ('save', 'complete', 'delete', 'reorder', 'move-next', 'settings', 'import-care'):
            return None
        state.require_writable()
        updated = deepcopy(plan)
        result = {}
        if action == 'settings':
            result = {'settings': _settings(updated, payload)}
        elif action == 'import-care':
            result = _import_care(updated, data, payload)
        elif action == 'reorder':
            _reorder(updated, payload)
        elif action == 'save':
            item = _save_item(updated, payload)
            updated['items'][item['id']] = item
            result = {'item': item}
        else:
            item = _checked_item(updated, payload)
            if action == 'delete':
                del updated['items'][item['id']]
            else:
                if action == 'complete':
                    done = _flag(payload.get('done'))
                    if done != item['done']:
                        item = _update(item, {'done': done, 'completedAt': _now() if done else None})
                else:
                    item = _next_day(updated, item)
                updated['items'][item['id']] = item
                result = {'item': item}
        _persist(state, data, plan, updated)
        return {**result, 'revision': updated['revision']}
