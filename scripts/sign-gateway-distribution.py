#!/usr/bin/env python3
"""Sign one PAIR Gateway distribution document on the administrator's PC."""
import argparse
import base64
import json
import os
from pathlib import Path
import runpy
import subprocess
import time

from pair_key_paths import gateway_dir


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--dns-name', required=True)
    parser.add_argument('--generation', required=True, type=int)
    parser.add_argument('--expires-at', required=True, type=int, help='UTC Unix timestamp')
    parser.add_argument('--signing-key', type=Path)
    parser.add_argument('--keys-root', type=Path)
    parser.add_argument('--cluster', default=os.environ.get('PAIR_CLUSTER_ID'))
    args = parser.parse_args()
    gateway = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'runtime/pair-gateway.py'))
    try:
        kinds = {'pair-gateway.json': 'pair-gateway-settings', 'token.json': 'pair-gateway-tokens'}
        kind = kinds[args.output.name]
        if (len(args.dns_name) > 253 or not gateway['DNS'].fullmatch(args.dns_name)
                or not gateway['integer'](args.generation, 1, 2**31 - 1)
                or not gateway['integer'](args.expires_at, int(time.time()) + 1, 2**63 - 1)):
            raise ValueError('Invalid distribution metadata')
        if args.signing_key is None:
            args.signing_key = gateway_dir(args.keys_root, args.cluster, args.dns_name) / 'distribution-signing-private.pem'
        source = gateway['read_file'](args.input.parent, args.input.name)
        if kind == 'pair-gateway-settings':
            cfg = gateway['settings'](source)
            if cfg['dns_name'] != args.dns_name or cfg['generation'] != args.generation:
                raise ValueError('Settings DNS name or generation differs from signing arguments')
        else:
            gateway['credential_metadata'](source, allow_inactive=True)
        payload = json.dumps({'schema': 1, 'kind': kind, 'dns_name': args.dns_name,
                              'generation': args.generation, 'expires_at': args.expires_at,
                              'data': gateway['parse'](source)}, sort_keys=True, separators=(',', ':')).encode()
        signature = subprocess.run(['/usr/bin/openssl', 'dgst', '-sha256', '-sign', str(args.signing_key)],
                                   input=payload, stdout=subprocess.PIPE, check=True).stdout
        envelope = json.dumps({'payload': base64.b64encode(payload).decode('ascii'),
                               'signature': base64.b64encode(signature).decode('ascii')}).encode()
        if len(envelope) > gateway['LIMIT'] or len(signature) > 8192:
            raise ValueError('Distribution file exceeds the size limit')
        with args.output.open('xb') as output:
            output.write(envelope + b'\n')
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as error:
        parser.exit(1, f'Distribution signing stopped ({type(error).__name__}).\n')


if __name__ == '__main__':
    main()
