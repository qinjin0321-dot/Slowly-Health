"""Run the local health app in an independent Windows window."""

import argparse
from contextlib import contextmanager
import ctypes
import errno
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import threading

from launcher import Handler, State


TITLE = '慢一点 · 桌面练习版'
FLOAT_TITLE = '慢一点 · 悬浮计时'
FLOAT_PAGE = Path(__file__).resolve().parent / 'app' / 'timer-float.html'


class AlreadyRunning(Exception):
    pass


class DesktopWindows:
    def __init__(self, webview, url):
        self._webview = webview
        self._lock = threading.Lock()
        self._opening = False
        self._closing = False
        self._float = None
        self._main = webview.create_window(
            TITLE, url, width=1140, height=840, min_size=(800, 600), js_api=self
        )
        self._main.events.closing += self._close_with_main

    def open_timer_float(self):
        with self._lock:
            if self._closing:
                return False
            if self._opening:
                return True
            existing = self._float
            if existing is None or existing.events.closed.is_set():
                existing = None
                self._opening = True

        if existing is not None:
            existing.restore()
            existing.show()
            return True

        try:
            window = self._webview.create_window(
                FLOAT_TITLE,
                html=FLOAT_PAGE.read_text(encoding='utf-8'),
                width=330,
                height=305,
                min_size=(310, 285),
                on_top=True,
                js_api=TimerFloatBridge(self._main),
            )
            window.events.closed += self._on_float_closed
            with self._lock:
                self._float = window
                closing = self._closing
            if closing:
                window.destroy()
            return not closing
        finally:
            with self._lock:
                self._opening = False

    def _close_with_main(self):
        with self._lock:
            self._closing = True
            window = self._float
        if window is not None and not window.events.closed.is_set():
            window.destroy()

    def _on_float_closed(self, window):
        with self._lock:
            if window is not self._float:
                return
            self._float = None
            closing = self._closing
        if not closing:
            self._main.run_js("window.dispatchEvent(new Event('slowly:timer-float-closed'))")


class TimerFloatBridge:
    def __init__(self, main_window):
        self._main = main_window

    def snapshot(self):
        return self._main.evaluate_js('window.slowlyDesktopTimer?.snapshot() ?? null')

    def command(self, action):
        if action not in ('toggle', 'reset', 'switch'):
            raise ValueError('无法识别的计时操作')
        self._main.run_js(f'window.slowlyDesktopTimer?.command({json.dumps(action)})')

    def show_main(self):
        self._main.restore()
        self._main.show()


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
def serve_local(data_dir):
    state = State(local_root=data_dir, updates_enabled=False, timer_enabled=True)
    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        server.state = state
        server.host = f'127.0.0.1:{server.server_port}'
        thread = threading.Thread(target=server.serve_forever, name='slowly-local-server', daemon=True)
        thread.start()
        try:
            yield f'http://{server.host}/'
        finally:
            server.shutdown()
            thread.join()


def main():
    parser = argparse.ArgumentParser(description=TITLE)
    parser.add_argument('--data-dir', type=Path, help='Use a separate directory for development records')
    args = parser.parse_args()
    try:
        data_dir = args.data_dir or Path(os.environ['LOCALAPPDATA']) / 'SlowlyHealthDesktop'
        with single_instance(data_dir), serve_local(data_dir) as url:
            import webview

            webview.settings['ALLOW_DOWNLOADS'] = True
            DesktopWindows(webview, url)
            webview.start(gui='edgechromium', private_mode=False, storage_path=str(data_dir / 'webview'))
    except AlreadyRunning:
        ctypes.windll.user32.MessageBoxW(None, '桌面练习版已经打开，请切回原窗口。', TITLE, 0x40)
    except Exception as exc:
        ctypes.windll.user32.MessageBoxW(None, f'无法启动桌面练习版。\n\n{exc}', TITLE, 0x10)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
