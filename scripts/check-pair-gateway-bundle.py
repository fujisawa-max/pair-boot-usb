#!/usr/bin/env python3
"""Validate gateway enrollment files brought to the Fedora management environment."""
import argparse
import base64
import hashlib
import json
import os
import runpy
from pathlib import Path
import subprocess
import tempfile

_paths = runpy.run_path(str(Path(__file__).with_name('pair_key_paths.py')))
gateway_dir = _paths['gateway_dir']
policy_public = _paths['policy_public']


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
    parser.add_argument('--trusted-ca', type=Path)
    parser.add_argument('--keys-root', type=Path)
    parser.add_argument('--cluster', default=os.environ.get('PAIR_CLUSTER_ID'))
    parser.add_argument('--policy', default=os.environ.get('PAIR_TPM_POLICY_ID', 'pair-boot'))
    parser.add_argument('--output', type=Path, help='write a fresh pair-gateway-v2.cred')
    parser.add_argument('--policy-public-key', type=Path)
    parser.add_argument('--policy-key-sha256')
    args = parser.parse_args()
    try:
        if args.trusted_ca is None:
            args.trusted_ca = gateway_dir(args.keys_root, args.cluster, args.dns_name) / 'ca.pem'
        if args.output and args.policy_public_key is None:
            args.policy_public_key = policy_public(args.keys_root, args.policy)
    except ValueError as error:
        parser.error(str(error))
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
        files = {name: reader(args.directory, name) for name in ('fullchain.pem', 'key.pem')}
        files['ca.pem'] = trusted_ca
        for name in ('token.json', *gateway['DISTRIBUTION_FILES']):
            content = reader(args.directory, name, optional=True)
            if content is not None:
                files[name] = content
        gateway['validate_credential_files'](files, args.dns_name)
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
    print('Gateway bundle verified: DNS name, trusted CA, node key and configured access mode.')
    if args.output:
        print('Created TPM-encrypted gateway bundle:', args.output)


if __name__ == '__main__':
    main()
