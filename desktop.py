"""Run the shared local timer and Windows entry points in one process."""
import argparse
from contextlib import ExitStack, contextmanager
import ctypes
import errno
from http.server import ThreadingHTTPServer
import logging
import os
from pathlib import Path
import sys
import threading

from app_instance import (AppInstance, ISOLATED_ENV, TEST_SCOPE_ENV, InstanceError, LaunchTarget,
                          control_directory, executable_fingerprint)
from desktop_build import DESKTOP_VERSION
from desktop_windows import DesktopWindows, TITLE, background
from launcher import Handler, State
from windows_shell import InstanceWake, enable_per_monitor_dpi

LOG = logging.getLogger(__name__)
SWITCH_TITLE = '慢一点 · 版本切换'


class AlreadyRunning(Exception):
    pass


@contextmanager
def single_instance(data_dir):
    import msvcrt

    data_dir.mkdir(parents=True, exist_ok=True)
    with (data_dir / 'desktop.lock').open('a+b') as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            if exc.errno != errno.EACCES:
                raise
            raise AlreadyRunning from exc
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


@contextmanager
def desktop_runtime(data_dir, updater=None, *, validating_startup=False):
    options = {'local_root': data_dir, 'updates_enabled': False, 'timer_enabled': True, 'shared_timer': True,
               'sqlite_enabled': True, 'validating_startup': validating_startup}
    if updater is not None:
        options['desktop_updater'] = updater
    state = State(**options)
    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        server.state = state
        server.host = f'127.0.0.1:{server.server_port}'
        thread = threading.Thread(target=server.serve_forever, name='slowly-local-server', daemon=True)
        state.start_services()
        thread.start()
        try:
            yield f'http://{server.host}/', state
        finally:
            server.shutdown()
            thread.join()
            state.stop_services()


@contextmanager
def serve_local(data_dir):
    with desktop_runtime(data_dir) as (url, _):
        yield url


def _check_updates(state, stopped):
    updater = state.desktop_updater
    startup = True
    while not stopped.is_set():
        if not updater.auto or state.update_pending:
            stopped.wait(60)
            continue
        if stopped.wait(updater.next_automatic_check(startup=startup)):
            return
        with state.update_lock:
            if stopped.is_set():
                return
            if not updater.auto or state.update_pending or updater.next_automatic_check(startup=startup) > 0:
                continue
            try:
                result = state.check_desktop()
            except (OSError, ValueError):
                LOG.info('Background update check unavailable', exc_info=True)
                result = None
        if result and result.get('confirmed'):
            startup = False
        else:
            stopped.wait(updater.retry_automatic_check())


def confirm_switch(old, new):
    message = f'当前运行\n{old.label()}\n\n将打开\n{new.label()}\n\n确定保存并退出当前版本，再打开所选版本吗？'
    return ctypes.windll.user32.MessageBoxW(None, message, SWITCH_TITLE, 0x124) == 6


def _wait_for_legacy(target, project_root, official_exe):
    from legacy_instances import find_legacy_instances, project_from_executable, wait_for_legacy_exit

    if project_root is None:
        project_root = project_from_executable(target.executable) if getattr(sys, 'frozen', False) else Path(__file__).resolve().parent
    matches = find_legacy_instances(project_root=project_root, exclude_pids=(os.getpid(),),
                                    official_paths=(official_exe,) if official_exe is not None else ())
    return wait_for_legacy_exit(matches, target.label(),
                                prompt=lambda text: ctypes.windll.user32.MessageBoxW(None, text, SWITCH_TITLE, 0x141) == 1)


def _pending_update_is_owned(profile):
    from desktop_update import PENDING, process_alive, read_json

    try:
        reservation = read_json(profile / PENDING)
    except FileNotFoundError:
        return False
    return process_alive(reservation.get('worker')) or process_alive(reservation.get('parent'))


def _previous_update_is_owned(coordinator, *, except_profile=None):
    previous = coordinator.last_participant()
    if previous is None:
        return False
    profile = Path(previous.target.profile)
    return profile != except_profile and _pending_update_is_owned(profile)


def _try_profile_lock(resources, profile):
    try:
        resources.enter_context(single_instance(profile))
        return True
    except AlreadyRunning:
        return False


def main():
    from desktop_update import DesktopUpdater, mark_ready, run_worker, startup_update_permitted

    parser = argparse.ArgumentParser(description=TITLE)
    parser.add_argument('--data-dir', type=Path, help='Use a separate directory for development records')
    parser.add_argument('--no-update-check', action='store_true', help='Suppress the optional startup check')
    parser.add_argument('--desktop-update-worker', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--desktop-update-parent', type=int, help=argparse.SUPPRESS)
    parser.add_argument('--desktop-update-ready', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--isolated-instance', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--launch-legacy', help=argparse.SUPPRESS)
    parser.add_argument('--project-root', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--official-exe', type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    executable = Path(sys.executable) if getattr(sys, 'frozen', False) else None
    if args.desktop_update_worker is not None:
        if executable is None or args.desktop_update_parent is None:
            return 2
        return run_worker(executable, args.desktop_update_worker, args.desktop_update_parent)

    try:
        default_data = (Path(os.environ['LOCALAPPDATA']) / 'SlowlyHealthDesktop').resolve()
        data_dir = (args.data_dir or default_data).resolve()
        isolated = args.isolated_instance or os.environ.get(ISOLATED_ENV) == '1' or TEST_SCOPE_ENV in os.environ
        if isolated and (args.data_dir is None or data_dir == default_data):
            raise InstanceError('隔离测试必须明确使用独立数据目录。')
        if isolated:
            os.environ[ISOLATED_ENV] = '1'
        enable_per_monitor_dpi()
        coordinator = AppInstance(control_directory(data_dir, isolated=isolated))
        if args.launch_legacy is not None:
            from legacy_instances import launch_legacy

            if args.project_root is None or isolated:
                raise InstanceError('请通过项目提供的验收入口打开旧版本。')
            return launch_legacy(args.launch_legacy, args.project_root, coordinator, official_exe=args.official_exe,
                                 pending_worker=lambda: _previous_update_is_owned(coordinator))

        data_dir.mkdir(parents=True, exist_ok=True)
        logging.basicConfig(filename=data_dir / 'desktop.log', encoding='utf-8', level=logging.WARNING)
        channel = '正式版' if executable is not None and data_dir == default_data else '开发预览' if executable is None else '验收预览'
        target = LaunchTarget.create(DESKTOP_VERSION, channel, executable or __file__, data_dir,
                                     fingerprint=executable_fingerprint(executable) if executable is not None else '')
        updating = args.desktop_update_ready is not None
        with ExitStack() as app_lifetime, ExitStack() as profile_lifetime:
            with coordinator.selection():
                if _previous_update_is_owned(coordinator, except_profile=data_dir):
                    if not updating:
                        raise InstanceError('另一个版本正在安装或回退，完成后再打开所选版本。')
                    return 0
                own_profile = _try_profile_lock(profile_lifetime, data_dir)
                if own_profile:
                    if not startup_update_permitted(data_dir, args.desktop_update_ready, executable=executable):
                        return 0
                elif updating or _pending_update_is_owned(data_dir):
                    return 0
                if not coordinator.choose(target, confirm=confirm_switch, validating_update=updating):
                    return 0
                if not isolated and not updating and not _wait_for_legacy(target, args.project_root, args.official_exe):
                    return 0
                if not own_profile:
                    if not _try_profile_lock(profile_lifetime, data_dir):
                        with InstanceWake(data_dir) as wake:
                            wake.signal()
                        return 0
                    if not startup_update_permitted(data_dir, args.desktop_update_ready, executable=executable):
                        return 0
                owner = app_lifetime.enter_context(coordinator.register(target))

            updater = DesktopUpdater(data_dir, executable=executable)
            with InstanceWake(data_dir) as wake:
                with desktop_runtime(data_dir, updater, validating_startup=updating) as (url, state):
                    import webview

                    webview.settings['ALLOW_DOWNLOADS'] = True
                    ready = None
                    if updating and executable is not None:
                        ready = lambda: state.confirm_startup(lambda: mark_ready(executable, args.desktop_update_ready))
                    windows = DesktopWindows(webview, url, state, data_dir, updater=updater, ready=ready)
                    owner.listen(windows.open_timer_float, lambda: not state.update_pending and windows.exit_application(switching=True))
                    wake.listen(windows.open_timer_float)
                    update_stop = threading.Event()
                    if not args.no_update_check:
                        background(lambda: _check_updates(state, update_stop))
                    try:
                        webview.start(gui='edgechromium', private_mode=False, storage_path=str(data_dir / 'webview'))
                        windows.wait_for_native_shutdown()
                    finally:
                        update_stop.set()
    except InstanceError as exc:
        ctypes.windll.user32.MessageBoxW(None, str(exc), SWITCH_TITLE, 0x30)
        return 1
    except Exception as exc:
        LOG.error('Desktop failed to start (%s)', type(exc).__name__)
        ctypes.windll.user32.MessageBoxW(None, f'无法启动慢一点。\n\n{exc}', TITLE, 0x10)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
