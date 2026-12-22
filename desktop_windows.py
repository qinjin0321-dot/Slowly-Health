"""Present the shared local services in the Windows float and workbench."""
import json
import logging
from pathlib import Path
import re
import threading

from launcher import dump, load
from windows_shell import WindowsShell, foreground_window

TITLE = '慢一点 · 主工作台'
FLOAT_TITLE = '慢一点 · 悬浮计时'
FLOAT_PAGE = Path(__file__).resolve().parent / 'app' / 'timer-float.html'
COLLAPSED_SIZE = (204, 48)
EXPANDED_SIZE = (328, 260)
MOOD_EDITOR_SIZE = (328, 388)
MOOD_ENTRY_KEY = re.compile('[0-9a-f]{32}\\Z')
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
        self._checking_main_close = False
        self._allow_main_close = False
        self._shell = None
        self._tray_ready = False
        self._expanded = False
        self._mood_editing = False
        self._mood_placement = None
        self._task_editing = False
        self._exiting = False
        self._save_task = None
        self._done = threading.Event()
        self._exit_complete = threading.Event()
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
        shell.hide_on_user_close(lambda: self._tray_ready and not self._exiting,
                                 lambda: background(self.hide_float))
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
            if self._state.claim_planning_reminder():
                self._shell.invoke(lambda: self._shell.notify('现在是你设定的规划时段，可以查看今日日程。'))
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
        self._close_task_view()
        if self._mood_editing:
            if not self.flush_float_draft():
                return False
            self.set_mood_editing(False)
            self._float.run_js('window.resetFloatMoodView?.()')
        self._shell.invoke(self._shell.hide_float)
        return True

    def set_expanded(self, expanded):
        if not self._exiting and self._shell is not None:
            self._expanded = expanded
            if not expanded and self._task_editing:
                self.set_task_editing(False)
            if not expanded and self._mood_editing:
                self.set_mood_editing(False)
            else:
                self._reposition(EXPANDED_SIZE if expanded else COLLAPSED_SIZE)
        return self._expanded

    def set_mood_editing(self, enabled):
        if self._shell is None or self._exiting or (enabled and (not self._expanded or self._task_editing)):
            return False
        if self._mood_editing == enabled:
            return True

        def resize():
            shell = self._shell
            point = shell.form.Location
            position = (int(point.X), int(point.Y))
            if enabled:
                shell.place(position, MOOD_EDITOR_SIZE, self._topmost)
                resized = shell.form.Location
                self._mood_placement = (position, (int(resized.X), int(resized.Y)))
            else:
                anchor, resized_position = self._mood_placement or (None, None)
                if position == resized_position:
                    position = anchor
                shell.place(position, EXPANDED_SIZE if self._expanded else COLLAPSED_SIZE, self._topmost)
                self._mood_placement = None
            shell.set_editor_input(enabled)

        self._shell.invoke(resize)
        self._mood_editing = enabled
        return True

    def set_task_editing(self, enabled):
        shell = self._shell
        if shell is None or self._exiting or (enabled and (not self._expanded or self._mood_editing)):
            return False
        if self._task_editing != enabled:
            shell.invoke(lambda: shell.set_editor_input(enabled))
            self._task_editing = enabled
        return True

    def _close_task_view(self):
        if self._task_editing and self.set_task_editing(False):
            self._float.run_js('window.resetFloatTaskView?.()')

    def toggle_topmost(self):
        if not self._exiting and self._shell is not None:
            self._topmost = not self._topmost
            self._reposition()
            self._save_position()
        return self._topmost

    def show_main(self, *, mood=False, key='new'):
        self._close_task_view()
        fragment = ''
        if mood:
            fragment = '#mood' if key == 'new' else '#mood/' + key
        with self._lock:
            if self._exiting:
                return False
            if self._opening_main:
                return not mood
            existing = self._main
            if existing is None or existing.events.closed.is_set():
                existing = None
                self._opening_main = True

        if existing is not None:
            existing.restore()
            existing.show()
            if mood:
                existing.run_js(f'window.openMoodJournal?.({json.dumps(key)})' if key != 'new' else 'window.openMoodJournal?.()')
            return True

        try:
            workbench = self._webview.create_window(
                TITLE, self._url + fragment, width=1140, height=840, min_size=(800, 600),
                js_api=WorkbenchBridge(self),
            )
            workbench.events.closing += lambda: self._on_main_closing(workbench)
            with self._lock:
                self._main = workbench
                exiting = self._exiting
            if exiting:
                workbench.destroy()
            return not exiting
        finally:
            with self._lock:
                self._opening_main = False

    def _on_main_closing(self, workbench):
        with self._lock:
            if self._exiting or self._allow_main_close or not workbench.events.loaded.is_set():
                return True
            if self._checking_main_close:
                return False
            self._checking_main_close = True
        # The Windows closing callback runs on the WebView's UI thread.
        background(lambda: self._flush_and_close_main(workbench))
        return False

    def _flush_and_close_main(self, workbench):
        try:
            if not self.flush_workbench(workbench):
                return
            with self._lock:
                self._allow_main_close = True
            workbench.destroy()
        finally:
            with self._lock:
                self._allow_main_close = False
                self._checking_main_close = False

    def flush_workbench(self, workbench=None, *, switching=False):
        if workbench is None:
            with self._lock:
                workbench = self._main
        if workbench is None or workbench.events.closed.is_set() or not workbench.events.loaded.is_set():
            return True
        script = 'window.flushDesktopSwitch?.() ?? false' if switching else 'window.flushMoodDraft?.() ?? true'
        result = workbench.evaluate_js(script)
        ready = result is True if switching else result is not False
        if not ready:
            workbench.restore()
            workbench.show()
        return ready

    def flush_float_draft(self):
        if not self._mood_editing or self._float.events.closed.is_set():
            return True
        finished = threading.Event()
        result = []

        def receive(value):
            result.append(value is True)
            finished.set()

        self._float.evaluate_js('Promise.resolve(window.flushFloatMoodDraft?.() ?? false)', callback=receive)
        return finished.wait(6) and result[0]

    def exit_application(self, *, switching=False):
        with self._lock:
            if self._exiting:
                return True
        if not self.flush_float_draft() or not self.flush_workbench(switching=switching):
            return False
        with self._lock:
            if self._exiting:
                return True
            if switching:
                self._state.timer_command('pause')
            self._exiting = True
            main = self._main
            save_task = self._save_task
            if save_task is not None:
                save_task.cancel()

        try:
            self._done.set()
            if save_task is not None:
                save_task.join(timeout=2)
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
        finally:
            self._exit_complete.set()
        return True

    def wait_for_native_shutdown(self):
        # Closing the last WinForms window ends the UI loop before its caller returns.
        if self._exiting and not self._exit_complete.wait(8):
            LOG.warning('The Windows window disposal did not finish before the shutdown timeout')


class TimerFloatBridge:
    def __init__(self, windows):
        self._windows = windows

    def snapshot(self):
        state = self._windows._state
        result = state.timer_snapshot()
        self._windows._confirm_healthy_startup()
        expanded = self._windows._expanded
        if expanded:
            result = {**result, 'moodCount': state.mood_count_today(), 'planRevision': state.float_plan_revision()}
        return {**result, 'expanded': expanded, 'topmost': self._windows._topmost}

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

    def show_mood_journal(self, key='new'):
        if not isinstance(key, str) or (key != 'new' and not MOOD_ENTRY_KEY.fullmatch(key)):
            return False
        return self._windows.show_main(mood=True, key=key)

    def record_mood(self, mood, request_id):
        result = self._windows._state.mood_operation('quick', {'mood': mood, 'requestId': request_id})
        return {'id': result['entry']['id']}

    def set_mood_editing(self, enabled):
        return self._windows.set_mood_editing(enabled is True)

    def set_task_editing(self, enabled):
        return self._windows.set_task_editing(enabled is True)

    def mood_editor(self, action, payload):
        if action not in ('float-open', 'float-draft', 'float-save') or not isinstance(payload, dict):
            return {'ok': False, 'error': '无法打开这条日记。'}
        try:
            result = self._windows._state.mood_operation(action, payload)
        except ValueError as error:
            return {'ok': False, 'error': str(error)}
        except OSError:
            return {'ok': False, 'error': '本机暂时无法读写日记，请检查数据目录后重试。'}
        if action == 'float-save':
            result = {'id': result['entry']['id']}
        return {'ok': True, 'data': result}

    def plan(self, action, payload):
        if action not in ('list', 'add', 'complete') or not isinstance(payload, dict):
            return {'ok': False, 'error': '今日待办操作不正确。'}
        try:
            result = self._windows._state.float_plan_operation(action, payload)
        except ValueError as error:
            return {'ok': False, 'error': str(error)}
        except OSError:
            return {'ok': False, 'error': '暂时无法读写今日待办，请检查数据目录后重试。'}
        return {'ok': True, 'data': result}

    def exit_application(self):
        background(self._windows.exit_application)
        return True


class WorkbenchBridge:
    def __init__(self, windows):
        self._windows = windows

    def open_timer_float(self):
        return self._windows.open_timer_float()

    def open_data_folder(self):
        state = self._windows._state
        if state.data_management is None:
            return False
        import os

        os.startfile(state.data.parent.parent)
        return True

    def apply_desktop_update(self):
        if self._windows._updater is None or not self._windows.flush_float_draft() or not self._windows.flush_workbench():
            return False
        self._windows._state.launch_desktop_update()
        background(self._windows.exit_application)
        return True
