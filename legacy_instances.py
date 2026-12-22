"""Recognize pre-protocol Windows desktops without sending them a close signal."""

from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass
import ctypes
from ctypes import wintypes
from functools import lru_cache
import filecmp
from hashlib import sha256
from pathlib import Path
import json
import os
import shutil
import subprocess
import tempfile
import time


EXE_NAME = 'SlowlyHealth.exe'
APP_TITLES = frozenset({
    '慢一点 · 桌面练习版', '慢一点 · P01 桌面预览', '慢一点 · 主工作台', '慢一点 · 悬浮计时',
})
# Exact production EXE digests established by the P02 and P04 GitHub upgrade evidence.
OFFICIAL_RELEASES = {
    '45a47d13c90dda4632b41c5647003e9d232bd57ad137b09bcf8d96c7ef9d5482': '2.4.0',
    'f904128a8a7eb14bcf3c327b47948e26d3f6fea6a7f008d56d5d1cdb9808b96e': '2.4.1',
    '6e0b51f56c6af050a13b15ed770933b5fccd12db2dd0b9b2b468b77166236964': '2.6.0',
}
STAGE_LAYOUT = {
    'p01': ('rev2', None),
    'p02': ('release/desktop-v2.4.0', 'application'),
    'p03': ('acceptance-r2', 'application-r2'),
    'p04': ('acceptance-r4', 'application-r4'),
    'p05': ('acceptance-r3', 'application-r3'),
}
OLDER_LAYOUT = {
    'p01': ('',),
    'p02': ('release/desktop-v2.4.1',),
    'p03': ('acceptance', 'official-2.4.1'),
    'p04': ('acceptance', 'acceptance-r2', 'acceptance-r3', 'acceptance-r4-final', 'acceptance-r4-verified',
            'verified-final'),
    'p05': ('acceptance', 'acceptance-r2'),
}
OLDER_TEMP_LAYOUT = {
    'p03': ('application',),
    'p04': ('application', 'application-r2', 'application-r3'),
    'p05': ('application', 'application-r2'),
}


@dataclass(frozen=True)
class LegacyInstance:
    pid: int
    executable: Path
    label: str
    birth: int | None = None


@dataclass(frozen=True)
class LegacyTarget:
    stage: str
    label: str
    source: Path
    executable: Path
    profile: Path
    no_update_check: bool


def canonical(path):
    return os.path.normcase(str(Path(path).resolve()))


def project_from_executable(path):
    if path is None:
        return None
    for parent in Path(path).resolve().parents:
        if parent.name.casefold() == 'dist' and (parent.parent / 'desktop.py').is_file():
            return parent.parent
    return None


def _known_paths(project_root, temp):
    paths = {}
    if project_root is not None:
        dist = Path(project_root).resolve() / 'dist'
        paths[canonical(dist / EXE_NAME)] = '历史桌面练习版'
        for stage, (package, _) in STAGE_LAYOUT.items():
            for relative in (package, *OLDER_LAYOUT[stage]):
                path = dist / stage.upper() / relative / EXE_NAME
                paths[canonical(path)] = stage.upper() + ' 历史验收版'
    for stage, (_, application) in STAGE_LAYOUT.items():
        if application:
            for relative in (application, *OLDER_TEMP_LAYOUT.get(stage, ())):
                path = temp / ('SlowlyHealth-' + stage.upper()) / relative / EXE_NAME
                paths[canonical(path)] = stage.upper() + ' 历史验收版'
    return paths


@lru_cache(maxsize=24)
def _release_digest(path, size, modified, changed):
    if not 0 < size <= 128 * 1024 * 1024:
        return None
    digest = sha256()
    with Path(path).open('rb') as executable:
        for block in iter(lambda: executable.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def verified_release(executable):
    """Identify only the immutable, previously verified production EXE versions."""
    executable = Path(executable)
    try:
        stamp = executable.stat()
        return OFFICIAL_RELEASES.get(_release_digest(canonical(executable), stamp.st_size,
                                                     stamp.st_mtime_ns, stamp.st_ctime_ns))
    except OSError:
        return None


def resolve_target(stage, project_root, *, official_exe=None, temp=None, localappdata=None):
    project_root = Path(project_root).resolve()
    temp = Path(temp or tempfile.gettempdir()).resolve()
    local = Path(localappdata or os.environ['LOCALAPPDATA']).resolve()
    if stage == 'official':
        profile = local / 'SlowlyHealthDesktop'
        paths = (Path(official_exe),) if official_exe else (
            profile / EXE_NAME, local / 'Programs' / 'SlowlyHealth' / EXE_NAME,
        )
        for path in paths:
            version = verified_release(path)
            if version:
                path = path.resolve()
                return LegacyTarget(stage, '正式版 ' + version, path, path, profile, False)
        raise ValueError('请选择已验证的慢一点正式版 EXE（2.4.0、2.4.1 或 2.6.0）。')
    if stage not in STAGE_LAYOUT:
        raise ValueError('未知的慢一点历史版本。')
    if official_exe is not None:
        raise ValueError('正式版路径只能用于启动正式版。')
    stage_name = stage.upper()
    package, application = STAGE_LAYOUT[stage]
    source = project_root / 'dist' / stage_name / package / EXE_NAME
    root = temp / ('SlowlyHealth-' + stage_name)
    target = root / application / EXE_NAME if application else source
    if not source.is_file() and not (stage == 'p02' and target.is_file()):
        raise FileNotFoundError(f'{stage_name} 历史验收包缺少 {source.name}，请核对原工程归档。')
    return LegacyTarget(stage, stage_name + ' 历史验收版', source, target, root / 'acceptance', stage != 'p02')


class _Entry(ctypes.Structure):
    _fields_ = [
        ('size', wintypes.DWORD), ('usage', wintypes.DWORD), ('pid', wintypes.DWORD),
        ('heap', ctypes.c_size_t), ('module', wintypes.DWORD), ('threads', wintypes.DWORD),
        ('parent', wintypes.DWORD), ('priority', wintypes.LONG), ('flags', wintypes.DWORD),
        ('name', wintypes.WCHAR * 260),
    ]


def _api(dll, name, result, *arguments):
    function = getattr(dll, name)
    function.restype = result
    function.argtypes = arguments
    return function


def _windows_candidates(names):
    """Yield only matching executable names owned by this account in this session."""
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    security = ctypes.WinDLL('advapi32', use_last_error=True)
    handle, dword, boolean = wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL
    create = _api(kernel, 'CreateToolhelp32Snapshot', handle, dword, dword)
    first = _api(kernel, 'Process32FirstW', boolean, handle, ctypes.POINTER(_Entry))
    next_entry = _api(kernel, 'Process32NextW', boolean, handle, ctypes.POINTER(_Entry))
    open_process = _api(kernel, 'OpenProcess', handle, dword, boolean, dword)
    identity = _api(kernel, 'GetCurrentProcess', handle)
    close = _api(kernel, 'CloseHandle', boolean, handle)
    session_of = _api(kernel, 'ProcessIdToSessionId', boolean, dword, ctypes.POINTER(dword))
    image = _api(kernel, 'QueryFullProcessImageNameW', boolean, handle, dword, wintypes.LPWSTR, ctypes.POINTER(dword))
    times = _api(kernel, 'GetProcessTimes', boolean, handle, *([ctypes.POINTER(wintypes.FILETIME)] * 4))
    open_token = _api(security, 'OpenProcessToken', boolean, handle, dword, ctypes.POINTER(handle))
    token_info = _api(security, 'GetTokenInformation', boolean, handle, dword, ctypes.c_void_p, dword, ctypes.POINTER(dword))
    sid_size = _api(security, 'GetLengthSid', dword, ctypes.c_void_p)

    def owner(process):
        token = handle()
        if not open_token(process, 8, ctypes.byref(token)):  # TOKEN_QUERY
            return None
        try:
            size = dword()
            token_info(token, 1, None, 0, ctypes.byref(size))  # TokenUser
            if not size.value:
                return None
            buffer = ctypes.create_string_buffer(size.value)
            if not token_info(token, 1, buffer, size, ctypes.byref(size)):
                return None
            sid = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_void_p))[0]
            return ctypes.string_at(sid, sid_size(sid)) if sid else None
        finally:
            close(token)

    own_owner = owner(identity())
    own_session = dword()
    if not own_owner or not session_of(os.getpid(), ctypes.byref(own_session)):
        raise OSError('无法确认慢一点当前的 Windows 用户或会话。')
    snapshot = create(2, 0)  # TH32CS_SNAPPROCESS
    if snapshot == ctypes.c_void_p(-1).value or not snapshot:
        raise OSError('无法读取当前 Windows 程序列表。')
    try:
        row = _Entry()
        row.size = ctypes.sizeof(row)
        ok = first(snapshot, ctypes.byref(row))
        while ok:
            if row.name.casefold() in names:
                process_session = dword()
                if (session_of(row.pid, ctypes.byref(process_session))
                        and process_session.value == own_session.value):
                    process = open_process(0x1000, False, row.pid)  # PROCESS_QUERY_LIMITED_INFORMATION
                    if process:
                        try:
                            if owner(process) == own_owner:
                                path = ctypes.create_unicode_buffer(32768)
                                length = dword(len(path))
                                stamp = [wintypes.FILETIME() for _ in range(4)]
                                if image(process, 0, path, ctypes.byref(length)) and times(process, *map(ctypes.byref, stamp)):
                                    born = (stamp[0].dwHighDateTime << 32) | stamp[0].dwLowDateTime
                                    yield row.pid, row.parent, Path(path.value), born
                        finally:
                            close(process)
            ok = next_entry(snapshot, ctypes.byref(row))
    finally:
        close(snapshot)


def _own_app_windows(pids):
    user = ctypes.WinDLL('user32', use_last_error=True)
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    enumerate_windows = _api(user, 'EnumWindows', wintypes.BOOL, callback_type, wintypes.LPARAM)
    window_owner = _api(user, 'GetWindowThreadProcessId', wintypes.DWORD, wintypes.HWND,
                        ctypes.POINTER(wintypes.DWORD))
    title = _api(user, 'GetWindowTextW', ctypes.c_int, wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    matches = set()

    @callback_type
    def inspect(window, _):
        pid = wintypes.DWORD()
        window_owner(window, ctypes.byref(pid))
        if pid.value in pids:
            name = ctypes.create_unicode_buffer(160)
            if title(window, name, len(name)) and name.value in APP_TITLES:
                matches.add(pid.value)
        return True

    if pids and not enumerate_windows(inspect, 0):
        raise OSError('无法读取慢一点窗口状态。')
    return matches


def find_legacy_instances(*, project_root=None, exclude_pids=(), official_paths=()):
    """Return only verified old app windows of the current Windows user and session."""
    if os.name != 'nt':
        return ()
    known = _known_paths(project_root, Path(tempfile.gettempdir()))
    names = {EXE_NAME.casefold(), *(Path(path).name.casefold() for path in official_paths)}
    excluded = set(exclude_pids) | {os.getpid()}
    candidates = {pid: (parent, path, birth) for pid, parent, path, birth in _windows_candidates(names)
                  if pid not in excluded}
    windows = _own_app_windows(candidates)
    results = {}
    for pid in sorted(windows):
        parent, path, birth = candidates[pid]
        key = canonical(path)
        version = verified_release(path)
        if version:
            label = '正式版 ' + version
        else:
            label = known.get(key)
        if label is None:
            continue
        results[pid] = LegacyInstance(pid, path, label, birth)
        if parent in candidates and canonical(candidates[parent][1]) == key:
            results[parent] = LegacyInstance(parent, path, label, candidates[parent][2])
    return tuple(results[pid] for pid in sorted(results))


def _message(text, style):
    user = ctypes.WinDLL('user32', use_last_error=True)
    message = _api(user, 'MessageBoxW', ctypes.c_int, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT)
    return message(None, text, '慢一点 · 版本启动', style)


def wait_for_legacy_exit(instances, target_label, *, process_type=None, timeout=20, prompt=None):
    """Ask for the old application's normal tray exit; never send it a quit request."""
    from app_instance import InstanceError, WindowsProcess

    process_type = process_type or WindowsProcess
    prompt = prompt or (lambda text: _message(text, 0x41) == 1)  # MB_OKCANCEL | MB_ICONINFORMATION
    with ExitStack() as handles:
        live = []
        for instance in instances:
            try:
                process = handles.enter_context(process_type(instance.pid))
                if (canonical(process.executable) == canonical(instance.executable)
                        and (instance.birth is None or process.birth == instance.birth) and not process.wait(0)):
                    live.append((instance, process))
            except ProcessLookupError:
                continue
        if not live:
            return True
        versions = '\n'.join(dict.fromkeys(f'{row.label}  {row.executable}' for row, _ in live))
        instructions = (f'当前正在运行：\n{versions}\n\n准备打开：{target_label}\n\n'
                        '请在旧版的任务栏托盘中选择「退出慢一点」，或使用该版本的正常退出入口。'
                        '待旧版退出后点击「确定」继续。点击「取消」保留当前版本。')
        if not prompt(instructions):
            return False
        deadline = time.monotonic() + timeout
        for _, process in live:
            if not process.wait(max(0, deadline - time.monotonic())):
                raise InstanceError('旧版仍在运行，本次未打开新版本。请从托盘正常退出后重试。')
        return True


def _command_lines(pids):
    """Read the command lines only for already identified same-user legacy processes."""
    system_root = Path(os.environ.get('SystemRoot', r'C:\Windows'))
    powershell = system_root / 'System32' / 'WindowsPowerShell' / 'v1.0' / 'powershell.exe'
    conditions = ' OR '.join(f'ProcessId = {int(pid)}' for pid in pids)
    command = ('[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false); '
               f'@(Get-CimInstance -ClassName Win32_Process -Filter \"{conditions}\" '
               '-Property ProcessId,CommandLine -ErrorAction Stop | Select-Object ProcessId,CommandLine) '
               '| ConvertTo-Json -Compress')
    try:
        result = subprocess.run([str(powershell), '-NoProfile', '-NonInteractive', '-Command', command], check=True,
                                capture_output=True, encoding='utf-8', timeout=5, creationflags=subprocess.CREATE_NO_WINDOW)
        rows = json.loads(result.stdout or '[]')
        if isinstance(rows, dict):
            rows = [rows]
        return {row['ProcessId']: row['CommandLine'] for row in rows if isinstance(row.get('CommandLine'), str)}
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        return {}


def _command_args(command):
    shell = ctypes.WinDLL('shell32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    parse = _api(shell, 'CommandLineToArgvW', ctypes.POINTER(ctypes.c_wchar_p), wintypes.LPCWSTR,
                 ctypes.POINTER(ctypes.c_int))
    free = _api(kernel, 'LocalFree', ctypes.c_void_p, ctypes.c_void_p)
    size = ctypes.c_int()
    argv = parse(command, ctypes.byref(size))
    if not argv:
        return []
    try:
        return [argv[index] for index in range(size.value)]
    finally:
        free(argv)


def _runtime_profile(command):
    arguments = _command_args(command)
    if not arguments or any(arg.startswith('--desktop-update-') for arg in arguments[1:]):
        return None
    values = []
    for index, part in enumerate(arguments[1:], start=1):
        if part == '--data-dir':
            if index + 1 >= len(arguments):
                return None
            values.append(arguments[index + 1])
        elif part.startswith('--data-dir='):
            values.append(part.split('=', 1)[1])
    if len(values) > 1:
        return None
    if values:
        path = Path(values[0])
        # A relative argument uses that process's working directory, not ours.
        return path if path.is_absolute() else None
    return Path(os.environ['LOCALAPPDATA']) / 'SlowlyHealthDesktop'


def _same_legacy_target(instances, target):
    if not instances or any(canonical(row.executable) != canonical(target.executable) for row in instances):
        return False
    commands = _command_lines([row.pid for row in instances])
    for row in instances:
        command = commands.get(row.pid)
        profile = _runtime_profile(command) if command else None
        if profile is not None and canonical(profile) == canonical(target.profile):
            return True
    return False


def _prepare_target(target):
    from desktop_update import atomic_copy

    if target.executable != target.source:
        exists = target.executable.is_file()
        if not exists or (target.stage in ('p04', 'p05') and not filecmp.cmp(target.source, target.executable, shallow=False)):
            target.executable.parent.mkdir(parents=True, exist_ok=True)
            atomic_copy(target.source, target.executable)
    if target.stage in ('p03', 'p04', 'p05'):
        fixture = target.source.with_name('health.json')
        folder = target.profile / 'data'
        if fixture.is_file() and not any((folder / name).exists() for name in ('health.sqlite3', 'health.json')):
            folder.mkdir(parents=True, exist_ok=True)
            try:
                with (folder / 'health.json').open('xb') as output, fixture.open('rb') as source:
                    shutil.copyfileobj(source, output)
            except FileExistsError:
                pass


def launch_legacy(stage, project_root, coordinator, *, official_exe=None, confirm=None, pending_worker=None):
    """In the shared startup gate, choose and open one trusted historical build."""
    from app_instance import InstanceError, LaunchTarget
    from desktop_update import fresh_process_env
    from windows_shell import InstanceWake

    selected = resolve_target(stage, project_root, official_exe=official_exe)
    target = LaunchTarget.create(selected.label, '历史入口', selected.executable, selected.profile)
    if confirm is None:
        def confirm(old, new):
            return _message(f'当前打开：\n{old.label()}\n\n即将打开：\n{new.label()}\n\n'
                            '是否保存并退出当前版本，然后切换？', 0x41) == 1

    def discover():
        paths = (selected.executable,) if stage == 'official' else ()
        return find_legacy_instances(project_root=project_root, official_paths=paths)

    with coordinator.selection():
        if pending_worker is not None and pending_worker():
            raise InstanceError('另一个版本正在安装或回退，完成后再打开所选版本。')
        incumbents = discover()
        same = _same_legacy_target(incumbents, selected)
        if incumbents and not same:
            if not wait_for_legacy_exit(incumbents, selected.label) or discover():
                return 0
        if not coordinator.choose(target, confirm=confirm):
            return 0
        if same:
            with InstanceWake(selected.profile) as wake:
                wake.signal()
            return 0
        _prepare_target(selected)
        arguments = [str(selected.executable)]
        if stage != 'official':
            arguments.extend(('--data-dir', str(selected.profile)))
        if selected.no_update_check:
            arguments.append('--no-update-check')
        process = subprocess.Popen(arguments, cwd=selected.executable.parent, env=fresh_process_env(), close_fds=True)
        deadline = time.monotonic() + 22
        while time.monotonic() < deadline:
            if any(canonical(row.executable) == canonical(selected.executable) for row in discover()):
                return 0
            if process.poll() is not None:
                raise InstanceError('旧版程序已退出，未能打开所选版本。')
            time.sleep(0.2)
        raise InstanceError('旧版尚未显示窗口。请检查任务栏托盘，本次启动未确认完成。')
