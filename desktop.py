"""Run the local health app in an independent Windows window."""

import argparse
from contextlib import contextmanager
import ctypes
import errno
from http.server import ThreadingHTTPServer
import os
from pathlib import Path
import threading

from launcher import Handler, State


TITLE = '慢一点 · 桌面练习版'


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
def serve_local(data_dir):
    state = State(local_root=data_dir, updates_enabled=False)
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
            webview.create_window(TITLE, url, width=1140, height=840, min_size=(800, 600))
            webview.start(gui='edgechromium', private_mode=False, storage_path=str(data_dir / 'webview'))
    except AlreadyRunning:
        ctypes.windll.user32.MessageBoxW(None, '桌面练习版已经打开，请切回原窗口。', TITLE, 0x40)
    except Exception as exc:
        ctypes.windll.user32.MessageBoxW(None, f'无法启动桌面练习版。\n\n{exc}', TITLE, 0x10)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
