#!/usr/bin/env python3
"""Supervise the unprivileged PAIR TUI and explicit local power choices."""
import json
import os
from pathlib import Path
import re
import runpy
import signal
import subprocess
import sys
import termios


def boot_usb_absent(state, block_devices=Path('/sys/class/block')):
    if state.get('usb_unmounted') is not True or state.get('root_storage_on_boot_usb') is True:
        return False
    device = state.get('usb_device', '')
    parent = state.get('usb_parent', '')
    if not re.fullmatch(r'/dev/[A-Za-z0-9._+-]+', device) or not re.fullmatch(r'[A-Za-z0-9_+-][A-Za-z0-9._+-]*', parent):
        return False
    if not block_devices.is_dir():
        return False
    for name in (Path(device).name, parent):
        try:
            (block_devices / name).lstat()
        except FileNotFoundError:
            continue
        return False
    return True


def usb_notice(state_path=Path('/run/gpu-root/state.json'),
               shutdown_state=Path('/run/gpu-root/shutdown-ready.json'),
               shutdown=Path('/run/initramfs/shutdown'), verify=None):
    try:
        state = json.loads(state_path.read_text())
        if json.loads(shutdown_state.read_text()).get('ready') is not True or not os.access(shutdown, os.X_OK):
            raise ValueError('RAM shutdown environment is not ready')
        if boot_usb_absent(state):
            return 'BOOT USB: NOT CONNECTED'
        if verify is None:
            verify = runpy.run_path(str(Path(__file__).with_name('announce-usb-ready.py')))['verify']
        verify(state)
        notice = 'USB CAN BE REMOVED NOW: the boot USB is no longer in use.'
        if state.get('root_storage_transport') == 'usb':
            notice += '\nKeep the separate root/Models storage USB inserted until shutdown.'
        return notice
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as error:
        return 'KEEP USB INSERTED: removal was not verified.\nReason: ' + str(error)


def usb_status(*, color_only=False, foreground_only=False):
    # Use fixed strings in the tmux status. The menu retains detailed reasons.
    notice = usb_notice()
    if notice == 'BOOT USB: NOT CONNECTED':
        message, background, foreground = notice, 'yellow', 'black'
    elif notice.startswith('USB CAN BE REMOVED NOW:'):
        message, background, foreground = 'BOOT USB: SAFE TO REMOVE', 'blue', 'white'
    else:
        message, background, foreground = 'BOOT USB: KEEP CONNECTED (removal not verified)', 'red', 'white'
    if color_only:
        return background
    if foreground_only:
        return foreground
    return message


def usb_status_line(width, row):
    left_width = (width + 1) // 2
    if row == -1:
        right_width = width - left_width
        version = runpy.run_path(str(Path(__file__).with_name('boot-banner.py')))['image_version']()
        label = f' PAIR Boot USB {version} '
        left = '──' + label if len(label) + 2 <= left_width else ''
        return left.ljust(left_width, '─') + ('┬' + '─' * (right_width - 1) if right_width else '')
    lines = (
        usb_status() if row == 0 else '',
        'Reinsert the boot USB before rebooting.',
        'Keep any separate root/Models USB connected until shutdown.',
    )
    if width < 120 and row == 2:
        return 'Keep root/Models USB inserted.'[:left_width].ljust(left_width)
    return lines[row][:left_width].ljust(left_width)


def start_pair():
    # This existing launcher drops UID and groups before executing PAIR.
    return subprocess.run(['/usr/local/bin/gpu-pair'], check=False).returncode


def request_power(action):
    # Do not wait for the shutdown job that will stop this very service.
    return subprocess.run(['/usr/bin/systemctl', '--no-block', action], check=False).returncode


def wait_for_shutdown():
    # Default SIGTERM terminates this supervisor; never reopen the menu here.
    while True:
        signal.pause()


def terminal_restore(source):
    if not source.isatty():
        return lambda: None
    descriptor = source.fileno()
    settings = termios.tcgetattr(descriptor)
    return lambda: termios.tcsetattr(descriptor, termios.TCSAFLUSH, settings)


def menu(notice, source, output, launch=start_pair, power=request_power, wait=wait_for_shutdown,
         restore=None, autostart=False):
    first = True
    pair_result = None
    while True:
        if restore is not None:
            # Recover canonical input even if the TUI crashed in raw mode.
            restore()
        if output.isatty():
            print('\033[0m\033[?25h', end='', file=output)
        banner = runpy.run_path(str(Path(__file__).with_name('boot-banner.py')))
        banner['display'](output)
        diagnostics = ' | Ctrl+Alt+F2: diagnostics' if Path('/run/gpu-root/standard-diagnostics.json').is_file() else ''
        print('Ctrl+Alt+F1: logs' + diagnostics + ' | Ctrl+Alt+F3: PAIR', file=output)
        print(('USB check at startup:\n' + notice), file=output)
        print('Reinsert the boot USB before booting this PC again.', file=output)
        if pair_result is not None:
            print('\n' + pair_result, file=output)
        if autostart:
            autostart = False
            print('Starting PAIR automatically.', file=output, flush=True)
            try:
                pair_result = f'PAIR exited (status={launch()}).'
                first = False
            except OSError as error:
                pair_result = f'PAIR could not start: {error}'
            continue
        print('\n1. ' + ('Start PAIR' if first else 'Restart PAIR'), file=output)
        print('2. Restart PC\n3. Power off PC', file=output)
        print('Choose 1-3 [Enter = 1]: ', end='', file=output, flush=True)
        line = source.readline()
        if line == '':
            print('\nConsole input closed; no power action requested.', file=output, flush=True)
            return 0
        choice = line.strip() or '1'
        if choice == '1':
            try:
                status = launch()
                first = False
                pair_result = f'PAIR exited (status={status}).'
            except OSError as error:
                pair_result = f'PAIR could not start: {error}'
        elif choice in ('2', '3'):
            action = {'2': 'reboot', '3': 'poweroff'}[choice]
            try:
                status = power(action)
            except OSError as error:
                print(f'\nPower request failed: {error}', file=output, flush=True)
                continue
            if status != 0:
                print(f'\nPower request rejected (status={status}); PC remains running.', file=output, flush=True)
                continue
            print('\nShutdown/restart requested. Wait; do not unplug root storage.', file=output, flush=True)
            wait()
            return 0
        else:
            print('\nEnter 1, 2 or 3. No action was taken.', file=output, flush=True)


def main():
    if os.geteuid() != 0 or not Path('/run/gpu-root/state.json').is_file():
        sys.exit('Managed GPU Linux root and service privileges are required.')
    if len(sys.argv) == 4 and sys.argv[1] == '--usb-status-line':
        width, row = map(int, sys.argv[2:])
        if not 1 <= width <= 10000 or not -1 <= row <= 2:
            return 1
        print(usb_status_line(width, row))
        return 0
    if sys.argv[1:] in (['--usb-status'], ['--usb-status-color'], ['--usb-status-foreground']):
        print(usb_status(color_only=sys.argv[1] == '--usb-status-color',
                         foreground_only=sys.argv[1] == '--usb-status-foreground'))
        return 0
    tmux = Path('/usr/bin/tmux')
    config = Path('/usr/lib/gpu-root/pair-console-tmux.conf')
    if (sys.argv[1:] != ['--console-pane'] and sys.stdin.isatty() and sys.stdout.isatty()
            and tmux.is_file() and config.is_file()):
        # PID 1 supervises the client and server in the same service cgroup.
        os.execv(tmux, [str(tmux), '-S', '/run/gpu-root/pair-console.sock',
                         '-f', str(config), 'new-session', '-s', 'pair',
                         '/usr/bin/python3', '/usr/lib/gpu-root/pair-console.py', '--console-pane'])
    # Ctrl-C may stop PAIR, but must not kill the menu supervisor. A caught
    # handler is reset to the default when the child execs the PAIR launcher.
    signal.signal(signal.SIGINT, lambda *_: None)
    state = Path('/run/gpu-root')
    autostart = False
    if Path('/etc/gpu-root/unattended-trial').is_file():
        boot = json.loads((state / 'state.json').read_text())
        observations = boot.get('boot_observation', {})
        mode = boot.get('mode')
        eligible = mode == 'Normal' or (mode == 'Unlock' and boot.get('uki_root_bound') is True)
        if (eligible and boot.get('verified_root_sha256')
                and observations.get('secure_boot') is True
                and observations.get('setup_mode') is False
                and Path('/sys/firmware/efi/efivars/StubInfo-4a67b082-0a4c-41cf-b6c7-440b29bb8c4f').is_file()):
            try:
                with (state / 'pair-autostart-attempted').open('xb'):
                    autostart = True
            except FileExistsError:
                pass
    return menu(usb_notice(), sys.stdin, sys.stdout, restore=terminal_restore(sys.stdin),
                autostart=autostart)


if __name__ == '__main__':
    sys.exit(main())
