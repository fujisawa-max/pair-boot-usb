"""Console choices use fake PAIR/power calls; never invoke host power actions."""
import io
import json
import os
from pathlib import Path
import pty
import runpy
import tempfile
import termios
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
console = runpy.run_path(str(ROOT / 'runtime/pair-console.py'))


class PairConsoleTests(unittest.TestCase):
    def session(self, choices, launch_status=0, power_status=0):
        events = []
        output = io.StringIO()

        def launch():
            events.append('pair')
            return launch_status

        def power(action):
            events.append(action)
            return power_status

        result = console['menu']('fixture USB notice', io.StringIO(choices), output,
                                 launch, power, lambda: events.append('wait'))
        self.assertEqual(result, 0)
        return events, output.getvalue()

    def test_empty_console_does_not_autostart_or_poweroff(self):
        events, text = self.session('')
        self.assertEqual(events, [])
        self.assertIn('fixture USB notice', text)
        self.assertIn('Start PAIR', text)

    def test_pair_quit_returns_to_menu_then_poweroff(self):
        events, text = self.session('1\n3\n1\n')
        self.assertEqual(events, ['pair', 'poweroff', 'wait'])
        self.assertIn('Restart PAIR', text)

    def test_explicit_enter_starts_pair_and_can_restart_it(self):
        events, _ = self.session('\n1\n2\n')
        self.assertEqual(events, ['pair', 'pair', 'reboot', 'wait'])

    def test_invalid_input_and_power_rejection_do_not_exit_or_launch(self):
        events, text = self.session('reboot\n3\n', power_status=1)
        self.assertEqual(events, ['poweroff'])
        self.assertIn('No action was taken', text)
        self.assertIn('request rejected', text)

    def test_pair_failure_returns_to_choices(self):
        events, text = self.session('1\n2\n', launch_status=17)
        self.assertEqual(events, ['pair', 'reboot', 'wait'])
        self.assertIn('PAIR exited (status=17).\n\n1. Restart PAIR', text)

    def test_missing_pair_or_systemctl_is_reported(self):
        def missing(*args):
            raise FileNotFoundError('fixture missing executable')

        output = io.StringIO()
        console['menu']('notice', io.StringIO('1\n2\n'), output, missing, missing, missing)
        self.assertIn('PAIR could not start', output.getvalue())
        self.assertIn('Power request failed', output.getvalue())

    def test_status_border_shows_version_and_aligns_the_separator(self):
        border = console['usb_status_line']
        with patch('runpy.run_path', return_value={'image_version': lambda: '1.2.2'}):
            for width in (80, 121):
                line = border(width, -1)
                self.assertIn('PAIR Boot USB 1.2.2', line)
                self.assertEqual(len(line), width)
                self.assertEqual(line[(width + 1) // 2], '┬')
            self.assertEqual(border(1, -1), '─')

    def test_usb_status_lines_fill_only_the_left_half(self):
        status_line = console['usb_status_line']
        for width in (80, 120, 121, 160):
            lines = [status_line(width, row) for row in range(3)]
            self.assertEqual([len(line) for line in lines], [(width + 1) // 2] * 3)
            self.assertTrue(lines[1].startswith('Reinsert the boot USB'))

    def test_boot_usb_absence_requires_both_block_entries_to_be_gone(self):
        with tempfile.TemporaryDirectory() as folder:
            blocks = Path(folder)
            state = {'usb_device': '/dev/sdb2', 'usb_parent': 'sdb', 'usb_unmounted': True}
            absent = console['boot_usb_absent']
            self.assertTrue(absent(state, blocks))
            self.assertFalse(absent(state, blocks / 'missing'))
            for field in ('sdb', 'sdb2'):
                entry = blocks / field
                entry.symlink_to('gone')
                self.assertFalse(absent(state, blocks))
                entry.unlink()
            self.assertFalse(absent(dict(state, root_storage_on_boot_usb=True), blocks))
            self.assertFalse(absent(dict(state, usb_unmounted=False), blocks))

    def test_usb_notice_requires_shutdown_ready_and_usb_verification(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            state, ready, shutdown = (root / name for name in ('state', 'ready', 'shutdown'))
            state.write_text(json.dumps({'root_storage_transport': 'nvme'}))
            ready.write_text('{"ready":true}')
            shutdown.write_text('fixture')
            shutdown.chmod(0o700)
            checks = []
            verify = lambda value: checks.append(value)
            notice = console['usb_notice'](state, ready, shutdown, verify)
            self.assertIn('USB CAN BE REMOVED NOW', notice)
            self.assertEqual(len(checks), 1)

            def mounted(value):
                raise ValueError('a USB partition is still mounted')

            notice = console['usb_notice'](state, ready, shutdown, mounted)
            self.assertIn('KEEP USB INSERTED', notice)
            ready.write_text('{"ready":false}')
            notice = console['usb_notice'](state, ready, shutdown, verify)
            self.assertIn('KEEP USB INSERTED', notice)
            self.assertEqual(len(checks), 1)

    def test_separate_root_usb_must_stay_inserted(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            state, ready, shutdown = (root / name for name in ('state', 'ready', 'shutdown'))
            state.write_text('{"root_storage_transport":"usb"}')
            ready.write_text('{"ready":true}')
            shutdown.touch(mode=0o700)
            notice = console['usb_notice'](state, ready, shutdown, lambda _: None)
            self.assertIn('USB CAN BE REMOVED NOW', notice)
            self.assertIn('separate root/Models storage USB inserted', notice)

    def test_terminal_input_is_restored_after_tui_raw_mode(self):
        master, slave = pty.openpty()
        try:
            with os.fdopen(os.dup(slave)) as source:
                restore = console['terminal_restore'](source)
                original = termios.tcgetattr(slave)
                raw = termios.tcgetattr(slave)
                raw[3] &= ~(termios.ECHO | termios.ICANON)
                termios.tcsetattr(slave, termios.TCSANOW, raw)
                restore()
                self.assertEqual(termios.tcgetattr(slave), original)
        finally:
            os.close(master)
            os.close(slave)
