"""Coordinate Windows desktop versions before they open any personal data."""

from contextlib import contextmanager
import ctypes
from ctypes import wintypes
from dataclasses import asdict, dataclass
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import tempfile
import threading
import time
from uuid import UUID


ISOLATED_ENV = 'SLOWLY_HEALTH_INSTANCE_ISOLATED'
TEST_SCOPE_ENV = 'SLOWLY_HEALTH_INSTANCE_TEST_SCOPE'
START_TIMEOUT = 32
REQUEST_TIMEOUT = 15
EXIT_TIMEOUT = 20
INTERVAL = 0.05
TOKEN = re.compile(r'[0-9a-f]{32}')


class InstanceError(RuntimeError):
    pass


def _kernel():
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.GetProcessTimes.argtypes = (wintypes.HANDLE, *([ctypes.POINTER(wintypes.FILETIME)] * 4))
    kernel.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                ctypes.POINTER(wintypes.DWORD))
    return kernel


def _session():
    session = wintypes.DWORD()
    if not _kernel().ProcessIdToSessionId(os.getpid(), ctypes.byref(session)):
        raise ctypes.WinError(ctypes.get_last_error())
    return session.value


def _local_appdata():
    # The Windows known folder is stable even when a launch script changes the environment.
    folder_id = (ctypes.c_ubyte * 16).from_buffer_copy(UUID('f1b32785-6fba-4fcf-9d55-7b8e7f157091').bytes_le)
    folder = ctypes.c_wchar_p()
    shell = ctypes.WinDLL('shell32')
    ole = ctypes.WinDLL('ole32')
    ole.CoTaskMemFree.argtypes = (ctypes.c_void_p,)
    if shell.SHGetKnownFolderPath(ctypes.byref(folder_id), 0, None, ctypes.byref(folder)) != 0:
        raise InstanceError('无法确定当前 Windows 用户的本地目录。')
    try:
        return Path(folder.value)
    finally:
        ole.CoTaskMemFree(folder)


def control_directory(data_dir, *, isolated=False):
    test_scope = os.environ.get(TEST_SCOPE_ENV) if isolated else None
    if test_scope is not None:
        temporary = Path(tempfile.gettempdir()).resolve()
        try:
            relative = data_dir.resolve().relative_to(temporary)
        except ValueError:
            raise InstanceError('跨版本自动化测试仅支持独立临时数据目录。') from None
        if not TOKEN.fullmatch(test_scope) or len(relative.parts) < 2 or not relative.parts[0].startswith('slowly-r4-instance-'):
            raise InstanceError('跨版本自动化测试仅支持独立临时数据目录。')
        root = temporary / relative.parts[0] / f'instance-coordination-{test_scope}'
    elif isolated:
        root = data_dir / 'instance-coordination'
    else:
        root = _local_appdata() / 'SlowlyHealthInstance'
    return root / f'session-{_session()}'


class WindowsProcess:
    """Retain a process handle so a recycled PID cannot satisfy a handoff."""

    def __init__(self, pid):
        self.kernel = _kernel()
        self.handle = self.kernel.OpenProcess(0x00101000, False, pid)
        if not self.handle:
            if ctypes.get_last_error() == 87:
                raise ProcessLookupError(pid)
            raise ctypes.WinError(ctypes.get_last_error())

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.kernel.CloseHandle(self.handle)

    @property
    def birth(self):
        creation, exit_time, kernel_time, user_time = (wintypes.FILETIME() for _ in range(4))
        if not self.kernel.GetProcessTimes(self.handle, *map(ctypes.byref, (creation, exit_time, kernel_time, user_time))):
            raise ctypes.WinError(ctypes.get_last_error())
        return (creation.dwHighDateTime << 32) | creation.dwLowDateTime

    @property
    def executable(self):
        buffer = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(buffer))
        if not self.kernel.QueryFullProcessImageNameW(self.handle, 0, buffer, ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        return Path(buffer.value)

    def wait(self, seconds):
        result = self.kernel.WaitForSingleObject(self.handle, int(seconds * 1000))
        if result not in (0, 0x102):
            raise ctypes.WinError(ctypes.get_last_error())
        return result == 0


def _canonical(path):
    return os.path.normcase(str(Path(path).resolve()))


def executable_fingerprint(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass(frozen=True)
class LaunchTarget:
    version: str
    channel: str
    executable: str
    profile: str
    fingerprint: str = ''

    @classmethod
    def create(cls, version, channel, executable, profile, *, fingerprint=''):
        return cls(version, channel, str(Path(executable).resolve()), str(Path(profile).resolve()), fingerprint)

    def matches(self, other):
        if (self.version, self.channel, _canonical(self.profile)) != (other.version, other.channel, _canonical(other.profile)):
            return False
        if self.fingerprint or other.fingerprint:
            return bool(self.fingerprint) and self.fingerprint == other.fingerprint
        return _canonical(self.executable) == _canonical(other.executable)

    def label(self):
        return f'{self.channel} {self.version}\n程序：{self.executable}\n数据：{self.profile}'


@dataclass(frozen=True)
class Participant:
    target: LaunchTarget
    pid: int
    birth: int
    token: str


def _read(path):
    try:
        with path.open(encoding='utf-8') as stream:
            return json.loads(stream.read(16384))
    except (FileNotFoundError, UnicodeError, ValueError):
        return None


def _write(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.instance-', delete=False, mode='w',
                                     encoding='utf-8') as stream:
        pending = Path(stream.name)
        try:
            json.dump(data, stream, ensure_ascii=False)
            stream.close()
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)


@contextmanager
def _file_lock(path, wait):
    import msvcrt

    until = time.monotonic() + wait
    with path.open('a+b') as stream:
        while True:
            stream.seek(0)
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError as error:
                if error.errno not in (errno.EACCES, errno.EDEADLK):
                    raise
                if time.monotonic() >= until:
                    yield False
                    return
                time.sleep(INTERVAL)
        try:
            yield True
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


class _Owner:
    def __init__(self, directory, participant):
        self.directory = directory
        self.participant = participant
        self.stop = threading.Event()
        self.thread = None

    def listen(self, wake, quit_cooperatively):
        def receive():
            while not self.stop.is_set():
                for request in self.directory.glob('request-*.json'):
                    self._receive(request, wake, quit_cooperatively)
                self.stop.wait(INTERVAL)

        self.thread = threading.Thread(target=receive, name='slowly-instance-messages', daemon=True)
        self.thread.start()

    def _receive(self, path, wake, quit_cooperatively):
        nonce = path.stem.removeprefix('request-')
        try:
            message = _read(path)
            if (not TOKEN.fullmatch(nonce) or not isinstance(message, dict)
                    or message.get('target') != self.participant.token):
                return
            path.unlink(missing_ok=True)
            if not isinstance(message.get('expires'), (int, float)) or time.time() >= message['expires']:
                return
            callback = {'wake': wake, 'quit': quit_cooperatively}.get(message.get('action'))
            if callback is not None:
                try:
                    accepted = callback() is True
                except Exception:
                    accepted = False
                if time.time() < message['expires']:
                    _write(self.directory / f'reply-{nonce}.json', {'target': self.participant.token, 'accepted': accepted})
        except (OSError, TypeError):
            return

    def close(self):
        self.stop.set()
        if self.thread is not None:
            self.thread.join(2)


class AppInstance:
    def __init__(self, directory, *, process=WindowsProcess):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.process = process
        self.registration = self.directory / 'active.json'
        self.owner_lock = self.directory / 'owner.lock'

    @contextmanager
    def selection(self, timeout=START_TIMEOUT):
        with _file_lock(self.directory / 'selection.lock', timeout) as acquired:
            if not acquired:
                raise InstanceError('另一个慢一点窗口正在处理启动或切换。请稍后再打开。')
            yield

    def last_participant(self):
        raw = _read(self.registration)
        if not isinstance(raw, dict):
            return None
        try:
            target = LaunchTarget(**raw['target'])
            if (not all(isinstance(value, str) and value for value in
                        (target.version, target.channel, target.executable, target.profile))
                    or not isinstance(target.fingerprint, str)):
                return None
            pid, birth, token = raw['pid'], raw['birth'], raw['token']
            if type(pid) is int and pid > 0 and type(birth) is int and birth > 0 and isinstance(token, str) and TOKEN.fullmatch(token):
                return Participant(target, pid, birth, token)
        except (KeyError, TypeError):
            pass
        return None

    def active_participant(self):
        with _file_lock(self.owner_lock, 0) as available:
            if available:
                return None
        active = self.last_participant()
        if active is None:
            raise InstanceError('已打开的慢一点正在启动，请稍后重试。')
        return active

    @contextmanager
    def register(self, target):
        with _file_lock(self.owner_lock, 0) as acquired:
            if not acquired:
                raise InstanceError('另一个慢一点正在运行，请稍后重试。')
            with self.process(os.getpid()) as process:
                participant = Participant(target, os.getpid(), process.birth, secrets.token_hex(16))
            self._discard_expired()
            _write(self.registration, asdict(participant))
            owner = _Owner(self.directory, participant)
            try:
                yield owner
            finally:
                owner.close()

    def _discard_expired(self):
        deadline = time.time() - REQUEST_TIMEOUT - EXIT_TIMEOUT
        for prefix in ('request', 'reply'):
            for path in self.directory.glob(f'{prefix}-*.json'):
                try:
                    if TOKEN.fullmatch(path.stem.removeprefix(f'{prefix}-')) and path.stat().st_mtime < deadline:
                        path.unlink(missing_ok=True)
                except OSError:
                    continue

    def _request(self, participant, process, action):
        nonce = secrets.token_hex(16)
        request = self.directory / f'request-{nonce}.json'
        reply = self.directory / f'reply-{nonce}.json'
        end = time.monotonic() + REQUEST_TIMEOUT
        try:
            _write(request, {'target': participant.token, 'action': action, 'expires': time.time() + REQUEST_TIMEOUT})
            while time.monotonic() < end:
                result = _read(reply)
                if isinstance(result, dict) and result.get('target') == participant.token:
                    return result.get('accepted') is True
                if process.wait(INTERVAL):
                    # The native save-and-quit path may finish as the reply is observed.
                    final = _read(reply)
                    if action == 'quit' and isinstance(final, dict) and final.get('target') == participant.token:
                        return final.get('accepted') is True
                    return None
            return False
        finally:
            request.unlink(missing_ok=True)
            reply.unlink(missing_ok=True)

    def choose(self, target, *, confirm, validating_update=False):
        """Run under selection. Return true only when a new owner may register."""
        participant = self.active_participant()
        if participant is None:
            return True
        if validating_update:
            return False
        try:
            process = self.process(participant.pid)
        except ProcessLookupError:
            return self.active_participant() is None
        with process:
            if process.birth != participant.birth or process.wait(0):
                return self.active_participant() is None
            if participant.target.matches(target):
                result = self._request(participant, process, 'wake')
                if result is None:
                    return self.active_participant() is None
                if not result:
                    raise InstanceError('这次未能唤醒已开启的小浮窗，请从任务栏托盘打开。')
                return False
            if not confirm(participant.target, target):
                return False
            if not self._request(participant, process, 'quit'):
                raise InstanceError('当前版本未确认保存并退出。请检查小浮窗或工作台里的未保存内容后重试。')
            if not process.wait(EXIT_TIMEOUT) or self.active_participant() is not None:
                raise InstanceError('当前版本仍在退出，本次没有启动新版本。请稍后重试。')
        return True
