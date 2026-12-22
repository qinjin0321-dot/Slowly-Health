import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from app_instance import (
    AppInstance, InstanceError, LaunchTarget, TEST_SCOPE_ENV, WindowsProcess, control_directory, executable_fingerprint,
)


CHILD = r'''
from contextlib import ExitStack
from pathlib import Path
import sys, threading, time
from app_instance import AppInstance, LaunchTarget

shared, marker, profile, mode = sys.argv[1:]
marker = Path(marker)
instance = AppInstance(shared)
target = LaunchTarget.create('2.7.0', 'test candidate', sys.executable, profile, fingerprint='a' * 64)
halt = threading.Event()

def notify_wake():
    marker.with_suffix('.woken').touch()
    return True

def shutdown():
    marker.with_suffix('.request').touch()
    if mode == 'reject':
        return False
    if mode != 'stay':
        halt.set()
    return True

with ExitStack() as lifetime:
    with instance.selection():
        if not instance.choose(target, confirm=lambda *_: False):
            marker.with_suffix('.secondary').touch()
            raise SystemExit(0)
        broker = lifetime.enter_context(instance.register(target))
    broker.listen(notify_wake, shutdown)
    marker.with_suffix('.active').touch()
    deadline = time.monotonic() + 50
    while not halt.wait(0.05) and not marker.with_suffix('.stop').exists() and time.monotonic() < deadline:
        pass
'''


class LaunchTargetTests(unittest.TestCase):
    def test_equivalent_exe_copies_match_only_with_same_channel_and_profile(self):
        with TemporaryDirectory(prefix='slowly-r4-instance-identity-') as temporary:
            root = Path(temporary)
            first, copy, modified = (root / name for name in ('one.exe', 'copy.exe', 'new.exe'))
            for file in (first, copy):
                file.write_bytes(b'synthetic preview build')
            modified.write_bytes(b'synthetic next preview build')

            def target(file, channel='test preview', profile='profile'):
                return LaunchTarget.create('2.7.0', channel, file, root / profile, fingerprint=executable_fingerprint(file))

            choice = target(first)
            self.assertTrue(choice.matches(target(copy)))
            self.assertFalse(choice.matches(target(modified)))
            self.assertFalse(choice.matches(target(copy, channel='other')))
            self.assertFalse(choice.matches(target(copy, profile='second')))

    def test_shared_virtual_session_is_only_available_to_explicit_test_tree(self):
        with TemporaryDirectory(prefix='slowly-r4-instance-control-') as temporary:
            root = Path(temporary).resolve()
            with patch('app_instance._session', return_value=11), patch.dict(os.environ, {TEST_SCOPE_ENV: 'a' * 32}):
                shared = control_directory(root / 'profile-one', isolated=True)
                self.assertEqual(control_directory(root / 'profile-two', isolated=True), shared)
                self.assertTrue(shared.is_relative_to(root))
                with self.assertRaisesRegex(InstanceError, '临时数据目录'):
                    control_directory(root.parent / 'different-synthetic-prefix' / 'profile', isolated=True)


@unittest.skipUnless(sys.platform == 'win32', 'Win32 instance locks and process handles')
class AppInstanceTests(unittest.TestCase):
    def setUp(self):
        location = TemporaryDirectory(prefix='slowly-r4-instance-core-')
        self.addCleanup(location.cleanup)
        self.root = Path(location.name)
        self.profile = self.root / 'isolated-profile'
        self.shared = self.root / 'control'
        self.instance = AppInstance(self.shared)

    def _launch(self, name='old', mode='accept'):
        marker = self.root / name
        process = subprocess.Popen([sys.executable, '-c', CHILD, str(self.shared), str(marker), str(self.profile), mode],
                                   cwd=Path(__file__).resolve().parents[1])

        def finish():
            marker.with_suffix('.stop').touch()
            process.wait(timeout=55)

        self.addCleanup(finish)
        return process, marker

    def _target(self, *, fingerprint='a' * 64, profile=None):
        return LaunchTarget.create('2.7.0', 'test candidate', sys.executable, profile or self.profile,
                                   fingerprint=fingerprint)

    def _wait_for(self, files):
        until = time.monotonic() + 12
        while time.monotonic() < until:
            matched = [file for file in files if file.exists()]
            if matched:
                return matched[0]
            time.sleep(0.05)
        self.fail('Test participant did not publish any expected milestone')

    def test_repeat_wakes_same_exact_owner_without_confirming(self):
        process, marker = self._launch()
        self._wait_for([marker.with_suffix('.active')])
        with self.instance.selection():
            self.assertFalse(self.instance.choose(self._target(), confirm=lambda *_: self.fail('unexpected consent')))
        self.assertTrue(marker.with_suffix('.woken').exists())
        self.assertIsNone(process.poll())
        self.assertFalse(marker.with_suffix('.request').exists())

    def test_cancel_and_save_failure_leave_exact_previous_owner_running(self):
        process, marker = self._launch(mode='reject')
        self._wait_for([marker.with_suffix('.active')])
        new = self._target(fingerprint='b' * 64, profile=self.root / 'other-profile')
        with self.instance.selection():
            original = self.instance.active_participant()
            self.assertFalse(self.instance.choose(new, confirm=lambda *_: False))
            self.assertFalse(marker.with_suffix('.request').exists())
            with self.assertRaisesRegex(InstanceError, '未确认保存并退出'):
                self.instance.choose(new, confirm=lambda *_: True)
            self.assertEqual(self.instance.active_participant(), original)
        self.assertTrue(marker.with_suffix('.request').exists())
        self.assertIsNone(process.poll())

    def test_acknowledged_exit_timeout_keeps_owner_and_blocks_new_registration(self):
        process, marker = self._launch(mode='stay')
        self._wait_for([marker.with_suffix('.active')])
        new = self._target(fingerprint='b' * 64, profile=self.root / 'other-profile')
        with self.instance.selection(), patch('app_instance.EXIT_TIMEOUT', 0.2):
            original = self.instance.active_participant()
            with self.assertRaisesRegex(InstanceError, '当前版本仍在退出'):
                self.instance.choose(new, confirm=lambda *_: True)
            self.assertEqual(self.instance.active_participant(), original)
        self.assertIsNone(process.poll())

    def test_confirmed_switch_waits_for_exact_previous_owner_before_registering(self):
        process, marker = self._launch()
        self._wait_for([marker.with_suffix('.active')])
        new = self._target(fingerprint='b' * 64, profile=self.root / 'other-profile')
        with self.instance.selection():
            with WindowsProcess(self.instance.active_participant().pid) as previous:
                self.assertTrue(self.instance.choose(new, confirm=lambda old, target: old.profile != target.profile))
                self.assertTrue(previous.wait(0))
            with self.instance.register(new):
                self.assertEqual(self.instance.active_participant().pid, os.getpid())
        # A venv launcher can exit just after its registered Python child.
        self.assertEqual(process.wait(timeout=5), 0)
        self.assertTrue(marker.with_suffix('.request').exists())

    def test_updater_ready_flag_never_prompts_or_closes_an_unrelated_owner(self):
        process, marker = self._launch()
        self._wait_for([marker.with_suffix('.active')])
        with self.instance.selection():
            self.assertFalse(self.instance.choose(self._target(fingerprint='c' * 64), validating_update=True,
                                                  confirm=lambda *_: self.fail('unexpected consent')))
        self.assertIsNone(process.poll())
        self.assertFalse(marker.with_suffix('.request').exists())

    def test_managed_legacy_rechecks_pending_worker_inside_selection(self):
        from legacy_instances import launch_legacy

        historical = SimpleNamespace(label='synthetic historical', executable=self.root / 'old.exe', profile=self.profile)

        def during_selection():
            with self.assertRaisesRegex(InstanceError, '正在处理启动或切换'):
                with self.instance.selection(timeout=0):
                    self.fail('selection should be held before checking the worker')
            return True

        with patch('legacy_instances.resolve_target', return_value=historical), patch('legacy_instances.find_legacy_instances') as find:
            with self.assertRaisesRegex(InstanceError, '正在安装或回退'):
                launch_legacy('p03', self.root, self.instance, pending_worker=during_selection)
        find.assert_not_called()

    def test_simultaneous_launches_only_register_one_owner(self):
        first, first_marker = self._launch('first')
        second, second_marker = self._launch('second')
        secondary = self._wait_for([marker.with_suffix('.secondary') for marker in (first_marker, second_marker)])
        (first if secondary.stem == first_marker.stem else second).wait(timeout=4)
        active = [marker for marker in (first_marker, second_marker) if marker.with_suffix('.active').exists()]
        self.assertEqual(len(active), 1)
        self.assertTrue(active[0].with_suffix('.woken').exists())
        self.assertEqual(sum(process.poll() is None for process in (first, second)), 1)


if __name__ == '__main__':
    unittest.main()
