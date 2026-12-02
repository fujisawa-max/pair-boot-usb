#!/usr/bin/env python3
"""Prepare Normal-mode inputs for a PAIR Unified Kernel Image."""
import argparse
import json
from pathlib import Path
import runpy


ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tree', type=Path, required=True)
    parser.add_argument('--trusted-signer', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    try:
        integrity = runpy.run_path(str(ROOT / 'runtime/boot-integrity.py'))
        verity = []
        signed_metadata = integrity['verify_master'](
            args.tree, args.trusted_signer, verity_result=verity)
        if signed_metadata is None or not verity:
            raise ValueError('A signed MASTER with dm-verity is required')
        metadata = json.loads(signed_metadata)
        cmdline = runpy.run_path(str(ROOT / 'scripts/generate-boot-menu.py'))['normal_cmdline']
        parameters = (cmdline(metadata['usb_data_uuid'], shared_registry=True)
                      + ' gpu_root.uki_root_sha256=' + metadata['sha256'])
        output = args.output.parent.resolve() / args.output.name
        workspace = (ROOT / 'build').resolve()
        if not output.parent.is_relative_to(workspace):
            raise ValueError('Choose an output below a version workspace in build/')
        parents = output.parent.relative_to(workspace).parts
        if not parents or not parents[0].startswith('workspace-'):
            raise ValueError('Choose an output below a version workspace in build/')
        output.mkdir(mode=0o700)
        (output / 'normal.cmdline').write_text(parameters + '\n', encoding='ascii')
        print(output / 'normal.cmdline')
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f'UKI input preparation stopped: {error}\n')


if __name__ == '__main__':
    main()
