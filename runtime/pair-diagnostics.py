#!/usr/bin/env python3
"""Display a fixed set of boot and PAIR diagnostics on the local console."""
import subprocess
import sys


UNITS = ('dbus.service', 'systemd-logind.service', 'gpu-pair.service', 'gpu-pair-session.service')


def display(command, output):
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True,
                                text=True, errors='replace', timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        print('Diagnostic command unavailable or timed out.', file=output)
        return
    for line in (result.stdout or result.stderr).splitlines():
        print(''.join(c if c.isprintable() else '?' for c in line)[:240], file=output)


def main(source=sys.stdin, output=sys.stdout):
    while True:
        if output.isatty():
            print('\033[2J\033[H', end='', file=output)
        print('PAIR BOOT diagnostics | Ctrl+Alt+F3: PAIR', file=output)
        display(['/usr/bin/systemctl', '--no-pager', 'show',
                 '--property=Id,ActiveState,SubState,Result,ExecMainStatus', *UNITS], output)
        display(['/usr/bin/journalctl', '--boot', '--no-pager', '--lines=18', '--output=short-monotonic',
                 *(f'--unit={unit}' for unit in UNITS)], output)
        print('\nEnter to refresh.', file=output, flush=True)
        if source.readline() == '':
            return


if __name__ == '__main__':
    main()
