"""Validate the F4 SSH command without running a server or generating keys."""

import argparse
import contextlib
import io
from pathlib import Path
import runpy
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import patch

SSH = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'scripts/start-diagnostic-ssh.py'))


class DiagnosticSshTests(unittest.TestCase):
    def test_only_explicit_ipv4_hosts(self):
        self.assertEqual(SSH['host_ip']('192.0.2.10'), '192.0.2.10')
        for value in ('0.0.0.0', '::1', '192.0.2.0/24', '127.0.0.1', '224.0.0.1', '255.255.255.255'):
            with self.subTest(value=value), self.assertRaises(argparse.ArgumentTypeError):
                SSH['host_ip'](value)

    def test_server_is_key_only_and_interruption_stops_its_own_unit(self):
        args = argparse.Namespace(listen_ip='192.0.2.10', manager_ip='192.0.2.20', port=2222, minutes=5)
        run_session = SSH['run_session']
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            def run(argv, **kwargs):
                if argv[0] == '/usr/bin/systemd-run':
                    self.assertIn('--property=RuntimeMaxSec=300', argv)
                    self.assertIn('--property=NoNewPrivileges=yes', argv)
                    self.assertIn(f'--property=BindReadOnlyPaths={work}/passwd:/etc/passwd '
                                  f'{work}/group:/etc/group {work}/shadow:/etc/shadow', argv)
                    self.assertEqual(stat.S_IMODE((work / 'authorized_keys').stat().st_mode), 0o644)
                    config = Path(argv[-1]).read_text().splitlines()
                    for line in ('ListenAddress 192.0.2.10', 'AllowUsers pairdiag@192.0.2.20',
                                 'AuthenticationMethods publickey', 'PasswordAuthentication no',
                                 'KbdInteractiveAuthentication no', 'PermitRootLogin no', 'DisableForwarding yes'):
                        self.assertIn(line, config)
                    raise KeyboardInterrupt
            with patch.dict(run_session.__globals__, {'private_accounts': lambda _: None}), \
                 patch('tempfile.TemporaryDirectory', return_value=contextlib.nullcontext(directory)), \
                 patch('subprocess.run', side_effect=run) as launched, \
                 patch('subprocess.check_output', return_value='256 SHA256:fixture node (ED25519)'), \
                 contextlib.redirect_stdout(io.StringIO()):
                run_session(args, 'ssh-ed25519 fixture\n')
            self.assertEqual(launched.call_args.args[0],
                             ['/usr/bin/systemctl', 'stop', work.name + '.service'])

    def test_public_key_file_is_one_plain_key(self):
        with tempfile.TemporaryDirectory() as directory:
            key = Path(directory) / 'manager.pub'
            key.write_text('ssh-ed25519 fixture comment\n')
            self.assertEqual(SSH['read_public_key'](key), 'ssh-ed25519 fixture\n')
            key.write_text('command="bad" ssh-ed25519 fixture\n')
            with self.assertRaises(ValueError):
                SSH['read_public_key'](key)
