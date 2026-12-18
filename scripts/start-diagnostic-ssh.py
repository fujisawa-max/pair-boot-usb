#!/usr/bin/env python3
"""Run a time-limited, public-key-only SSH session from the PAIR BOOT F4 console."""

import argparse
import fcntl
import grp
import ipaddress
import os
from pathlib import Path
import pwd
import subprocess
import tempfile

USER = 'pairdiag'
F4_MARKER = Path('/run/gpu-root/standard-debug-shell.json')
KEYGEN = '/usr/bin/ssh-keygen'
KEY_TYPES = {'ssh-ed25519', 'ssh-rsa', 'ecdsa-sha2-nistp256',
             'ecdsa-sha2-nistp384', 'ecdsa-sha2-nistp521'}


def host_ip(value):
    try:
        address = ipaddress.IPv4Address(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError('IPv4 address required') from error
    if address.is_unspecified or address.is_multicast or address.is_loopback or address.is_reserved:
        raise argparse.ArgumentTypeError('Unicast LAN IPv4 address required')
    return str(address)


def read_public_key(path):
    if path.suffix != '.pub' or path.is_symlink() or not path.is_file():
        raise ValueError('Select an ordinary .pub file from the management PC.')
    with path.open(encoding='ascii') as stream:
        lines = stream.read(8193).strip().splitlines()
    fields = lines[0].split(maxsplit=2) if len(lines) == 1 and len(lines[0]) <= 8192 else []
    if len(fields) < 2 or fields[0] not in KEY_TYPES:
        raise ValueError('Expected one plain OpenSSH public key.')
    return ' '.join(fields[:2]) + '\n'


def private_accounts(work):
    users = pwd.getpwall()
    groups = grp.getgrall()
    if any(entry.pw_name == USER for entry in users) or any(entry.gr_name == USER for entry in groups):
        raise ValueError(f'{USER} already exists. Temporary SSH was not started.')
    used = {entry.pw_uid for entry in users} | {entry.pw_gid for entry in users} | {entry.gr_gid for entry in groups}
    ids = [number for number in range(1500, 1600) if number not in used]
    if len(ids) < 2:
        raise ValueError('No free UID/GID for a temporary SSH account.')
    uid, daemon_uid = ids[:2]
    home = work / 'home'
    home.mkdir(mode=0o700)
    os.chown(home, uid, uid)
    passwd = f'{USER}:x:{uid}:{uid}:PAIR diagnostics:{home}:/bin/bash\n'
    group = f'{USER}:x:{uid}:\n'
    if not any(entry.pw_name == 'sshd' for entry in users):
        passwd += f'sshd:x:{daemon_uid}:{daemon_uid}:OpenSSH:/run/sshd:/usr/bin/false\n'
        group += f'pair-sshd:x:{daemon_uid}:\n'
    for name, extra in (('passwd', passwd), ('group', group)):
        existing = (Path('/etc') / name).read_text()
        path = work / name
        path.write_text(existing.rstrip('\n') + '\n' + extra)
        path.chmod(0o644)
    # An impossible password hash lets OpenSSH check account status without PAM.
    # The configuration only accepts public-key authentication.
    (work / 'shadow').write_text(f'{USER}:NP:20000:0:99999:7:::\n')
    (work / 'shadow').chmod(0o600)


def write_config(work, args):
    path = work / 'sshd_config'
    path.write_text(
        f'Port {args.port}\nAddressFamily inet\nListenAddress {args.listen_ip}\n'
        f'HostKey {work / "host_ed25519"}\nPidFile none\n'
        f'AuthorizedKeysFile {work / "authorized_keys"}\n'
        f'AllowUsers {USER}@{args.manager_ip}\n'
        'AuthenticationMethods publickey\nPubkeyAuthentication yes\n'
        'PasswordAuthentication no\nKbdInteractiveAuthentication no\n'
        'PermitRootLogin no\nUsePAM no\nStrictModes yes\n'
        'DisableForwarding yes\nPermitTunnel no\nPermitUserRC no\n'
        'LoginGraceTime 20\nMaxAuthTries 3\nMaxSessions 1\nLogLevel VERBOSE\n'
    )
    return path


def run_session(args, key):
    with tempfile.TemporaryDirectory(prefix='pair-diagnostic-ssh-', dir='/run') as temporary:
        work = Path(temporary)
        work.chmod(0o711)
        private_accounts(work)
        keys = work / 'authorized_keys'
        keys.write_text(key)
        # sshd reads authorized_keys as the login user. Only root may modify it.
        keys.chmod(0o644)
        subprocess.run([KEYGEN, '-l', '-f', str(keys)], check=True, stdout=subprocess.DEVNULL)
        host_key = work / 'host_ed25519'
        subprocess.run([KEYGEN, '-q', '-t', 'ed25519', '-N', '', '-f', str(host_key)], check=True)
        fingerprint = subprocess.check_output(
            [KEYGEN, '-l', '-f', str(host_key.with_suffix('.pub'))], text=True).split()[1]
        config = write_config(work, args)
        unit = work.name + '.service'
        binds = ' '.join(f'{work / name}:/etc/{name}' for name in ('passwd', 'group', 'shadow'))
        print(f'SSH: ssh -p {args.port} {USER}@{args.listen_ip}', flush=True)
        print(f'Host fingerprint: {fingerprint}', flush=True)
        print(f'Allowed source: {args.manager_ip}. Limit: {args.minutes} minutes. Ctrl+C stops SSH.', flush=True)
        print(f'On this node: journalctl -u {unit}', flush=True)
        try:
            subprocess.run([
                '/usr/bin/systemd-run', '--wait', '--collect', f'--unit={unit}', '--service-type=notify',
                f'--property=BindReadOnlyPaths={binds}', '--property=RuntimeDirectory=sshd',
                '--property=TimeoutStartSec=15', '--property=TimeoutStopSec=5',
                f'--property=RuntimeMaxSec={args.minutes * 60}', '--property=NoNewPrivileges=yes',
                '--property=PrivateTmp=yes', '--property=ProtectHome=yes',
                '--property=InaccessiblePaths=-/run/gpu-root/ntfs -/models',
                '/usr/sbin/sshd', '-D', '-e', '-f', str(config),
            ], check=True)
        except KeyboardInterrupt:
            print('\nStopping temporary SSH.', flush=True)
        finally:
            subprocess.run(['/usr/bin/systemctl', 'stop', unit], check=False, timeout=15,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--listen-ip', required=True, type=host_ip, help='wired IPv4 address of this node')
    parser.add_argument('--manager-ip', required=True, type=host_ip, help='fixed source IPv4 address of the management PC')
    parser.add_argument('--public-key', required=True, type=Path, help='management PC OpenSSH .pub file')
    parser.add_argument('--port', default=2222, type=int)
    parser.add_argument('--minutes', default=30, type=int)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535 or not 1 <= args.minutes <= 1440:
        parser.error('Use a valid port and a time limit from 1 to 1440 minutes.')
    if os.geteuid() != 0 or not F4_MARKER.is_file() or not os.isatty(0) or os.ttyname(0) != '/dev/tty4':
        parser.error('Run this script directly from the PAIR BOOT F4 root console.')
    try:
        key = read_public_key(args.public_key)
        with Path('/run/pair-diagnostic-ssh.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            run_session(args, key)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f'Temporary SSH: {error}\n')


if __name__ == '__main__':
    main()
