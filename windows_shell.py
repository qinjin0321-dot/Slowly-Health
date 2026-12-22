"""Windows placement, notification area, and same-session wake signal."""

import ctypes
from ctypes import wintypes
import hashlib
import os
from pathlib import Path
import threading


WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
GWL_EXSTYLE = -20
SWP_NOACTIVATE = 0x0010
SWP_NOZORDER = 0x0004
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_FRAMECHANGED = 0x0020
SW_SHOWNOACTIVATE = 4
SW_HIDE = 0
APPLICATION_ICON = Path(__file__).resolve().parent / 'installer' / 'SlowlyHealth.ico'


def fit_position(position, size, areas, margin=16):
    """Fit physical screen coordinates to a current monitor's usable rectangle."""
    if not areas:
        return position or (margin, margin)
    width, height = size
    if position is None:
        left, top, right, bottom = areas[0]
        return max(left, right - width - margin), max(top, bottom - height - margin)

    x, y = position

    def clamp(area):
        left, top, right, bottom = area
        return min(max(x, left), max(left, right - width)), min(max(y, top), max(top, bottom - height))

    return min(map(clamp, areas), key=lambda point: (point[0] - x) ** 2 + (point[1] - y) ** 2)


def enable_per_monitor_dpi():
    try:
        configure = ctypes.windll.user32.SetProcessDpiAwarenessContext
        configure.argtypes = [ctypes.c_void_p]
        configure.restype = wintypes.BOOL
        configure(ctypes.c_void_p(-4))  # Per-monitor v2, before creating a form.
    except AttributeError:
        pass  # pywebview supplies the system-DPI fallback on older Windows.


def foreground_window():
    if os.name != 'nt':
        return None
    foreground = ctypes.windll.user32.GetForegroundWindow
    foreground.restype = wintypes.HWND
    return foreground()


class InstanceWake:
    """An auto-reset event scoped by Windows session and canonical data directory."""

    def __init__(self, data_dir):
        self._kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        create = self._kernel.CreateEventW
        create.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
        create.restype = wintypes.HANDLE
        key = hashlib.sha256(os.path.normcase(str(data_dir.resolve())).encode('utf-8')).hexdigest()
        self._handle = create(None, False, False, 'Local\\SlowlyHealth-' + key)
        if not self._handle:
            raise ctypes.WinError(ctypes.get_last_error())
        self._kernel.SetEvent.argtypes = [wintypes.HANDLE]
        self._kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self._kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        self._kernel.WaitForSingleObject.restype = wintypes.DWORD
        self._stop = threading.Event()
        self._thread = None

    def signal(self):
        if not self._kernel.SetEvent(self._handle):
            raise ctypes.WinError(ctypes.get_last_error())

    def listen(self, callback):
        def wait():
            while not self._stop.is_set():
                result = self._kernel.WaitForSingleObject(self._handle, 200)
                if result == 0 and not self._stop.is_set():
                    callback()
                elif result != 258:
                    return

        self._thread = threading.Thread(target=wait, name='desktop-wake', daemon=True)
        self._thread.start()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self._stop.set()
        if self._thread:
            self._thread.join()
        self._kernel.CloseHandle(self._handle)


class WindowsShell:
    def __init__(self, form):
        from System import Action
        from System.Windows.Forms import ContextMenuStrip, FormStartPosition, MouseButtons, NotifyIcon, Screen, ToolStripMenuItem

        self.form = form
        self._action = Action
        self._screen = Screen
        self._notify_icon = NotifyIcon
        self._menu_type = ContextMenuStrip
        self._menu_item = ToolStripMenuItem
        self._manual_position = FormStartPosition.Manual
        self._icon = None
        self._left_button = MouseButtons.Left
        self._tray = None
        self._menu = None
        self._system_events = None
        self._editor_previous = None

        user32 = ctypes.WinDLL('user32', use_last_error=True)
        self._get_style = user32.GetWindowLongW
        self._get_style.argtypes = [wintypes.HWND, ctypes.c_int]
        self._get_style.restype = wintypes.LONG
        self._set_style = user32.SetWindowLongW
        self._set_style.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.LONG]
        self._set_style.restype = wintypes.LONG
        self._position = user32.SetWindowPos
        self._position.argtypes = [wintypes.HWND, wintypes.HWND, *([ctypes.c_int] * 4), wintypes.UINT]
        self._position.restype = wintypes.BOOL
        self._show = user32.ShowWindow
        self._show.argtypes = [wintypes.HWND, ctypes.c_int]
        self._visible = user32.IsWindowVisible
        self._visible.argtypes = [wintypes.HWND]
        self._window_dpi = getattr(user32, 'GetDpiForWindow', None)
        if self._window_dpi is not None:
            self._window_dpi.argtypes = [wintypes.HWND]
            self._window_dpi.restype = wintypes.UINT
        self._foreground = user32.GetForegroundWindow
        self._foreground.restype = wintypes.HWND
        self._set_foreground = user32.SetForegroundWindow
        self._set_foreground.argtypes = [wintypes.HWND]

    @property
    def hwnd(self):
        return self.form.Handle.ToInt64()

    @property
    def dpi(self):
        return (self._window_dpi(self.hwnd) if self._window_dpi else 0) or int(self.form.DeviceDpi) or 96

    def invoke(self, callback):
        if self.form.InvokeRequired:
            self.form.Invoke(self._action(callback))
        else:
            callback()

    def make_passive(self):
        self.form.StartPosition = self._manual_position
        self._set_float_style(passive=True)
        # The pinned WinForms bridge calls this Python instance method once
        # during creation. Use the native no-activate path for this form only.
        self.form.Shown -= self.form.on_shown
        self.form.Show = self.show_float

    def _set_float_style(self, *, passive):
        flags = self._get_style(self.hwnd, GWL_EXSTYLE)
        flags = (flags | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW
        flags = (flags | WS_EX_NOACTIVATE) if passive else (flags & ~WS_EX_NOACTIVATE)
        self._set_style(self.hwnd, GWL_EXSTYLE, flags)
        self._position(self.hwnd, None, 0, 0, 0, 0,
                       SWP_NOACTIVATE | SWP_NOZORDER | SWP_NOSIZE | SWP_NOMOVE | SWP_FRAMECHANGED)

    def set_editor_input(self, enabled):
        if enabled:
            self._editor_previous = self._foreground()
            self._set_float_style(passive=False)
            self._set_foreground(self.hwnd)
            if self._foreground() == self.hwnd:
                self.form.webview.Focus()
        else:
            self._set_float_style(passive=True)
            self.preserve_focus(self._editor_previous)
            self._editor_previous = None

    def show_float(self):
        previous = self._foreground()
        self._show(self.hwnd, SW_SHOWNOACTIVATE)
        self.preserve_focus(previous)
        self.form.shown.set()

    def preserve_focus(self, previous):
        if previous and previous != self.hwnd and self._foreground() == self.hwnd:
            self._set_foreground(previous)

    def hide_float(self):
        self._show(self.hwnd, SW_HIDE)

    def visible(self):
        return bool(self._visible(self.hwnd))

    def hide_on_user_close(self, should_hide, hide):
        def on_close(_, event):
            if str(event.CloseReason) == 'UserClosing' and should_hide():
                event.Cancel = True
                hide()

        self.form.FormClosing += on_close

    def place(self, position, size=None, topmost=None):
        form = self.form
        screens = sorted(self._screen.AllScreens, key=lambda screen: not screen.Primary)
        areas = [(s.WorkingArea.Left, s.WorkingArea.Top, s.WorkingArea.Right, s.WorkingArea.Bottom) for s in screens]
        dpi = self.dpi
        width, height = (form.Width, form.Height) if size is None else tuple(round(axis * dpi / 96) for axis in size)
        x, y = fit_position(position, (width, height), areas)
        flags = SWP_NOACTIVATE if topmost is not None else SWP_NOACTIVATE | SWP_NOZORDER
        z_order = None if topmost is None else ctypes.c_void_p(-1 if topmost else -2)
        if not self._position(self.hwnd, z_order, x, y, width, height, flags):
            raise ctypes.WinError(ctypes.get_last_error())

    def start_tray(self, entries, restore):
        from System.Drawing import Icon, SystemIcons
        from System.Windows.Forms import SystemInformation

        if APPLICATION_ICON.is_file():
            self._icon = Icon(str(APPLICATION_ICON), SystemInformation.SmallIconSize)
        menu = self._menu_type()
        for label, callback in entries:
            item = self._menu_item(label)
            item.Click += (lambda *_, action=callback: action())
            menu.Items.Add(item)
        tray = self._notify_icon()
        tray.Text = '慢一点'
        tray.Icon = self._icon if self._icon is not None else SystemIcons.Application
        tray.ContextMenuStrip = menu
        tray.MouseClick += lambda _, event: restore() if event.Button == self._left_button else None
        tray.Visible = True
        self._tray = tray
        self._menu = menu

    def watch_system(self, interrupted, display_changed):
        from Microsoft.Win32 import PowerModes, SessionSwitchReason, SystemEvents

        def power(_, event):
            if event.Mode == PowerModes.Suspend:
                interrupted('sleep')
            elif event.Mode == PowerModes.Resume:
                display_changed()

        def session(_, event):
            if event.Reason == SessionSwitchReason.SessionLock:
                interrupted('lock')
            elif event.Reason == SessionSwitchReason.SessionUnlock:
                display_changed()

        def display(*_):
            display_changed()

        self._system_events = (SystemEvents, power, session, display)
        SystemEvents.PowerModeChanged += power
        SystemEvents.SessionSwitch += session
        SystemEvents.DisplaySettingsChanged += display

    def notify(self, message):
        if self._tray is not None:
            self._tray.BalloonTipTitle = '慢一点'
            self._tray.BalloonTipText = message
            self._tray.ShowBalloonTip(3000)

    def close(self):
        if self._system_events is not None:
            events, power, session, display = self._system_events
            events.PowerModeChanged -= power
            events.SessionSwitch -= session
            events.DisplaySettingsChanged -= display
            self._system_events = None
        if self._tray is not None:
            self._tray.Visible = False
            self._tray.Dispose()
            self._menu.Dispose()
            self._tray = None
        if self._icon is not None:
            self._icon.Dispose()
            self._icon = None
