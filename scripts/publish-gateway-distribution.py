#!/usr/bin/env python3
"""Verify signed gateway documents before publishing them to a static HTTPS root."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import time

KINDS = {'pair-gateway.json': 'pair-gateway-settings', 'token.json': 'pair-gateway-tokens'}


def publish(gateway, source, root, dns, key):
    if len(dns) > 253 or not gateway['DNS'].fullmatch(dns):
        raise ValueError('Invalid gateway DNS name')
    read = gateway['read_file']
    target = root / dns
    if root.is_symlink() or not root.is_dir() or target.is_symlink():
        raise ValueError('Publication requires an ordinary document root')
    incoming = {name: read(source, name) for name in KINDS}
    if sum(len(data) for data in incoming.values()) * 4 // 3 + 100 > gateway['LIMIT']:
        raise ValueError('Signed pair exceeds the node cache size limit')
    root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(root_fd, fcntl.LOCK_EX)
        for name, kind in KINDS.items():
            doc, digest = gateway['verify_distribution'](incoming[name], dns, kind, key)
            if doc['expires_at'] <= time.time():
                raise ValueError('Distribution document has expired')
            payload = json.dumps(doc['data'])
            if name == 'pair-gateway.json':
                cfg = gateway['settings'](payload)
                if cfg['dns_name'] != dns or cfg['generation'] != doc['generation']:
                    raise ValueError('Settings do not match signed distribution metadata')
            else:
                gateway['credential_metadata'](payload, allow_inactive=True)
            existing = read(target, name, optional=True) if target.exists() else None
            if existing is not None:
                old, old_digest = gateway['verify_distribution'](existing, dns, kind, key)
                if (doc['generation'] < old['generation']
                        or (doc['generation'] == old['generation'] and digest != old_digest)):
                    raise ValueError('Distribution generation went backwards or was reused')
        target.mkdir(mode=0o755, exist_ok=True)
        # Stage both before replacing either. Each URL always serves a complete file.
        with tempfile.TemporaryDirectory(dir=target) as directory:
            staging = Path(directory)
            for name, data in incoming.items():
                path = staging / name
                path.write_bytes(data)
                path.chmod(0o644)
            for name in incoming:
                (staging / name).replace(target / name)
    finally:
        os.close(root_fd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True, type=Path, help='directory containing signed files')
    parser.add_argument('--root', required=True, type=Path, help='existing HTTPS document root')
    parser.add_argument('--dns-name', required=True)
    parser.add_argument('--public-key', required=True, type=Path)
    args = parser.parse_args()
    gateway = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'runtime/pair-gateway.py'))
    try:
        key = gateway['read_file'](args.public_key.parent, args.public_key.name)
        publish(gateway, args.source, args.root, args.dns_name, key)
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as error:
        parser.exit(1, f'Distribution publication stopped ({type(error).__name__}).\n')
    print(f'Published signed documents for {args.dns_name}')


if __name__ == '__main__':
    main()
