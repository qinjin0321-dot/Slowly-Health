"""Capture P01's real WebView2 windows and verify the Windows lifecycle.

This harness only uses a newly allocated temporary profile.
"""
import argparse
import ctypes
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time
import traceback

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from desktop import desktop_runtime, single_instance
from desktop_windows import DesktopWindows
from launcher import dump
from windows_shell import InstanceWake, enable_per_monitor_dpi


def wait_until(predicate, label, timeout=20):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = predicate()
        if value:
            return value
        time.sleep(0.15)
    raise AssertionError(label)


def capture(window, shell, path):
    from Microsoft.Web.WebView2.Core import CoreWebView2CapturePreviewImageFormat
    from System.IO import MemoryStream

    pending = []

    def begin():
        buffer = MemoryStream()
        task = window.native.webview.CoreWebView2.CapturePreviewAsync(
            CoreWebView2CapturePreviewImageFormat.Png, buffer
        )
        pending.extend((task, buffer))

    shell.invoke(begin)
    task, buffer = pending
    try:
        if not task.Wait(10_000):
            raise TimeoutError('WebView2 screenshot was not ready')
        content = bytes(bytearray(buffer.ToArray()))
        assert content.startswith(b'\x89PNG\r\n\x1a\n')
        path.write_bytes(content)
        return struct.unpack('>II', content[16:24])
    finally:
        buffer.Dispose()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('evidence', type=Path)
    args = parser.parse_args()
    evidence = args.evidence.resolve()
    evidence.mkdir(parents=True, exist_ok=True)
    shots = evidence.parent / '截图'
    shots.mkdir(parents=True, exist_ok=True)
    profile = Path(tempfile.mkdtemp(prefix='slowly-p01-winqa-'))
    dump(profile / 'desktop-window.json', {'position': [-35000, -25000], 'topmost': True})
    observations = {'profile': 'new temporary fixture', 'checks': [], 'screenshots': {}}
    failures = []

    enable_per_monitor_dpi()
    import webview

    with InstanceWake(profile) as wake, single_instance(profile), desktop_runtime(profile) as (url, state):
        user32 = ctypes.WinDLL('user32')
        user32.GetForegroundWindow.restype = ctypes.c_void_p
        before = user32.GetForegroundWindow()
        windows = DesktopWindows(webview, url, state, profile)
        wake.listen(windows.open_timer_float)
        floating = windows._float
        previous_record = state.timer_snapshot()['breaks']

        def check():
            try:
                shell = windows._shell
                assert windows._tray_ready and shell._tray.Visible
                assert len(webview.windows) == 1 and windows._main is None
                assert shell.form.TopMost and shell.visible()
                assert shell.form.Bounds.X > -35000 and shell.form.Bounds.Y > -25000
                assert shell._get_style(shell.hwnd, -20) & 0x08000000
                foreground = user32.GetForegroundWindow()
                keep_position = [int(shell.form.Location.X), int(shell.form.Location.Y)]
                observations['foreground'] = {'before_present': bool(before), 'float_activated': foreground == shell.hwnd,
                                              'previous_retained': bool(before) and foreground == before}
                observations['dpi'] = shell.dpi
                observations['screens'] = len(shell._screen.AllScreens)
                observations['checks'].append('Cold start shows only a passive, topmost float with a real tray icon; detached monitor coordinates restored onscreen.')
                wait_until(lambda: floating.evaluate_js("!document.querySelector('#expand').disabled"), 'float bridge')
                assert floating.evaluate_js("document.querySelector('#details').hidden")
                observations['screenshots']['浮窗-折叠.png'] = capture(floating, shell, shots / '浮窗-折叠.png')
                floating.run_js("""(() => {
                    const grip = document.querySelector('.pywebview-drag-region');
                    grip.dispatchEvent(new MouseEvent('mousedown', {bubbles:true,clientX:12,clientY:12}));
                    window.dispatchEvent(new MouseEvent('mousemove', {screenX:132,screenY:112}));
                    window.dispatchEvent(new MouseEvent('mouseup'));
                })()""")
                placement = profile / 'desktop-window.json'

                def changed_position():
                    position = json.loads(placement.read_text('utf-8'))['position']
                    actual = [int(shell.form.Location.X), int(shell.form.Location.Y)]
                    return position if position == actual and position != keep_position else None

                moved = wait_until(changed_position, 'drag should save the new position')
                assert int(shell.form.Location.X) == moved[0] and int(shell.form.Location.Y) == moved[1]
                observations['checks'].append('Float drag DOM events moved the real native form and persisted the new coordinates.')

                floating.run_js("document.querySelector('#expand').click()")
                wait_until(lambda: windows._expanded, 'expanded size')
                wait_until(lambda: floating.evaluate_js("!document.querySelector('#details').hidden"), 'expanded layout')
                viewport = floating.evaluate_js("[innerWidth, innerHeight, document.documentElement.scrollHeight, devicePixelRatio]")
                assert viewport[2] <= viewport[1], viewport
                observations['screenshots']['浮窗-展开.png'] = capture(floating, shell, shots / '浮窗-展开.png')
                floating.run_js("document.querySelector('#pin').click()")
                wait_until(lambda: not shell._get_style(shell.hwnd, -20) & 8, 'unpin float')
                wait_until(lambda: floating.evaluate_js("document.querySelector('#pin').getAttribute('aria-pressed') === 'false'"), 'unpin button')
                floating.run_js("document.querySelector('#pin').click()")
                wait_until(lambda: shell._get_style(shell.hwnd, -20) & 8, 'pin float')
                wait_until(lambda: floating.evaluate_js("document.querySelector('#pin').getAttribute('aria-pressed') === 'true'"), 'pin button')
                floating.run_js("document.querySelector('[data-action=toggle]').click()")
                wait_until(lambda: state.timer_snapshot()['running'], 'start from float')
                floating.run_js("document.querySelector('#show-main').click()")
                workbench = wait_until(lambda: windows._main, 'native workbench')
                assert workbench.events.loaded.wait(20)
                wait_until(lambda: workbench.evaluate_js("document.querySelector('#start').textContent === '暂停'"), 'shared running state')
                observations['screenshots']['主工作台.png'] = capture(workbench, shell, shots / '主工作台.png')
                workbench.destroy()
                assert workbench.events.closed.wait(10)
                assert state.timer_snapshot()['running'] and shell.visible()
                observations['checks'].append('Expanded controls open the workbench, share timer state, and keep counting after workbench close.')

                floating.run_js("document.querySelector('#hide').click()")
                wait_until(lambda: not shell.visible(), 'hide to tray')
                shell.invoke(lambda: shell._menu.Items[0].PerformClick())
                wait_until(shell.visible, 'restore from tray menu')
                floating.run_js("document.querySelector('#hide').click()")
                wait_until(lambda: not shell.visible(), 'hide again before secondary launch')
                previous_handle = shell.hwnd
                child = subprocess.run(
                    [sys.executable, str(Path(__file__).resolve().parents[1] / 'desktop.py'),
                     '--data-dir', str(profile), '--no-update-check'],
                    creationflags=subprocess.CREATE_NO_WINDOW, timeout=30,
                )
                assert child.returncode == 0
                wait_until(shell.visible, 'second launch should wake existing float')
                assert shell.hwnd == previous_handle and len(webview.windows) == 1 and state.timer_snapshot()['running']
                observations['checks'].append('The native tray menu restores the hidden float. A second process wakes the same window without another timer.')

                state.interrupt_timer('lock')
                assert not state.timer_snapshot()['running'] and state.timer_snapshot()['breaks'] == previous_record
                state.timer_command('start')
                state.interrupt_timer('sleep')
                assert not state.timer_snapshot()['running'] and state.timer_snapshot()['breaks'] == previous_record
                windows.hide_float()
                with state.lock:
                    old = state.timer._read()
                    state.timer._set({**old, 'phase': 'rest', 'remaining': 0.7,
                                      'deadline': state.timer._now() + 700, 'seq': old['seq'] + 1})
                time.sleep(1.25)  # Background worker, with both windows absent from view.
                assert state.record['timer']['phase'] == 'work'
                assert state.timer_snapshot()['breaks'] == previous_record + 1
                assert state.timer_snapshot()['breaks'] == previous_record + 1
                observations['checks'].append('Synthetic lock/suspend pauses without credit. A hidden complete rest is credited exactly once.')
                observations['saved_position'] = moved
                assert not before or foreground != shell.hwnd, observations['foreground']
            except Exception:
                failures.append(traceback.format_exc())
            finally:
                windows.exit_application()

        floating.events.loaded += check
        webview.settings['ALLOW_DOWNLOADS'] = True
        webview.start(gui='edgechromium', private_mode=False, storage_path=str(profile / 'webview'))

    if failures:
        observations['failures'] = failures
    else:
        assert (profile / 'desktop-window.json').is_file()
        observations['checks'].append('Explicit exit closed both views and saved placement.')
    (evidence / 'windows-source-qa.json').write_text(json.dumps(observations, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(observations, ensure_ascii=False, indent=2))
    return 1 if failures else 0


if __name__ == '__main__':
    raise SystemExit(main())
