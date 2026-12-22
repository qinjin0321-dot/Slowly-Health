"""Local journal records and the optional diary-to-habit rule."""

from copy import deepcopy
from datetime import date, datetime, timezone
from math import isfinite
import re
from uuid import UUID, uuid4

import diary_richtext


KEY = 'moodJournal'
LOCAL_MINUTE = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}\Z')
PRESETS = {
    'calm': '平静', 'happy': '开心', 'content': '满足', 'tired': '疲惫',
    'tense': '紧张', 'sad': '低落', 'annoyed': '烦躁', 'hopeful': '期待',
}
MAX_REQUESTS = 128
MAX_TAGS = 128


def _empty():
    return {'schemaVersion': 1, 'entries': {}, 'tags': {}, 'drafts': {}, 'habitId': None,
            'requests': {}, 'habitCredits': {}}


def preserve_existing(incoming, current, *, replace=True):
    """Keep diary data across older projections and normal workbench saves."""
    if replace and KEY in (incoming or {}):
        return incoming
    if KEY in (current or {}):
        return {**(incoming or {}), KEY: current[KEY]}
    if KEY in (incoming or {}):
        return {key: value for key, value in incoming.items() if key != KEY}
    return incoming


def invalidate_draft_tokens(data):
    """Require already open editors to reopen their drafts after a restore."""
    if KEY not in (data or {}):
        return data
    journal = {**data[KEY], 'draftEpoch': uuid4().hex, 'draftTokens': {}}
    return {**data, KEY: journal}


def _text(value, length, message):
    if not isinstance(value, str) or len(value) > length:
        raise ValueError(message)
    try:
        value.encode('utf-8')
    except UnicodeError:
        raise ValueError(message) from None
    return value


def _scale(value, minimum, maximum):
    if value is not None and (type(value) is not int or not minimum <= value <= maximum):
        raise ValueError('请选择有效的心情或精力分数。')
    return value


def _minute(value):
    if not isinstance(value, str) or not LOCAL_MINUTE.fullmatch(value):
        raise ValueError('请选择有效的记录日期和时间。')
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        raise ValueError('请选择有效的记录日期和时间。') from None


def _id(value):
    if not isinstance(value, str) or len(value) not in (32, 36):
        raise ValueError('无效的日记记录标识。')
    try:
        return UUID(value).hex
    except ValueError:
        raise ValueError('无效的日记记录标识。') from None


def _stamp():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


def _tag_names(journal):
    return {**PRESETS, **{key: row['name'] for key, row in journal['tags'].items()}}


def _form(payload, known_tags, *, draft=False):
    if not isinstance(payload, dict):
        raise ValueError('日记的记录格式不正确。')
    tags = payload.get('tagIds', [])
    if (not isinstance(tags, list) or len(tags) > 16
            or any(not isinstance(tag, str) or tag not in known_tags for tag in tags)):
        raise ValueError('请选择已存在的情绪标签（最多 16 个）。')
    title = _text(payload.get('title', ''), 120, '标题最多 120 个字。')
    body = _text(payload.get('body', ''), diary_richtext.MAX_BODY, '日记正文最多 12000 个字。')
    recorded_at = payload.get('recordedAt', '')
    if not draft or recorded_at != '':
        _minute(recorded_at)
    form = {'mood': _scale(payload.get('mood'), 1, 5), 'energy': _scale(payload.get('energy'), 0, 10),
            'title': title if draft else title.strip(), 'body': body, 'tagIds': list(dict.fromkeys(tags)),
            'recordedAt': recorded_at}
    if payload.get('bodyDelta') is not None:
        delta = payload['bodyDelta']
        diary_richtext.text(delta, body)
        if any(op.get('attributes') for op in delta['ops']):
            form['bodyDelta'] = delta
    return form


def _has_content(form):
    return (form['mood'] is not None or form['energy'] is not None or bool(form['title'].strip())
            or bool(form['body'].strip()) or bool(form['tagIds']))


def _validate_metadata(entry):
    for field in ('createdAt', 'updatedAt'):
        value = entry[field]
        if not isinstance(value, str) or datetime.fromisoformat(value).tzinfo is None:
            raise ValueError('日记时间无效。')
    if type(entry['version']) is not int or entry['version'] < 1 or entry['source'] not in ('workbench', 'float'):
        raise ValueError('日记版本无效。')


def validate_journal(journal):
    """Raise a generic error for damaged journal data, without reflecting any text."""
    try:
        if not isinstance(journal, dict) or type(journal.get('schemaVersion')) is not int or journal['schemaVersion'] != 1:
            raise ValueError
        entries, tags, drafts, requests, credits = (
            journal[key] for key in ('entries', 'tags', 'drafts', 'requests', 'habitCredits')
        )
        if any(not isinstance(group, dict) for group in (entries, tags, drafts, requests, credits)):
            raise ValueError
        habit_id = journal['habitId']
        if habit_id is not None and (not isinstance(habit_id, str) or not habit_id):
            raise ValueError
        if len(tags) > MAX_TAGS or len(requests) > MAX_REQUESTS:
            raise ValueError
        for key, tag in tags.items():
            if _id(key) != key or tag['id'] != key or not _text(tag['name'], 32, '').strip():
                raise ValueError
            _validate_metadata(tag)
        names = _tag_names(journal)
        if len({name.casefold() for name in names.values()}) != len(names):
            raise ValueError
        for key, entry in entries.items():
            if _id(key) != key or entry['id'] != key or not _has_content(_form(entry, names)):
                raise ValueError
            _validate_metadata(entry)
        for key, draft in drafts.items():
            if key != 'new' and key not in entries:
                raise ValueError
            _form(draft, names, draft=True)
        tokens = journal.get('draftTokens', {})
        if not isinstance(tokens, dict):
            raise ValueError
        for key, token in tokens.items():
            if (key != 'new' and _id(key) != key) or _id(token) != token:
                raise ValueError
        epoch = journal.get('draftEpoch')
        if epoch is not None and _id(epoch) != epoch:
            raise ValueError
        active_float_draft = journal.get('floatDraftId')
        if active_float_draft is not None and active_float_draft != 'new' and _id(active_float_draft) != active_float_draft:
            raise ValueError
        formats = journal.get('entryFormats', {})
        if not isinstance(formats, dict):
            raise ValueError
        for key, delta in formats.items():
            if _id(key) != key:
                raise ValueError
            diary_richtext.text(delta)
        for request, entry_id in requests.items():
            if _id(request) != request or _id(entry_id) != entry_id:
                raise ValueError
        for day, habit_ids in credits.items():
            if date.fromisoformat(day).isoformat() != day or not isinstance(habit_ids, list) or any(
                not isinstance(habit_id, str) or not habit_id for habit_id in habit_ids
            ):
                raise ValueError
    except (KeyError, TypeError, ValueError, OverflowError):
        raise ValueError('心情日记数据格式不正确，请选择完整且有效的备份。') from None


def _active_habits(data):
    return {habit['id']: habit for habit in data.get('habits', []) if isinstance(habit, dict)
            and isinstance(habit.get('id'), str) and habit['id'] and not habit.get('archived')}


def _habit_number(value):
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0
    return number if isfinite(number) else 0


def _habit_link_mode(habit):
    if habit is None or habit['id'] == 'h1':
        return None
    kind = habit.get('type')
    if kind == 'check' or (kind == 'count' and 0 < _habit_number(habit.get('goal')) <= 100000):
        return kind
    return None


def _credit_habit(data, journal, day):
    habit_id = journal['habitId']
    if habit_id is None or habit_id in journal['habitCredits'].get(day, []):
        return False
    habit = _active_habits(data).get(habit_id)
    mode = _habit_link_mode(habit)
    if mode is None:
        return False
    since = habit.get('since')
    if isinstance(since, str) and day < since:
        return False
    archived_at = habit.get('archivedAt')
    if isinstance(archived_at, str) and archived_at and day >= archived_at:
        return False
    weekday = (date.fromisoformat(day).weekday() + 1) % 7
    frequency = habit.get('freq', 'daily')
    scheduled_days = (1, 2, 3, 4, 5) if frequency == 'workday' else habit.get('week') or ()
    if frequency != 'daily' and (not isinstance(scheduled_days, (list, tuple)) or weekday not in scheduled_days):
        return False
    days = data.get('days', {})
    record = days.get(day, {'habits': [], 'breaks': 0, 'lids': [], 'warm': False})
    values = record.get('values')
    values = values if isinstance(values, dict) else {}
    journal['habitCredits'][day] = [*journal['habitCredits'].get(day, []), habit_id]
    target = 1 if mode == 'check' else _habit_number(habit.get('goal'))
    previous = max(0, _habit_number(values.get(habit_id)))
    if previous >= target:
        return False
    updated = min(target, previous + 1)
    data['days'] = {**days, day: {**record, 'values': {**values, habit_id: updated}}}
    return True


def _versioned_entry(journal, identifier, version):
    entry = journal['entries'].get(_id(identifier))
    if entry is None:
        raise ValueError('这条日记已被移除，请刷新。')
    if type(version) is not int or version != entry['version']:
        raise ValueError('这条日记已被修改，请重新打开后再保存。')
    return entry


def _present_entry(journal, entry):
    delta = journal.get('entryFormats', {}).get(entry['id'])
    if delta is None:
        return entry
    body = entry['body']
    visible = diary_richtext.rebase_plain(delta, body, protect=False)
    return {**entry, 'bodyDelta': visible} if visible is not None else entry


def _guard_draft(journal, identifier, payload, *, required=False):
    if required or 'expectedDraftToken' in payload:
        token = _draft_token(journal, identifier)
        if 'expectedDraftToken' not in payload or payload['expectedDraftToken'] != token:
            raise ValueError('这份草稿已在另一个窗口修改，请重新打开后继续。')


def _renew_draft_token(journal, identifier):
    token = uuid4().hex
    journal.setdefault('draftTokens', {})[identifier] = token
    return token


def _draft_token(journal, identifier):
    return journal.get('draftTokens', {}).get(identifier, journal.get('draftEpoch'))


def _draft_tokens(journal):
    keys = ('new', *journal['entries']) if journal.get('draftEpoch') else journal.get('draftTokens', {})
    return {key: _draft_token(journal, key) for key in keys}


def _with_prior_format(form, payload, prior):
    if 'bodyDelta' not in payload and prior and prior.get('bodyDelta') is not None:
        adjusted = diary_richtext.rebase_plain(prior['bodyDelta'], form['body'])
        if any(op.get('attributes') for op in adjusted['ops']):
            form['bodyDelta'] = adjusted
    return form


def _limited_request(journal, request, identifier):
    if request:
        journal['requests'][request] = identifier
        while len(journal['requests']) > MAX_REQUESTS:
            older = (key for key in journal['requests'] if key != request)
            oldest = min(older, key=lambda key: journal['entries'].get(journal['requests'][key], {}).get('createdAt', ''))
            del journal['requests'][oldest]


def _apply_entry(data, journal, payload, *, quick, floating=False):
    identifier, request = payload.get('id'), payload.get('requestId')
    if floating and identifier == 'new':
        identifier = None
    if request is not None:
        request = _id(request)
        if identifier is None and request in journal['requests']:
            existing = journal['entries'].get(journal['requests'][request])
            if existing is None:
                raise ValueError('本次记录已移除，请重新发起记录。')
            return {'entry': _present_entry(journal, existing), 'habitCredited': False}
    old = _versioned_entry(journal, identifier, payload.get('version')) if identifier is not None else None
    key = old['id'] if old else 'new'
    prior = None if quick else journal['drafts'].get(key) or (_present_entry(journal, old) if old else None)
    if not quick:
        _guard_draft(journal, key, payload, required=floating)
    if quick:
        if payload.get('mood') is None:
            raise ValueError('请选择此刻的心情。')
        payload = {'mood': payload['mood'],
                   'recordedAt': payload.get('recordedAt', datetime.now().isoformat(timespec='minutes'))}
    if floating:
        payload = _float_fields(payload, prior)
    form = _with_prior_format(_form(payload, _tag_names(journal)), payload, prior)
    if not _has_content(form):
        raise ValueError('选一个心情、精力或标签，或者写点文字后保存。')
    if _minute(form['recordedAt']).date() > date.today():
        raise ValueError('记录日期不能晚于今天。')
    now = _stamp()
    new_id = old['id'] if old else uuid4().hex
    delta = form.pop('bodyDelta', None)
    entry = {**form, 'id': new_id, 'createdAt': old['createdAt'] if old else now, 'updatedAt': now,
             'source': old['source'] if old else ('float' if quick or floating else 'workbench'),
             'version': old['version'] + 1 if old else 1}
    journal['entries'][new_id] = entry
    if delta is not None:
        journal.setdefault('entryFormats', {})[new_id] = delta
    elif 'entryFormats' in journal:
        journal['entryFormats'].pop(new_id, None)
    if not quick:
        journal['drafts'].pop(key, None)
        _renew_draft_token(journal, key)
        if journal.get('floatDraftId') == key:
            journal.pop('floatDraftId', None)
    if old is None:
        _limited_request(journal, request, new_id)
    credited = old is None and _credit_habit(data, journal, form['recordedAt'][:10])
    return {'entry': _present_entry(journal, entry), 'habitCredited': credited}


def _draft(journal, payload, *, floating=False):
    identifier = payload.get('id')
    old = None
    if identifier != 'new':
        identifier = _id(identifier)
        old = journal['entries'].get(identifier)
        if old is None:
            raise ValueError('这条日记已被移除，请刷新。')
        if floating or 'expectedDraftToken' in payload or 'version' in payload:
            _versioned_entry(journal, identifier, payload.get('version'))
    _guard_draft(journal, identifier, payload, required=floating)
    current = journal['drafts'].get(identifier)
    prior = current or (_present_entry(journal, old) if old else None)
    value = _float_fields(payload, prior) if floating else payload.get('draft')
    if value is not None:
        value = _with_prior_format(_form(value, _tag_names(journal), draft=True), value, prior)
        if floating and identifier == 'new' and not _has_content(value):
            value = None
    if value != current:
        _renew_draft_token(journal, identifier)
    if value is None:
        journal['drafts'].pop(identifier, None)
        if journal.get('floatDraftId') == identifier:
            journal.pop('floatDraftId', None)
    else:
        journal['drafts'][identifier] = value
        if floating:
            journal['floatDraftId'] = identifier
    if floating:
        return _float_snapshot(journal, identifier)
    return {'draftToken': _draft_token(journal, identifier), 'draft': value}


def _float_fields(payload, prior):
    fields = {key: value for key, value in (prior or {}).items()
              if key in ('mood', 'energy', 'title', 'tagIds', 'recordedAt')}
    fields.update(mood=payload.get('mood'), body=payload.get('body', ''))
    if not fields.get('recordedAt'):
        fields['recordedAt'] = datetime.now().isoformat(timespec='minutes')
    return fields


def _float_snapshot(journal, identifier=None):
    if identifier is None:
        active = journal.get('floatDraftId')
        identifier = active if active in journal['drafts'] else 'new'
    entry = None
    if identifier != 'new':
        identifier = _id(identifier)
        entry = journal['entries'].get(identifier)
        if entry is None:
            raise ValueError('这条日记已被移除，请刷新。')
    draft = journal['drafts'].get(identifier)
    form = draft or entry or {}
    return {'id': identifier, 'version': entry['version'] if entry else None,
            'draftToken': _draft_token(journal, identifier),
            'mood': form.get('mood'), 'body': form.get('body', ''), 'hasDraft': draft is not None}


def _tag(journal, payload):
    identifier = payload.get('id')
    old = None
    if identifier is not None:
        identifier = _id(identifier)
        old = journal['tags'].get(identifier)
        if old is None:
            raise ValueError('只有自定义标签可以改名。')
    if old is None and len(journal['tags']) >= MAX_TAGS:
        raise ValueError('自定义标签已达上限。')
    name = _text(payload.get('name'), 32, '标签名最多 32 个字。').strip()
    if not name:
        raise ValueError('请输入标签名称。')
    if any(name.casefold() == value.casefold() for key, value in _tag_names(journal).items() if key != identifier):
        raise ValueError('这个情绪标签名称已经存在。')
    now = _stamp()
    identifier = identifier or uuid4().hex
    tag = {'id': identifier, 'name': name, 'source': 'workbench', 'preset': False,
           'createdAt': old['createdAt'] if old else now, 'updatedAt': now, 'version': old['version'] + 1 if old else 1}
    journal['tags'][identifier] = tag
    return {'tag': tag}


def operation(state, action, payload):
    if action not in ('list', 'float-open', 'quick', 'save', 'float-save', 'draft', 'float-draft', 'tag', 'config', 'delete'):
        return None
    with state.lock:
        data = {**(state.record['data'] or {})}
        current = data.get(KEY, _empty())
        revision = state.record['revision']
        if action == 'list':
            tags = [{'id': key, 'name': name, 'preset': True} for key, name in PRESETS.items()]
            habits = [{'id': key, 'name': habit.get('n') or key, 'type': habit.get('type'), 'mode': _habit_link_mode(habit)}
                      for key, habit in _active_habits(data).items()]
            return {'entries': [_present_entry(current, entry) for entry in current['entries'].values()],
                    'tags': [*tags, *current['tags'].values()],
                    'drafts': current['drafts'], 'settings': {'habitId': current['habitId']},
                    'habitOptions': habits, 'draftTokens': _draft_tokens(current), 'revision': revision}
        if action == 'float-open':
            return _float_snapshot(current, payload.get('id'))
        state.require_writable()
        journal = deepcopy(current)
        result = {}
        if action in ('quick', 'save', 'float-save'):
            result = _apply_entry(data, journal, payload, quick=action == 'quick', floating=action == 'float-save')
        elif action in ('draft', 'float-draft'):
            result = _draft(journal, payload, floating=action == 'float-draft')
        elif action == 'tag':
            result = _tag(journal, payload)
        elif action == 'config':
            identifier = payload.get('habitId')
            habit = _active_habits(data).get(identifier) if isinstance(identifier, str) else None
            if identifier is not None and _habit_link_mode(habit) is None:
                raise ValueError('请选择一个启用中的勾选型或次数型习惯。')
            journal['habitId'] = identifier
            result = {'settings': {'habitId': identifier}}
        else:
            entry = _versioned_entry(journal, payload.get('id'), payload.get('version'))
            _guard_draft(journal, entry['id'], payload)
            del journal['entries'][entry['id']]
            journal['drafts'].pop(entry['id'], None)
            if journal.get('floatDraftId') == entry['id']:
                journal.pop('floatDraftId', None)
        for catalog in ('entryFormats', 'draftTokens'):
            if catalog in journal:
                metadata = journal[catalog]
                journal[catalog] = {key: item for key, item in metadata.items()
                                    if key in journal['entries'] or (key == 'new' and catalog == 'draftTokens')}
        if current != journal:
            data[KEY] = journal
            revision += 1
            state.persist_record({**state.record, 'data': data, 'revision': revision})
            if not result.get('habitCredited'):
                state.mood_only_revisions.append(revision)
        return {**result, 'revision': revision}
