"""Resolve administrator-selected PAIR key directories without searching for keys."""
import os
import re
from pathlib import Path


def component(value):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,252}', value or '') or value.endswith('.'):
        raise ValueError('Invalid PAIR key directory identifier')
    return value


def key_root(value=None):
    root = Path(value or os.environ.get('PAIR_KEYS_ROOT', ''))
    if not root.is_absolute() or not root.is_dir():
        raise ValueError('Select an existing absolute PAIR_KEYS_ROOT directory')
    return root


def key_directory(root, *parts):
    directory = key_root(root)
    if directory.resolve() != directory:
        raise ValueError('PAIR-keys path contains a symbolic link or parent reference')
    for part in parts:
        directory /= part
        if directory.is_symlink():
            raise ValueError('PAIR-keys path contains a symbolic link')
    return directory


def gateway_dir(root, cluster, dns):
    return key_directory(root, 'clusters', component(cluster), 'gateways', component(dns))


def policy_public(root, policy='pair-boot'):
    return key_directory(root, 'tpm-policy', component(policy)) / 'pcr-policy-public.pem'
