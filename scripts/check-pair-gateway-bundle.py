#!/usr/bin/env python3
"""Validate the four gateway files brought to the Fedora management environment."""
import argparse
import base64
import hashlib
import json
import os
import runpy
from pathlib import Path
import subprocess
import tempfile


def encrypt(files, hostname, key_path, expected_digest, output, scratch, reader):
    device = Path('/dev/tpmrm0')
    if not device.is_char_device():
        raise ValueError('TPM resource manager is unavailable')
    if output.name != 'pair-gateway-v2.cred' or os.path.lexists(output):
        raise ValueError('Choose a fresh pair-gateway-v2.cred output')
    key = reader(key_path.parent, key_path.name)
    if hashlib.sha256(key).hexdigest() != expected_digest:
        raise ValueError('Policy public key does not match the approved SHA-256')
    policy_key = scratch / 'policy-public.pem'
    policy_key.write_bytes(key)
    payload = json.dumps({'schema': 2, 'dns_name': hostname,
                          'files': {name: base64.b64encode(data).decode('ascii')
                                    for name, data in files.items()}}).encode()
    if len(payload) > 32 * 1024:
        raise ValueError('Credential bundle exceeds the supported size')
    result = subprocess.run(
        ['/usr/bin/systemd-creds', '--name=pair-gateway-v2', '--with-key=tpm2-with-public-key',
         '--tpm2-device=' + str(device), '--tpm2-pcrs=', '--tpm2-public-key=' + str(policy_key),
         '--tpm2-public-key-pcrs=11', 'encrypt', '-', '-'],
        input=payload, capture_output=True, timeout=30, check=True)
    if (not result.stdout or len(result.stdout) > 64 * 1024
            or not base64.b64decode(b''.join(result.stdout.split()), validate=True).startswith(
                bytes.fromhex('faf7eb9341e3412ca1a436f95a29362f'))):
        raise ValueError('TPM returned an invalid encrypted bundle')
    fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(result.stdout)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', type=Path, required=True)
    parser.add_argument('--dns-name', required=True)
    parser.add_argument('--trusted-ca', type=Path, required=True)
    parser.add_argument('--output', type=Path, help='write a fresh pair-gateway-v2.cred')
    parser.add_argument('--policy-public-key', type=Path)
    parser.add_argument('--policy-key-sha256')
    args = parser.parse_args()
    if any((args.output, args.policy_public_key, args.policy_key_sha256)) and not all(
            (args.output, args.policy_public_key, args.policy_key_sha256)):
        parser.error('Encryption requires --output, --policy-public-key and --policy-key-sha256')
    companion = Path(__file__).with_name('pair-gateway.py')
    if not companion.is_file():
        companion = Path(__file__).resolve().parents[1] / 'runtime/pair-gateway.py'
    try:
        gateway = runpy.run_path(str(companion))
        if len(args.dns_name) > 253 or not gateway['DNS'].fullmatch(args.dns_name):
            raise ValueError('Invalid shared DNS name')
        reader = gateway['read_file']
        trusted_ca = reader(args.trusted_ca.parent, args.trusted_ca.name)
        if reader(args.directory, 'ca.pem') != trusted_ca:
            raise ValueError('CA does not match the approved CA file')
        files = {name: reader(args.directory, name) for name in ('fullchain.pem', 'key.pem', 'token.json')}
        files['ca.pem'] = trusted_ca
        gateway['credential_metadata'](files['token.json'])
        with tempfile.TemporaryDirectory(prefix='pair-gateway-check-', dir='/dev/shm') as scratch:
            directory = Path(scratch)
            for name in ('fullchain.pem', 'key.pem', 'ca.pem'):
                fd = os.open(directory / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, 'wb') as stream:
                    stream.write(files[name])
            gateway['verify_tls_files'](args.dns_name, directory)
            if args.output:
                encrypt(files, args.dns_name, args.policy_public_key, args.policy_key_sha256,
                        args.output, directory, reader)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f'Gateway bundle check failed ({type(error).__name__}).\n')
    print('Gateway bundle verified: DNS name, trusted CA, node key and token expiry.')
    if args.output:
        print('Created TPM-encrypted gateway bundle:', args.output)


if __name__ == '__main__':
    main()
