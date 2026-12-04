#!/usr/bin/env python3
"""Validate gateway enrollment files brought to the Fedora management environment."""
import argparse
import base64
import hashlib
import json
import os
import re
import runpy
from pathlib import Path
import subprocess
import tempfile

_paths = runpy.run_path(str(Path(__file__).with_name('pair_key_paths.py')))
gateway_dir = _paths['gateway_dir']
policy_public = _paths['policy_public']
component = _paths['component']
OUTPUT_NAME = 'pair-gateway-v2.cred'


def read_digest(path, reader):
    lines = reader(path.parent, path.name).decode('ascii').strip().splitlines()
    if len(lines) != 1:
        raise ValueError('Expected one SHA-256 record')
    match = re.fullmatch(r'([0-9a-fA-F]{64})(?:[ \t]+\S[^\r\n]*)?', lines[0])
    if not match:
        raise ValueError('Invalid SHA-256 record')
    return match[1].lower()


def node_output(root, node):
    root = root.absolute()
    if root != root.resolve(strict=True) or not root.is_dir():
        raise ValueError('Use an existing output root without symbolic links')
    directory = root / component(node)
    if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
        raise ValueError('Unsafe node output directory')
    return directory / OUTPUT_NAME


def encrypt(files, hostname, key_path, expected_digest, output, scratch, reader, create_node_dir=False):
    device = Path('/dev/tpmrm0')
    if not device.is_char_device():
        raise ValueError('TPM resource manager is unavailable')
    if output.name != OUTPUT_NAME or os.path.lexists(output):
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
    if create_node_dir:
        output.parent.mkdir(mode=0o700, exist_ok=True)
        dir_fd = os.open(output.parent, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fd = os.open(output.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o600, dir_fd=dir_fd)
        finally:
            os.close(dir_fd)
    else:
        fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(result.stdout)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', type=Path)
    parser.add_argument('--node', help='node folder name under the selected gateway')
    parser.add_argument('--dns-name', required=True)
    parser.add_argument('--trusted-ca', type=Path)
    parser.add_argument('--keys-root', type=Path)
    parser.add_argument('--cluster', default=os.environ.get('PAIR_CLUSTER_ID'))
    parser.add_argument('--policy', default=os.environ.get('PAIR_TPM_POLICY_ID', 'pair-boot'))
    outputs = parser.add_mutually_exclusive_group()
    outputs.add_argument('--output', type=Path, help='write a fresh pair-gateway-v2.cred')
    outputs.add_argument('--output-root', type=Path, help='write under the selected node name')
    parser.add_argument('--policy-public-key', type=Path)
    digests = parser.add_mutually_exclusive_group()
    digests.add_argument('--policy-key-sha256')
    digests.add_argument('--policy-key-sha256-file', type=Path)
    args = parser.parse_args()
    if not args.directory and not args.node:
        parser.error('Choose --directory or --node')
    if args.output_root and not args.node:
        parser.error('--output-root requires --node')
    try:
        if args.node:
            component(args.node)
        if args.directory is None:
            nodes = gateway_dir(args.keys_root, args.cluster, args.dns_name) / 'nodes'
            args.directory = nodes / args.node
            if nodes.is_symlink() or args.directory.is_symlink():
                raise ValueError('Unsafe node input directory')
        if args.output_root:
            args.output = node_output(args.output_root, args.node)
        if args.trusted_ca is None:
            args.trusted_ca = gateway_dir(args.keys_root, args.cluster, args.dns_name) / 'ca.pem'
        if args.output and args.policy_public_key is None:
            args.policy_public_key = policy_public(args.keys_root, args.policy)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    expected_digest = args.policy_key_sha256 or args.policy_key_sha256_file
    if any((args.output, args.policy_public_key, expected_digest)) and not all(
            (args.output, args.policy_public_key, expected_digest)):
        parser.error('Encryption requires an output, policy public key and approved SHA-256')
    companion = Path(__file__).with_name('pair-gateway.py')
    if not companion.is_file():
        companion = Path(__file__).resolve().parents[1] / 'runtime/pair-gateway.py'
    try:
        gateway = runpy.run_path(str(companion))
        if len(args.dns_name) > 253 or not gateway['DNS'].fullmatch(args.dns_name):
            raise ValueError('Invalid shared DNS name')
        reader = gateway['read_file']
        if args.policy_key_sha256_file:
            expected_digest = read_digest(args.policy_key_sha256_file, reader)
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
                encrypt(files, args.dns_name, args.policy_public_key, expected_digest,
                        args.output, directory, reader, create_node_dir=bool(args.output_root))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f'Gateway bundle check failed ({type(error).__name__}).\n')
    print('Gateway bundle verified: DNS name, trusted CA, node key and configured access mode.')
    if args.output:
        print('Created TPM-encrypted gateway bundle:', args.output)


if __name__ == '__main__':
    main()
