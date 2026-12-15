import unittest
from unittest.mock import Mock

from desktop import DesktopWindows, FLOAT_TITLE


class FakeEvent:
    def __init__(self):
        self.callbacks = []
        self.triggered = False

    def __iadd__(self, callback):
        self.callbacks.append(callback)
        return self

    def is_set(self):
        return self.triggered

    def fire(self, *args):
        self.triggered = True
        for callback in self.callbacks:
            callback(*args)


def window():
    fake = Mock()
    fake.events.closing = FakeEvent()
    fake.events.closed = FakeEvent()
    fake.destroy.side_effect = lambda: fake.events.closed.fire(fake)
    return fake


class NativeTimerFloatTests(unittest.TestCase):
    def setUp(self):
        self.main = window()
        self.floating = window()
        self.webview = Mock()
        self.webview.create_window.side_effect = [self.main, self.floating]
        self.desktop = DesktopWindows(self.webview, 'http://127.0.0.1:8765/')

    def test_opens_one_native_topmost_window_and_routes_actions_to_main(self):
        self.assertTrue(self.desktop.open_timer_float())
        self.assertTrue(self.desktop.open_timer_float())
        self.assertEqual(self.webview.create_window.call_count, 2)
        args, options = self.webview.create_window.call_args
        self.assertEqual(args, (FLOAT_TITLE,))
        self.assertTrue(options['on_top'])
        self.floating.show.assert_called_once()

        bridge = options['js_api']
        self.main.evaluate_js.return_value = {'clock': '23:42'}
        self.assertEqual(bridge.snapshot(), {'clock': '23:42'})
        bridge.command('toggle')
        self.main.run_js.assert_called_once_with('window.slowlyDesktopTimer?.command("toggle")')
        with self.assertRaises(ValueError):
            bridge.command('invalid')

    def test_closing_float_keeps_main_open_and_allows_reopen(self):
        self.desktop.open_timer_float()
        self.floating.destroy()
        self.main.destroy.assert_not_called()
        self.main.run_js.assert_called_once_with(
            "window.dispatchEvent(new Event('slowly:timer-float-closed'))"
        )
        replacement = window()
        self.webview.create_window.side_effect = [replacement]
        self.assertTrue(self.desktop.open_timer_float())
        self.assertEqual(self.webview.create_window.call_count, 3)

    def test_closing_main_closes_float_and_stops_new_windows(self):
        self.desktop.open_timer_float()
        self.main.events.closing.fire()
        self.floating.destroy.assert_called_once()
        self.main.run_js.assert_not_called()
        self.assertFalse(self.desktop.open_timer_float())
