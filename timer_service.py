"""Desktop timer and its durable transitions, independent of the window runtime."""

from collections import deque
from datetime import datetime
import logging
import math
import threading
import time


DEFAULT_MINUTES = {'work': 30, 'rest': 5}
MAX_MINUTES = {'work': 180, 'rest': 60}
PHASE_LABELS = {'work': '工作', 'rest': '休息'}
LATE_LIMIT_MS = 60_000
ACTIONS = {'start', 'pause', 'toggle', 'reset', 'switch', 'skip'}


def minutes(data, phase):
    raw = (data or {}).get('settings', {}).get(phase, DEFAULT_MINUTES[phase])
    try:
        value = float(raw) if type(raw) in (int, float, str) else 0.0
    except (ValueError, OverflowError):
        value = 0.0
    return int(value) if value.is_integer() and 1 <= value <= MAX_MINUTES[phase] else DEFAULT_MINUTES[phase]


def credit_rest(data, day, *, duration_seconds=None):
    data = {**(data or {})}
    days = {**data.get('days', {})}
    record = {**days.get(day, {'habits': [], 'lids': [], 'warm': False})}
    try:
        previous = float(record.get('breaks', 0))
    except (ValueError, TypeError, OverflowError):
        previous = 0
    count = (previous if math.isfinite(previous) and previous >= 0 else 0) + 1
    record['breaks'] = count
    record['values'] = {**record.get('values', {}), 'h1': count}
    if duration_seconds is not None:
        previous_duration = record.get('timedRestSeconds')
        seconds = previous_duration if type(previous_duration) is int and previous_duration > 0 else 0
        record['timedRestSeconds'] = seconds + duration_seconds
    days[day] = record
    data['days'] = days
    return data


def preserve_rest_durations(incoming, current):
    """Keep completed timer durations authoritative during a workbench save."""
    days = incoming['days']
    measured = {
        day: row['timedRestSeconds']
        for day, row in (current or {}).get('days', {}).items()
        if type(row.get('timedRestSeconds')) is int and row['timedRestSeconds'] > 0
    }
    relevant = measured.keys() | {day for day, row in days.items() if isinstance(row, dict) and 'timedRestSeconds' in row}
    if not relevant:
        return incoming
    days = dict(days)
    for day in relevant:
        original = days.get(day, {})
        if not isinstance(original, dict):
            continue
        row = dict(original)
        if day in measured:
            row['timedRestSeconds'] = measured[day]
        else:
            row.pop('timedRestSeconds', None)
        days[day] = row
    return {**incoming, 'days': days}


def other_phase(phase):
    return 'rest' if phase == 'work' else 'work'


def clock_text(remaining):
    seconds = math.ceil(remaining)
    return f'{seconds // 60:02}:{seconds % 60:02}'


class TimerService:
    def __init__(self, state, *, wall=time.time, monotonic=time.monotonic, interval=0.25):
        self.state = state
        self.wall = wall
        self.monotonic = monotonic
        self.interval = interval
        self.anchor_ms = int(self.wall() * 1000)
        self.anchor_tick = self.monotonic()
        self.restored = False
        self.automatic_writes = deque(maxlen=16)
        self.stop_signal = threading.Event()
        self.worker = None

    def _now(self):
        tick = self.monotonic()
        wall_ms = int(self.wall() * 1000)
        effective = self.anchor_ms + max(0, int((tick - self.anchor_tick) * 1000))
        if wall_ms > effective:
            self.anchor_ms, self.anchor_tick = wall_ms, tick
        return max(wall_ms, effective)

    def _read(self, record=None):
        record = self.state.record if record is None else record
        raw = record.get('timer')
        if raw is None:
            return {
                'phase': 'work', 'remaining': minutes(record['data'], 'work') * 60,
                'deadline': None, 'seq': 0, 'message': '', 'event': None, 'parkedRemaining': None,
            }
        if not isinstance(raw, dict):
            raise ValueError('已有计时记录格式不正确')
        phase = raw.get('phase')
        remaining = raw.get('remaining')
        deadline = raw.get('deadline')
        if deadline == 0 or raw.get('running') is False:
            deadline = None
        seq = raw.get('seq', 0)
        if (
            phase not in ('work', 'rest')
            or type(remaining) not in (int, float)
            or not 0 <= remaining <= 180 * 60
            or (deadline is not None and (type(deadline) not in (int, float) or not 0 < deadline <= 8_640_000_000_000_000))
            or type(seq) is not int or seq < 0
        ):
            raise ValueError('已有计时记录格式不正确')
        event = raw.get('event')
        parked = raw.get('parkedRemaining')
        if type(parked) not in (int, float) or not 0 < parked <= MAX_MINUTES[other_phase(phase)] * 60:
            parked = None
        return {
            **{key: value for key, value in raw.items() if key != 'running'},
            'phase': phase, 'remaining': remaining,
            'deadline': round(deadline) if deadline is not None else None,
            'seq': seq, 'message': str(raw.get('message', ''))[:200],
            'event': event if isinstance(event, dict) else None,
            'parkedRemaining': parked,
        }

    def _set(self, timer, *, credit=None):
        record = {**self.state.record, 'timer': timer}
        if credit is not None:
            record['revision'] += 1
            duration = minutes(record['data'], 'rest') * 60
            record['data'] = credit_rest(record['data'], credit, duration_seconds=duration)
        self.state.persist_record(record)
        if credit is not None:
            self.automatic_writes.append((record['revision'], credit))

    @staticmethod
    def _remaining(timer, now):
        if timer['deadline'] is None:
            return timer['remaining']
        return min(timer['remaining'], max(0, (timer['deadline'] - now) / 1000))

    def _idle(self, timer, phase, remaining=None, *, data=None, message='', event=None):
        seq = timer['seq'] + 1
        data = self.state.record['data'] if data is None else data
        return {
            **timer, 'phase': phase, 'deadline': None, 'seq': seq,
            'remaining': minutes(data, phase) * 60 if remaining is None else remaining,
            'message': message,
            'event': {'id': seq, 'kind': event, 'message': message} if event else timer['event'],
        }

    def _change_phase(self, timer, *, park=None, message='', event=None):
        return {
            **self._idle(timer, other_phase(timer['phase']), timer['parkedRemaining'], message=message, event=event),
            'parkedRemaining': park,
        }

    def _restore(self):
        if self.restored:
            return
        timer = self._read()
        if timer['deadline'] is not None:
            remaining = self._remaining(timer, self._now())
            self._set(self._idle(
                timer, timer['phase'], remaining or None,
                message='上次运行中断，已暂停计时。请手动继续。',
            ))
        self.restored = True

    def _advance(self, now):
        timer = self._read()
        deadline = timer['deadline']
        if deadline is None or now < deadline:
            return timer
        if now - deadline > LATE_LIMIT_MS:
            next_timer = self._idle(
                timer, timer['phase'], message='计时中断较久，请重新开始，本次未自动打卡。',
            )
            self._set(next_timer)
            return next_timer

        if timer['phase'] == 'work':
            message = '工作时间到，请继续护眼休息。' if timer['parkedRemaining'] is not None else '工作时间到，请开始护眼休息。'
            next_timer = self._change_phase(timer, message=message, event='work_complete')
            self._set(next_timer)
        else:
            day = datetime.fromtimestamp(deadline / 1000).date().isoformat()
            next_timer = self._change_phase(timer, message='休息完成，已记录一次。', event='rest_complete')
            self._set(next_timer, credit=day)
        return next_timer

    def _view(self, timer, now):
        data = self.state.record['data'] or {}
        phase = timer['phase']
        duration = minutes(data, phase) * 60
        remaining = self._remaining(timer, now)
        running = timer['deadline'] is not None
        day = datetime.fromtimestamp(now / 1000).date().isoformat()
        if running:
            button = '暂停'
        elif remaining < duration:
            button = '继续'
        else:
            button = '开始休息' if phase == 'rest' else '开始计时'
        return {
            'phase': phase, 'running': running, 'remaining': remaining, 'deadline': timer['deadline'],
            'seq': timer['seq'], 'event': timer['event'], 'status': timer['message'],
            'revision': self.state.record['revision'], 'sound': bool(data.get('settings', {}).get('sound')),
            'clock': clock_text(remaining), 'button': button,
            'progress': max(0, min(100, 100 * (1 - remaining / duration))),
            'next': f"下一阶段：护眼休息 {minutes(data, 'rest')} 分钟" if phase == 'work' else '自然眨眼 · 远眺 · 走动',
            'breaks': data.get('days', {}).get(day, {}).get('breaks', 0),
        }

    def snapshot(self):
        with self.state.lock:
            self._restore()
            now = self._now()
            return self._view(self._advance(now), now)

    def preview(self):
        with self.state.lock:
            return self._view(self._read(), self._now())

    def prepare_data_restore(self, record):
        timer = self._read(record)
        # A backup may contain a running timer. Keep its saved phase and time
        # without replaying an old deadline or awarding a rest on restore.
        return {**timer, 'deadline': None, 'seq': max(timer['seq'], self._read()['seq']) + 1,
                'event': None, 'message': '已从备份恢复，计时暂停。'}

    def command(self, action, seq=None):
        if not isinstance(action, str) or action not in ACTIONS or (seq is not None and type(seq) is not int):
            raise ValueError('计时操作格式不正确')
        with self.state.lock:
            self._restore()
            now = self._now()
            timer = self._advance(now)
            if seq is not None and seq != timer['seq']:
                return self._view(timer, now)
            running = timer['deadline'] is not None
            if action == 'toggle':
                action = 'pause' if running else 'start'

            if action == 'start' and not running:
                duration = minutes(self.state.record['data'], timer['phase']) * 60
                remaining = timer['remaining'] or duration
                next_timer = {
                    **timer, 'remaining': remaining, 'deadline': now + round(remaining * 1000),
                    'seq': timer['seq'] + 1, 'message': '',
                }
            elif action == 'pause' and running:
                next_timer = self._idle(timer, timer['phase'], self._remaining(timer, now))
            elif action == 'switch':
                phase = timer['phase']
                remaining = self._remaining(timer, now)
                duration = minutes(self.state.record['data'], phase) * 60
                park = remaining if 0 < remaining < duration else None
                target_label = PHASE_LABELS[other_phase(phase)]
                target_message = f'可继续{target_label}。' if timer['parkedRemaining'] is not None else f'{target_label}待开始。'
                message = f'已保留{PHASE_LABELS[phase]}剩余 {clock_text(park)}。' if park is not None else ''
                next_timer = self._change_phase(timer, park=park, message=message + target_message)
            elif action == 'skip':
                next_timer = self._change_phase(timer, message=f'已跳过{PHASE_LABELS[timer["phase"]]}。')
            elif action == 'reset':
                next_timer = self._idle(timer, timer['phase'], message='当前阶段已重置。')
            else:
                return self._view(timer, now)

            self._set(next_timer)
            return self._view(next_timer, now)

    def interrupt(self, reason):
        with self.state.lock:
            self._restore()
            timer = self._read()
            now = self._now()
            if timer['deadline'] is not None:
                message = '设备锁屏，计时已暂停。' if reason == 'lock' else '设备进入休眠，计时已暂停。'
                timer = self._idle(timer, timer['phase'], self._remaining(timer, now) or None, message=message)
                self._set(timer)
            return self._view(timer, now)

    def settings_transition(self, data, importing):
        timer = self._read()
        phase = timer['phase']
        previous_data = self.state.record['data']
        parked_phase = other_phase(phase)
        clear_parked = timer['parkedRemaining'] is not None and minutes(data, parked_phase) != minutes(previous_data, parked_phase)
        if importing or clear_parked:
            timer = {**timer, 'parkedRemaining': None}
        if importing or minutes(data, phase) != minutes(previous_data, phase):
            return self._idle(timer, phase, data=data, message='计时时长已更新。')
        if clear_parked:
            return {**timer, 'seq': timer['seq'] + 1, 'message': '另一阶段时长已更新，下次按新时长计时。'}
        return self.state.record.get('timer')

    def rebase_automatic_credits(self, data, revision, journal_only_revisions=()):
        current = self.state.record['revision']
        if type(revision) is not int or not 0 <= revision < current:
            return None
        writes = [(number, day) for number, day in self.automatic_writes if number > revision]
        allowed = {number for number, _ in writes}
        allowed.update(number for number in journal_only_revisions if number > revision)
        if len(allowed) != current - revision:
            return None
        days = []
        for _, day in writes:
            data = credit_rest(data, day)
            days.append(day)
        return data, days

    def _run(self):
        failed = False
        while not self.stop_signal.wait(self.interval):
            try:
                with self.state.lock:
                    self._advance(self._now())
            except (OSError, ValueError) as error:
                if not failed:
                    logging.warning('Could not save a timer transition (%s)', type(error).__name__)
                failed = True
            else:
                failed = False

    def start(self):
        with self.state.lock:
            self._restore()
            if self.worker is not None:
                return
            self._advance(self._now())
            self.stop_signal.clear()
            self.worker = threading.Thread(target=self._run, name='slowly-timer', daemon=True)
            self.worker.start()

    def stop(self):
        self.stop_signal.set()
        worker = self.worker
        if worker is not None:
            worker.join()
        with self.state.lock:
            self.worker = None
            if not self.restored:
                return
            now = self._now()
            timer = self._advance(now)
            if timer['deadline'] is not None:
                self._set(self._idle(
                    timer, timer['phase'], self._remaining(timer, now),
                    message='上次退出时已暂停计时。',
                ))
