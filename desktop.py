"""Run the shared local timer and Windows entry points in one process."""
import argparse
from contextlib import contextmanager
import ctypes
import errno
from http.server import ThreadingHTTPServer
import logging
import os
from pathlib import Path
import sys
import threading

from desktop_windows import DesktopWindows, TITLE, background
from launcher import Handler, State
from windows_shell import InstanceWake, enable_per_monitor_dpi

LOG = logging.getLogger(__name__)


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


def _check_updates(state):
    with state.update_lock:
        try:
            state.check_desktop()
        except (OSError, ValueError):
            LOG.info('Startup update check unavailable', exc_info=True)


def main():
    from desktop_update import DesktopUpdater, mark_ready, run_worker, startup_update_permitted

    parser = argparse.ArgumentParser(description=TITLE)
    parser.add_argument('--data-dir', type=Path, help='Use a separate directory for development records')
    parser.add_argument('--no-update-check', action='store_true', help='Suppress the optional startup check')
    parser.add_argument('--desktop-update-worker', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--desktop-update-parent', type=int, help=argparse.SUPPRESS)
    parser.add_argument('--desktop-update-ready', type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    executable = Path(sys.executable) if getattr(sys, 'frozen', False) else None
    if args.desktop_update_worker is not None:
        if executable is None or args.desktop_update_parent is None:
            return 2
        return run_worker(executable, args.desktop_update_worker, args.desktop_update_parent)

    try:
        data_dir = (args.data_dir or Path(os.environ['LOCALAPPDATA']) / 'SlowlyHealthDesktop').resolve()
        data_dir.mkdir(parents=True, exist_ok=True)
        logging.basicConfig(filename=data_dir / 'desktop.log', encoding='utf-8', level=logging.WARNING)
        enable_per_monitor_dpi()
        with InstanceWake(data_dir) as wake:
            try:
                with single_instance(data_dir):
                    if not startup_update_permitted(data_dir, args.desktop_update_ready, executable=executable):
                        return 0
                    updater = DesktopUpdater(data_dir, executable=executable)
                    with desktop_runtime(data_dir, updater, validating_startup=args.desktop_update_ready is not None) as (url, state):
                        import webview

                        webview.settings['ALLOW_DOWNLOADS'] = True
                        ready = None
                        if args.desktop_update_ready is not None and executable is not None:
                            ready = lambda: state.confirm_startup(lambda: mark_ready(executable, args.desktop_update_ready))
                        windows = DesktopWindows(webview, url, state, data_dir, updater=updater, ready=ready)
                        wake.listen(windows.open_timer_float)
                        if updater.auto and not args.no_update_check:
                            background(lambda: _check_updates(state))
                        webview.start(gui='edgechromium', private_mode=False, storage_path=str(data_dir / 'webview'))
                        windows.wait_for_native_shutdown()
            except AlreadyRunning:
                wake.signal()
    except Exception as exc:
        LOG.error('Desktop failed to start (%s)', type(exc).__name__)
        ctypes.windll.user32.MessageBoxW(None, f'无法启动慢一点。\n\n{exc}', TITLE, 0x10)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
