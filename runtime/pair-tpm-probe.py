#!/usr/bin/env python3
"""Exercise TPM sealing and boot-time unsealing with a fixed test value."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

NAME = 'pair-tpm-probe'
VALUE = b'PAIR BOOT TPM test\n'
STATE = Path('/run/gpu-root')


def command(action, options, data):
    return subprocess.run(
        ['/usr/bin/systemd-creds', '--name=' + NAME, *options, action, '-', '-'],
        input=data, capture_output=True, timeout=20, check=True).stdout


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('enroll', 'probe'))
    args = parser.parse_args()
    try:
        boot = json.loads((STATE / 'state.json').read_text())
        observation = boot.get('boot_observation', {})
        if (os.geteuid() != 0 or boot.get('mode') != 'Normal'
                or observation.get('secure_boot') is not True
                or observation.get('setup_mode') is not False
                or observation.get('dm_verity_root') is not True
                or not Path('/dev/tpmrm0').is_char_device()
                or not Path('/sys/firmware/efi/efivars/StubInfo-4a67b082-0a4c-41cf-b6c7-440b29bb8c4f').is_file()):
            raise ValueError('Normal UKI, Secure Boot, dm-verity and a TPM resource manager are required')
        name = boot['storage_directory']
        mount = STATE / 'ntfs'
        if Path(name).name != name or name in ('', '.', '..') or not mount.is_mount():
            raise ValueError('Registered storage is unavailable')
        directory = mount / name
        blob = directory / (NAME + '.cred')
        if args.action == 'enroll':
            data = command('encrypt', ['--with-key=tpm2', '--tpm2-device=/dev/tpmrm0',
                                       '--tpm2-pcrs=7+11'], VALUE)
            target = STATE / blob.name
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'wb') as stream:
                stream.write(data)
            print(f'Created {target}. Copy it to the registered storage directory to enable the next-boot probe.')
            return 0
        read_file = __import__('runpy').run_path(str(Path(__file__).with_name('pair-gateway.py')))['read_file']
        data = read_file(directory, blob.name, optional=True)
        if data is None:
            print('TPM probe skipped: no enrolled test blob')
            return 0
        if command('decrypt', ['--tpm2-device=/dev/tpmrm0'], data) != VALUE:
            raise ValueError('TPM probe plaintext mismatch')
        print('TPM probe passed: test value decrypted')
        return 0
    except subprocess.CalledProcessError as error:
        print(f'TPM probe failed: systemd-creds exited {error.returncode}', file=sys.stderr)
        if error.stderr:
            print(error.stderr.decode(errors='replace')[:2000], file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as error:
        print(f'TPM probe stopped: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
