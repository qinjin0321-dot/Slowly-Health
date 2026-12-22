import json
import sys
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from desktop_windows import COLLAPSED_SIZE, EXPANDED_SIZE, MOOD_EDITOR_SIZE, DesktopWindows, FLOAT_TITLE
from windows_shell import InstanceWake, fit_position


class FakeEvent:
    def __init__(self):
        self.callbacks = []
        self.triggered = False

    def __iadd__(self, callback):
        self.callbacks.append(callback)
        return self

    def is_set(self):
        return self.triggered

    def wait(self, _):
        return self.triggered

    def fire(self, *args):
        self.triggered = True
        for callback in self.callbacks:
            callback(*args)


def window():
    fake = Mock()
    fake.events = SimpleNamespace(**{name: FakeEvent() for name in ('before_show', 'shown', 'loaded', 'moved', 'closing', 'closed')})
    fake.destroy.side_effect = fake.events.closed.fire
    return fake


class NativeTimerFloatTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.profile = Path(temp.name)
        self.main = window()
        self.float = window()
        self.webview = Mock()
        self.webview.create_window.side_effect = [self.float, self.main]
        self.timer = Mock()
        self.timer.timer_snapshot.return_value = {'clock': '23:42', 'seq': 8}
        self.shell = Mock()
        self.shell.form.Location = SimpleNamespace(X=-200, Y=150)
        self.shell.invoke.side_effect = lambda callback: callback()
        self.desktop = DesktopWindows(self.webview, 'http://127.0.0.1:8765/', self.timer,
                                      self.profile, shell_factory=Mock(return_value=self.shell))
        self.float.events.before_show.fire()
        self.float.events.shown.fire()

    def test_only_the_passive_collapsed_float_opens_and_controls_the_shared_service(self):
        self.assertEqual(self.webview.create_window.call_count, 1)
        args, options = self.webview.create_window.call_args
        self.assertEqual(args, (FLOAT_TITLE,))
        self.assertEqual((options['width'], options['height']), COLLAPSED_SIZE)
        self.assertTrue(options['on_top'])
        self.assertFalse(options['focus'])
        self.shell.make_passive.assert_called_once()
        self.shell.start_tray.assert_called_once()

        bridge = options['js_api']
        self.assertEqual(bridge.snapshot()['clock'], '23:42')
        bridge.command('toggle', 8)
        self.timer.timer_command.assert_called_once_with('toggle', 8)
        self.assertTrue(bridge.set_expanded(True))
        self.shell.place.assert_called_with((-200, 150), EXPANDED_SIZE, True)
        self.assertTrue(bridge.snapshot()['expanded'])

    def test_closing_workbench_and_hiding_float_do_not_stop_service(self):
        self.assertTrue(self.desktop.show_main())
        self.assertTrue(self.desktop.show_main())
        self.assertEqual(self.webview.create_window.call_count, 2)
        self.main.destroy()
        self.assertFalse(self.float.events.closed.is_set())
        self.assertTrue(self.desktop.hide_float())
        self.shell.hide_float.assert_called_once()
        self.assertTrue(self.desktop.open_timer_float())
        self.shell.show_float.assert_called_once()
        self.timer.stop_timer.assert_not_called()

    def test_diary_link_targets_workbench_and_quick_entry_uses_shared_state(self):
        bridge = self.webview.create_window.call_args.kwargs['js_api']
        entry_id = 'a' * 32
        self.timer.mood_operation.return_value = {'entry': {'id': entry_id, 'body': '合成内容'}}
        self.assertEqual(bridge.record_mood(4, '0' * 32), {'id': entry_id})
        self.timer.mood_operation.assert_called_once_with('quick', {'mood': 4, 'requestId': '0' * 32})
        self.assertTrue(bridge.show_mood_journal())
        self.assertEqual(self.webview.create_window.call_args.args[1], 'http://127.0.0.1:8765/#mood')
        self.assertTrue(bridge.show_mood_journal())
        self.main.run_js.assert_called_once_with('window.openMoodJournal?.()')
        self.assertFalse(bridge.show_mood_journal('invalid'))
        self.assertTrue(bridge.show_mood_journal(entry_id))
        self.main.run_js.assert_called_with(f'window.openMoodJournal?.("{entry_id}")')
        self.timer.timer_command.assert_not_called()

    def test_float_note_expansion_enables_input_until_the_user_folds_it(self):
        bridge = self.webview.create_window.call_args.kwargs['js_api']
        self.assertFalse(bridge.set_mood_editing(True))
        self.shell.set_editor_input.assert_not_called()
        self.assertTrue(bridge.set_expanded(True))
        self.assertTrue(bridge.set_mood_editing(True))
        self.shell.place.assert_called_with((-200, 150), MOOD_EDITOR_SIZE, True)
        self.shell.set_editor_input.assert_called_with(True)
        self.assertTrue(bridge.set_mood_editing(False))
        self.shell.place.assert_called_with((-200, 150), EXPANDED_SIZE, True)
        self.shell.set_editor_input.assert_called_with(False)

    def test_exit_waits_for_inline_note_draft(self):
        self.desktop.set_expanded(True)
        self.desktop.set_mood_editing(True)
        results = iter([False, True])
        self.float.evaluate_js.side_effect = lambda _script, callback: callback(next(results))
        self.assertFalse(self.desktop.exit_application())
        self.float.destroy.assert_not_called()
        self.assertTrue(self.desktop.exit_application())
        self.float.destroy.assert_called_once()

    def test_task_mode_enables_input_only_when_expanded_and_does_not_resize(self):
        bridge = self.webview.create_window.call_args.kwargs['js_api']
        self.assertFalse(bridge.set_task_editing(True))
        self.assertTrue(bridge.set_expanded(True))
        self.shell.place.reset_mock()

        self.assertTrue(bridge.set_task_editing(True))
        self.shell.set_editor_input.assert_called_once_with(True)
        self.shell.place.assert_not_called()
        self.assertFalse(bridge.set_mood_editing(True))

        self.assertFalse(bridge.set_expanded(False))
        self.shell.set_editor_input.assert_called_with(False)
        self.shell.place.assert_called_once_with((-200, 150), COLLAPSED_SIZE, True)

    def test_expanded_float_snapshot_adds_only_today_count_and_plan_revision(self):
        bridge = self.webview.create_window.call_args.kwargs['js_api']
        collapsed = {'clock': '23:42', 'seq': 8, 'expanded': False, 'topmost': True}
        self.assertEqual(bridge.snapshot(), collapsed)
        self.timer.mood_count_today.assert_not_called()
        self.timer.float_plan_revision.assert_not_called()

        self.assertTrue(bridge.set_expanded(True))
        self.timer.mood_count_today.return_value = 2
        self.timer.float_plan_revision.return_value = 5
        self.assertEqual(bridge.snapshot(), {'clock': '23:42', 'seq': 8, 'moodCount': 2,
                                              'planRevision': 5, 'expanded': True, 'topmost': True})
        self.timer.mood_count_today.assert_called_once_with()
        self.timer.float_plan_revision.assert_called_once_with()
        self.timer.mood_operation.assert_not_called()
        self.timer.float_plan_operation.assert_not_called()

        self.assertFalse(bridge.set_expanded(False))
        self.assertEqual(bridge.snapshot(), collapsed)
        self.timer.mood_count_today.assert_called_once_with()
        self.timer.float_plan_revision.assert_called_once_with()

    def test_explicit_exit_pauses_until_the_journal_draft_is_saved(self):
        self.desktop.show_main()
        self.main.events.loaded.fire()
        self.main.evaluate_js.side_effect = [False, True]
        self.desktop.exit_application()
        self.main.destroy.assert_not_called()
        self.float.destroy.assert_not_called()
        self.desktop.exit_application()
        self.main.destroy.assert_called_once()
        self.float.destroy.assert_called_once()

    def test_exit_closes_both_windows_and_persists_position(self):
        self.desktop.show_main()
        self.assertFalse(self.desktop.toggle_topmost())
        save_task = Mock()
        self.desktop._save_task = save_task
        self.desktop.exit_application()
        self.desktop.wait_for_native_shutdown()
        self.desktop.exit_application()
        save_task.cancel.assert_called_once_with()
        save_task.join.assert_called_once_with(timeout=2)
        self.main.destroy.assert_called_once()
        self.float.destroy.assert_called_once()
        self.shell.close.assert_called_once()
        persisted = json.loads((self.profile / 'desktop-window.json').read_text('utf-8'))
        self.assertEqual(persisted, {'position': [-200, 150], 'topmost': False})
        self.assertFalse(self.desktop.open_timer_float())

    def test_version_switch_requires_workbench_save_and_timer_pause(self):
        self.desktop.show_main()
        self.main.events.loaded.fire()
        self.main.evaluate_js.return_value = False
        self.assertFalse(self.desktop.exit_application(switching=True))
        self.main.evaluate_js.assert_called_with('window.flushDesktopSwitch?.() ?? false')
        self.timer.timer_command.assert_not_called()
        self.main.evaluate_js.return_value = True
        self.timer.timer_command.side_effect = OSError('synthetic storage failure')
        with self.assertRaises(OSError):
            self.desktop.exit_application(switching=True)
        self.main.destroy.assert_not_called()
        self.float.destroy.assert_not_called()
        self.timer.timer_command.side_effect = None
        self.assertTrue(self.desktop.exit_application(switching=True))
        self.timer.timer_command.assert_called_with('pause')
        self.float.destroy.assert_called_once()

    def test_no_tray_means_float_cannot_be_hidden(self):
        self.desktop._tray_ready = False
        self.assertFalse(self.desktop.hide_float())
        self.shell.hide_float.assert_not_called()

    def test_position_survives_monitor_removal_and_high_dpi_size(self):
        primary = (0, 0, 1440, 860)
        second = (-1600, -200, 0, 700)
        size = (306, 72)  # 204×48 logical pixels at 150%.
        self.assertEqual(fit_position((-1400, 45), size, [primary, second]), (-1400, 45))
        self.assertEqual(fit_position((-1400, 45), size, [primary]), (0, 45))
        self.assertEqual(fit_position((1400, 830), size, [primary]), (1134, 788))
        self.assertEqual(fit_position(None, size, [primary]), (1118, 772))

    @unittest.skipUnless(sys.platform == 'win32', 'Windows named events')
    def test_wake_signal_reaches_existing_profile_and_not_other_profile(self):
        heard = threading.Event()
        other = threading.Event()
        with InstanceWake(self.profile) as running, InstanceWake(self.profile / 'other') as isolated:
            running.listen(heard.set)
            isolated.listen(other.set)
            with InstanceWake(self.profile) as second:
                second.signal()
                self.assertTrue(heard.wait(2))
            self.assertFalse(other.is_set())


if __name__ == '__main__':
    unittest.main()
