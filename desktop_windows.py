"""Present the shared local services in the Windows float and workbench."""
import logging
from pathlib import Path
import threading

from launcher import dump, load
from windows_shell import WindowsShell, foreground_window

TITLE = '慢一点 · 主工作台'
FLOAT_TITLE = '慢一点 · 悬浮计时'
FLOAT_PAGE = Path(__file__).resolve().parent / 'app' / 'timer-float.html'
COLLAPSED_SIZE = (204, 48)
EXPANDED_SIZE = (328, 260)
LOG = logging.getLogger(__name__)


def background(action):
    def run():
        try:
            action()
        except Exception:
            LOG.exception('Desktop background action failed')

    threading.Thread(target=run, daemon=True).start()


def read_placement(path):
    try:
        settings = load(path, {})
    except (OSError, ValueError):
        settings = {}
    if not isinstance(settings, dict):
        settings = {}
    position = settings.get('position')
    if isinstance(position, list) and len(position) == 2 and all(type(v) is int for v in position):
        return tuple(position), settings.get('topmost') is not False
    return None, settings.get('topmost') is not False


class DesktopWindows:
    def __init__(self, webview, url, state, data_dir, *, updater=None, ready=None,
                 shell_factory=WindowsShell):
        self._webview = webview
        self._url = url
        self._state = state
        self._updater = updater
        self._ready = ready
        self._shell_factory = shell_factory
        self._state_file = data_dir / 'desktop-window.json'
        self._position, self._topmost = read_placement(self._state_file)
        self._lock = threading.RLock()
        self._main = None
        self._opening_main = False
        self._shell = None
        self._tray_ready = False
        self._expanded = False
        self._exiting = False
        self._save_task = None
        self._done = threading.Event()
        self._prior_focus = foreground_window()
        self._float = webview.create_window(
            FLOAT_TITLE, html=FLOAT_PAGE.read_text(encoding='utf-8'),
            width=COLLAPSED_SIZE[0], height=COLLAPSED_SIZE[1], min_size=COLLAPSED_SIZE,
            frameless=True, easy_drag=False, resizable=False, focus=False,
            on_top=self._topmost, background_color='#f4f8f4', js_api=TimerFloatBridge(self),
        )
        self._float.events.before_show += self._prepare_float
        self._float.events.loaded += self._float_loaded
        self._float.events.moved += self._moved
        self._float.events.closed += self._done.set

    def _prepare_float(self):
        shell = self._shell_factory(self._float.native)
        shell.make_passive()
        shell.place(self._position, COLLAPSED_SIZE, self._topmost)
        shell.hide_on_user_close(lambda: self._tray_ready and not self._exiting)
        self._shell = shell
        try:
            shell.start_tray((
                ('显示小浮窗', lambda: background(self.open_timer_float)),
                ('打开主工作台', lambda: background(self.show_main)),
                ('隐藏小浮窗', lambda: background(self.hide_float)),
                ('切换置顶', lambda: background(self.toggle_topmost)),
                ('退出慢一点', lambda: background(self.exit_application)),
            ), lambda: background(self.open_timer_float))
            self._tray_ready = True
            shell.watch_system(self._state.interrupt_timer, lambda: background(self._reposition))
        except Exception:
            LOG.exception('Windows tray or system events initialization failed')

    def _float_loaded(self):
        if self._shell is not None:
            previous, self._prior_focus = self._prior_focus, None
            self._shell.invoke(lambda: self._shell.preserve_focus(previous))
        if self._tray_ready:
            background(self._notification_loop)

    def _confirm_healthy_startup(self):
        with self._lock:
            if self._ready is not None:
                self._ready()
                self._ready = None

    def _notification_loop(self):
        initial = self._state.timer_snapshot().get('event')
        last_id = initial['id'] if initial else None
        while not self._done.wait(0.5):
            snapshot = self._state.timer_snapshot()
            event = snapshot.get('event')
            if not event or event['id'] == last_id:
                continue
            last_id = event['id']
            if event['kind'] == 'work_complete':
                self._shell.invoke(lambda: self._shell.notify(event['message']))
            if snapshot.get('sound') and event['kind'] in ('work_complete', 'rest_complete'):
                import winsound

                try:
                    winsound.PlaySound('SystemNotification', winsound.SND_ALIAS | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
                except RuntimeError:
                    LOG.info('Windows notification sound is unavailable')

    def _moved(self, *_):
        with self._lock:
            if self._exiting or self._shell is None:
                return
            if self._save_task is not None:
                self._save_task.cancel()
            self._save_task = threading.Timer(0.35, self._save_position)
            self._save_task.daemon = True
            self._save_task.start()

    def _save_position(self):
        if self._shell is None:
            return

        def save():
            point = self._shell.form.Location
            self._position = (int(point.X), int(point.Y))
            dump(self._state_file, {'position': self._position, 'topmost': self._topmost})

        try:
            self._shell.invoke(save)
        except Exception:
            LOG.exception('Could not save window placement')

    def _reposition(self, size=None):
        shell = self._shell
        if shell is None or self._exiting:
            return

        def apply():
            point = shell.form.Location
            shell.place((int(point.X), int(point.Y)), size, self._topmost)

        shell.invoke(apply)

    def open_timer_float(self):
        if self._exiting or not self._float.events.shown.wait(12) or self._shell is None:
            return False
        self._reposition()
        self._shell.invoke(self._shell.show_float)
        return True

    def hide_float(self):
        if self._exiting or not self._tray_ready:
            return False
        self._shell.invoke(self._shell.hide_float)
        return True

    def set_expanded(self, expanded):
        if not self._exiting and self._shell is not None:
            self._reposition(EXPANDED_SIZE if expanded else COLLAPSED_SIZE)
            self._expanded = expanded
        return self._expanded

    def toggle_topmost(self):
        if not self._exiting and self._shell is not None:
            self._topmost = not self._topmost
            self._reposition()
            self._save_position()
        return self._topmost

    def show_main(self):
        with self._lock:
            if self._exiting:
                return False
            if self._opening_main:
                return True
            existing = self._main
            if existing is None or existing.events.closed.is_set():
                existing = None
                self._opening_main = True

        if existing is not None:
            existing.restore()
            existing.show()
            return True

        try:
            workbench = self._webview.create_window(
                TITLE, self._url, width=1140, height=840, min_size=(800, 600),
                js_api=WorkbenchBridge(self),
            )
            with self._lock:
                self._main = workbench
                exiting = self._exiting
            if exiting:
                workbench.destroy()
            return not exiting
        finally:
            with self._lock:
                self._opening_main = False

    def exit_application(self):
        with self._lock:
            if self._exiting:
                return
            self._exiting = True
            main = self._main
            if self._save_task is not None:
                self._save_task.cancel()

        self._done.set()
        self._save_position()
        if self._shell is not None:
            try:
                self._shell.invoke(self._shell.close)
            except Exception:
                LOG.exception('Could not close Windows shell hooks')
        if main is not None and not main.events.closed.is_set():
            main.destroy()
        if not self._float.events.closed.is_set():
            self._float.destroy()


class TimerFloatBridge:
    def __init__(self, windows):
        self._windows = windows

    def snapshot(self):
        result = self._windows._state.timer_snapshot()
        self._windows._confirm_healthy_startup()
        return {**result, 'expanded': self._windows._expanded, 'topmost': self._windows._topmost}

    def command(self, action, seq=None):
        self._windows._state.timer_command(action, seq)
        return self.snapshot()

    def set_expanded(self, expanded):
        return self._windows.set_expanded(expanded is True)

    def toggle_topmost(self):
        return self._windows.toggle_topmost()

    def hide_float(self):
        return self._windows.hide_float()

    def show_main(self):
        return self._windows.show_main()

    def exit_application(self):
        background(self._windows.exit_application)
        return True


class WorkbenchBridge:
    def __init__(self, windows):
        self._windows = windows

    def open_timer_float(self):
        return self._windows.open_timer_float()

    def apply_desktop_update(self):
        if self._windows._updater is None:
            return False
        self._windows._state.launch_desktop_update()
        background(self._windows.exit_application)
        return True
