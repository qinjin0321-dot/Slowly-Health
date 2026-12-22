"""Validate the supported subset of Quill's text-only document format."""

import re


MAX_BODY = 12000
FORMAT_ERROR = '日记排版格式不受支持，请在工作台中整理后再保存。'
PLAIN_EDIT_CONFLICT = '这次修改跨越了不同的排版，请到工作台编辑这段正文。'
INLINE_FLAGS = frozenset(('bold', 'italic', 'underline', 'strike'))
LINE_ATTRIBUTES = frozenset(('align', 'indent', 'header', 'blockquote', 'list'))
COLOR_HEX = re.compile(r'#(?:[0-9a-f]{3}|[0-9a-f]{6})\Z', re.IGNORECASE)
COLOR_RGB = re.compile(r'rgb\(\s*([0-9]{1,3}),\s*([0-9]{1,3}),\s*([0-9]{1,3})\s*\)\Z')
PIXELS = re.compile(r'(?:[1-3][0-9]|4[0-8])px\Z')


def _valid_color(value):
    if not isinstance(value, str) or len(value) > 30:
        return False
    if COLOR_HEX.fullmatch(value):
        return True
    match = COLOR_RGB.fullmatch(value)
    return match is not None and all(int(channel) <= 255 for channel in match.groups())


def _valid_attribute(key, value):
    if key in INLINE_FLAGS or key == 'blockquote':
        return value is True
    if key in ('color', 'background'):
        return _valid_color(value)
    if key == 'size':
        return isinstance(value, str) and (value in ('small', 'large', 'huge') or PIXELS.fullmatch(value))
    if key == 'align':
        return value in ('center', 'right', 'justify')
    if key == 'indent':
        return type(value) is int and 1 <= value <= 8
    if key == 'header':
        return type(value) is int and 1 <= value <= 6
    if key == 'list':
        return value in ('ordered', 'bullet', 'checked', 'unchecked')
    return False


def text(delta, body=None):
    """Validate a document and return its searchable text without its terminal newline."""
    if not isinstance(delta, dict) or set(delta) != {'ops'}:
        raise ValueError(FORMAT_ERROR)
    ops = delta['ops']
    if not isinstance(ops, list) or not 0 < len(ops) <= MAX_BODY + 1:
        raise ValueError(FORMAT_ERROR)
    parts, length = [], 0
    for op in ops:
        if not isinstance(op, dict) or 'insert' not in op or not set(op) <= {'insert', 'attributes'}:
            raise ValueError(FORMAT_ERROR)
        insert = op['insert']
        if not isinstance(insert, str) or not insert or '\r' in insert or '\x00' in insert:
            raise ValueError(FORMAT_ERROR)
        try:
            insert.encode('utf-8')
        except UnicodeError:
            raise ValueError(FORMAT_ERROR) from None
        length += len(insert)
        if length > MAX_BODY + 1:
            raise ValueError(FORMAT_ERROR)
        attributes = op.get('attributes', {})
        if not isinstance(attributes, dict) or not all(_valid_attribute(key, value) for key, value in attributes.items()):
            raise ValueError(FORMAT_ERROR)
        if LINE_ATTRIBUTES.intersection(attributes) and insert.strip('\n'):
            raise ValueError(FORMAT_ERROR)
        if len({'header', 'list', 'blockquote'}.intersection(attributes)) > 1:
            raise ValueError(FORMAT_ERROR)
        parts.append(insert)
    searchable = ''.join(parts)
    if not searchable.endswith('\n') or (body is not None and searchable[:-1] != body):
        raise ValueError(FORMAT_ERROR)
    return searchable[:-1]


def _append(ops, insert, attributes):
    if not insert:
        return
    if ops and ops[-1].get('attributes', {}) == attributes:
        ops[-1]['insert'] += insert
    else:
        op = {'insert': insert}
        if attributes:
            op['attributes'] = attributes
        ops.append(op)


def _span_format(delta, index):
    if index < 0:
        return {}
    for op in delta['ops']:
        insert = op['insert']
        if index < len(insert):
            if insert[index] == '\n':
                return {}
            return op.get('attributes', {})
        index -= len(insert)
    return {}


def rebase_plain(delta, body, *, protect=True):
    """Preserve untouched formatting while applying a plain-text editor's change."""
    if delta is None:
        return None
    old = text(delta)
    if old == body:
        return delta
    if '\r' in body or '\x00' in body:
        if protect:
            raise ValueError(PLAIN_EDIT_CONFLICT)
        return None
    start = 0
    while start < min(len(old), len(body)) and old[start] == body[start]:
        start += 1
    tail = 0
    while tail < min(len(old), len(body)) - start and old[-tail - 1] == body[-tail - 1]:
        tail += 1
    end = len(old) - tail
    chunks = [[], [], []]
    offset = 0
    for op in delta['ops']:
        insert = op['insert']
        position = offset + len(insert)
        attrs = op.get('attributes', {})
        _append(chunks[0], insert[:max(0, start - offset)], attrs)
        _append(chunks[1], insert[max(0, start - offset):max(0, end - offset)], attrs)
        _append(chunks[2], insert[max(0, end - offset):], attrs)
        offset = position
    middle = body[start:len(body) - tail]
    removed = chunks[1]
    if middle and removed and (len(removed) > 1 or LINE_ATTRIBUTES.intersection(removed[0].get('attributes', {}))):
        if protect:
            raise ValueError(PLAIN_EDIT_CONFLICT)
        style = {}
    else:
        style = removed[0].get('attributes', {}) if removed else _span_format(delta, start - 1)
    terminal_style = {}
    if start == len(old) and '\n' in middle:
        # Move the old paragraph's terminal style to its newly inserted boundary.
        terminal_style = {key: value for key, value in chunks[2][-1].get('attributes', {}).items()
                          if key in LINE_ATTRIBUTES}
        chunks[2] = [{'insert': '\n'}]
    for i, line in enumerate(middle.split('\n')):
        if i:
            _append(chunks[0], '\n', terminal_style if i == 1 else {})
            if start == len(old):
                style = {}
        _append(chunks[0], line, style)
    for op in chunks[2]:
        _append(chunks[0], op['insert'], op.get('attributes', {}))
    result = {'ops': chunks[0]}
    text(result, body)
    return result
