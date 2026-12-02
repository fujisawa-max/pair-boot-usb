#!/usr/bin/env python3
"""Enroll or restore a gateway bundle for the current measured boot."""
import argparse
import base64
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import tempfile

STATE = Path('/run/gpu-root')
NAME = 'pair-gateway-v1'
FILES = ('fullchain.pem', 'key.pem', 'ca.pem', 'token.json')
DEST = Path('/run/pair-gateway-credentials')
DEVICE = Path('/dev/tpmrm0')
LIMIT = 64 * 1024
SIGNED_NAME = 'pair-gateway-v2'
PCR_SIGNATURE = Path('/run/systemd/tpm2-pcr-signature.json')
# systemd v257 creds-util.h: TPM2 HMAC with an authorized PCR public key.
SIGNED_TPM_FORMAT = bytes.fromhex('faf7eb9341e3412ca1a436f95a29362f')


def crypto(action, data, *options, name=NAME):
    result = subprocess.run(
        ['/usr/bin/systemd-creds', '--name=' + name, '--tpm2-device=' + str(DEVICE),
         *options, action, '-', '-'], input=data, capture_output=True, timeout=30)
    if result.returncode or not result.stdout or len(result.stdout) > LIMIT:
        raise ValueError(f'TPM credential {action} failed (status {result.returncode})')
    return result.stdout


def restore_bundle(gateway, storage, boot, binding):
    encrypted = gateway['read_file'](storage, SIGNED_NAME + '.cred', optional=True)
    if encrypted is not None:
        if (not boot.get('uki_root_bound') or not PCR_SIGNATURE.is_file()
                or PCR_SIGNATURE.is_symlink() or len(encrypted) > LIMIT):
            raise ValueError('Signed PCR restore requires a root-bound UKI and its policy signature')
        header = base64.b64decode(b''.join(encrypted.split()), validate=True)
        if not header.startswith(SIGNED_TPM_FORMAT):
            raise ValueError('Expected systemd TPM2 credential with signed PCR policy')
        bundle = gateway['parse'](crypto('decrypt', encrypted,
                                        '--tpm2-signature=' + str(PCR_SIGNATURE), name=SIGNED_NAME))
        if bundle.get('schema') != 2 or not isinstance(bundle.get('dns_name'), str):
            raise ValueError('Signed PCR credential belongs to a different gateway')
        return bundle
    encrypted = gateway['read_file'](storage, NAME + '.cred', optional=True)
    if encrypted is None:
        return None
    if len(encrypted) > LIMIT:
        raise ValueError('Invalid encrypted bundle')
    bundle = gateway['parse'](crypto('decrypt', encrypted))
    if bundle['binding'] != binding:
        raise ValueError('Gateway credential binding does not match this boot')
    return bundle


def write(directory, name, data):
    fd = os.open(directory / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('enroll', 'restore'))
    args = parser.parse_args()
    try:
        gateway = runpy.run_path(str(Path(__file__).with_name('pair-gateway.py')))
        storage = gateway['registered_storage']()
        if storage is None:
            return
        signed = args.action == 'restore' and os.path.lexists(storage / (SIGNED_NAME + '.cred'))
        configured = None if signed else gateway['configured_gateway']()
        if not signed and configured is None:
            return
        boot = json.loads((STATE / 'state.json').read_text())
        observation = boot['boot_observation']
        digest = boot.get('verified_root_sha256', '')
        mode = boot.get('mode')
        eligible = mode == 'Normal' or (args.action == 'restore' and mode == 'Unlock'
                                        and boot.get('uki_root_bound') is True)
        if (os.geteuid() != 0 or not eligible
                or observation.get('secure_boot') is not True or observation.get('setup_mode') is not False
                or not re.fullmatch('[0-9a-f]{64}', digest) or not DEVICE.is_char_device()
                or not Path('/sys/firmware/efi/efivars/StubInfo-4a67b082-0a4c-41cf-b6c7-440b29bb8c4f').is_file()):
            raise ValueError('Enabled gateway on a verified UKI with TPM is required')
        cfg = configured[1] if configured is not None else None
        binding = {'root_sha256': digest, 'gateway': cfg}
        with tempfile.TemporaryDirectory(prefix='pair-tpm-', dir='/run') as scratch:
            temporary = Path(scratch)
            checked = temporary / 'checked'
            checked.mkdir(mode=0o700)
            if args.action == 'enroll':
                gateway['setup_credentials'](cfg['dns_name'], checked)
                files = {name: base64.b64encode(gateway['read_credential'](name)).decode('ascii')
                         for name in FILES}
                data = json.dumps({'binding': binding, 'files': files}).encode()
                if len(data) > LIMIT // 2:
                    raise ValueError('Gateway credential bundle is too large')
                write(STATE, NAME + '.cred', crypto('encrypt', data, '--with-key=tpm2', '--tpm2-pcrs=7+11'))
                print('Created /run/gpu-root/' + NAME + '.cred')
                return
            if os.path.lexists(DEST):
                raise ValueError('Existing RAM credentials')
            bundle = restore_bundle(gateway, storage, boot, binding)
            if bundle is None:
                print('Gateway TPM restore skipped: no enrolled bundle')
                return
            files = {name: base64.b64decode(content, validate=True)
                     for name, content in bundle['files'].items()}
            distributed = 'gateway-distribution.json' in files
            if distributed:
                if not signed:
                    raise ValueError('Distribution requires signed PCR credentials')
                hostname = bundle['dns_name']
            else:
                configured = gateway['configured_gateway']()
                if configured is None:
                    return
                hostname = configured[1]['dns_name']
                if signed and bundle['dns_name'] != hostname:
                    raise ValueError('Credential is bound to a different gateway')
            gateway['validate_credential_files'](files, hostname)
            source = temporary / 'credentials'
            source.mkdir(mode=0o700)
            for name, content in files.items():
                write(source, name, content)
            gateway['setup_credentials'](hostname, checked, source=source, tls_only=distributed)
            source.rename(DEST)
            print('Gateway TPM restore passed')
    except (OSError, ValueError, KeyError, AttributeError, TypeError, subprocess.SubprocessError) as error:
        parser.exit(1, f'Gateway TPM operation stopped ({type(error).__name__}).\n')


if __name__ == '__main__':
    main()
