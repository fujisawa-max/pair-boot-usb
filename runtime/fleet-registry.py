#!/usr/bin/env python3
"""Portable fleet registry format, validation, conflict detection and file deployment."""
import base64
import hashlib
import json
import math
import os
from pathlib import Path
import re
import time
import uuid
import unicodedata

MAX_BYTES = 1024 * 1024
REGISTRY_SCHEMA = 2
SUPPORTED_REGISTRY_SCHEMAS = (1, 2)
# Generated from config/gpu-policy.json; fixture checks prevent drift.
GPU_NORMAL_IDS = frozenset('10de:1e04 10de:1e07 10de:1e81 10de:1e82 10de:1e84 10de:1e87 10de:1e89 10de:1e90 10de:1e91 10de:1e93 10de:1ec2 10de:1ec7 10de:1ed0 10de:1ed1 10de:1ed3 10de:1f02 10de:1f03 10de:1f06 10de:1f07 10de:1f08 10de:1f10 10de:1f11 10de:1f12 10de:1f14 10de:1f15 10de:1f42 10de:1f47 10de:1f50 10de:1f51 10de:1f54 10de:1f55 10de:2203 10de:2204 10de:2206 10de:2207 10de:2208 10de:220a 10de:2216 10de:2414 10de:2420 10de:2460 10de:2482 10de:2484 10de:2486 10de:2487 10de:2488 10de:2489 10de:249c 10de:249d 10de:24a0 10de:24c7 10de:24c9 10de:24dc 10de:24dd 10de:24e0 10de:2503 10de:2504 10de:2507 10de:2508 10de:2520 10de:2521 10de:2523 10de:2544 10de:2560 10de:2563 10de:2582 10de:2584 10de:25a0 10de:25a2 10de:25a5 10de:25a7 10de:25a9 10de:25ab 10de:25ac 10de:25ad 10de:25e0 10de:25e2 10de:25e5 10de:25ec 10de:25ed 10de:2684 10de:2685 10de:2689 10de:2702 10de:2704 10de:2705 10de:2709 10de:2717 10de:2757 10de:2782 10de:2783 10de:2786 10de:2788 10de:27a0 10de:27e0 10de:2803 10de:2805 10de:2808 10de:2820 10de:2822 10de:2860 10de:2882 10de:28a0 10de:28a1 10de:28a3 10de:28e0 10de:28e1 10de:28e3'.split())
GPU_UNLOCK_IDS = frozenset('10de:1e04 10de:1e07 10de:1e81 10de:1e82 10de:1e84 10de:1e87 10de:1e89 10de:1ec2 10de:1ec7 10de:1f02 10de:1f03 10de:1f06 10de:1f07 10de:1f08 10de:1f42 10de:1f47 10de:2203 10de:2204 10de:2206 10de:2207 10de:2208 10de:220a 10de:2216 10de:2414 10de:2482 10de:2484 10de:2486 10de:2487 10de:2488 10de:2489 10de:249c 10de:249d 10de:24a0 10de:24c7 10de:24c9 10de:24dc 10de:24dd 10de:24e0 10de:2503 10de:2504 10de:2507 10de:2508 10de:2544 10de:2684 10de:2685 10de:2689 10de:2702 10de:2704 10de:2705 10de:2709 10de:2757 10de:2782 10de:2783 10de:2786 10de:2803 10de:2805 10de:2882 10de:28a0 10de:28e0 10de:28e1'.split())


def validate_storage_directory(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9._-]{0,63}', value) or value.endswith('.'):
        raise ValueError('Storage directory must be one safe ASCII folder name (1-64 characters)')
    stem = value.split('.', 1)[0].lower()
    if stem in {'con', 'prn', 'aux', 'nul', 'windows', 'users', 'programdata', 'boot', 'recovery', 'efi', 'perflogs', 'msocache'} or re.fullmatch(r'(com|lpt)[1-9]', stem):
        raise ValueError('Reserved Windows/device directory name')
    return value


def hardware_uuid(value):
    if not isinstance(value, str):
        raise ValueError('Invalid hardware UUID')
    parsed = str(uuid.UUID(value))
    if parsed != value.lower() or parsed in ('00000000-0000-0000-0000-000000000000', 'ffffffff-ffff-ffff-ffff-ffffffffffff'):
        raise ValueError('Invalid hardware UUID')
    return parsed


def validate_partition_policy(value, target_key='ntfs_uuid'):
    if value.get('partition_is_system') is not False or value.get('partition_is_hidden') is not False:
        raise ValueError('System/hidden/unknown partition is forbidden')
    boot = value.get('partition_is_boot')
    if type(boot) is not bool:
        raise ValueError('Unknown boot partition flag')
    consent = value.get('personal_os_volume_consent')
    if boot or consent is not None:
        expected = {'policy': 'personal-os-v1',
                    'hardware_uuid': value.get('hardware_uuid'),
                    'target': value.get(target_key),
                    'storage_directory': value.get('storage_directory')}
        if consent != expected:
            raise ValueError('Personal OS volume requires explicit target-bound consent')
    return consent


def validate_usb_storage_target(value):
    if not isinstance(value, dict):
        raise ValueError('Invalid USB storage target metadata')
    if value.get('kind') == 'usb-ntfs-v1':
        fields = {'kind', 'partition_guid', 'disk_guid', 'offset_bytes', 'size_bytes'}
        if set(value) != fields:
            raise ValueError('Invalid GPT USB target metadata')
        for key in ('partition_guid', 'disk_guid'):
            if hardware_uuid(value.get(key)) != value[key]:
                raise ValueError('USB target GUID must be canonical')
    elif value.get('kind') == 'usb-ntfs-mbr-v1':
        fields = {'kind', 'disk_signature', 'partition_number', 'offset_bytes', 'size_bytes'}
        if set(value) != fields or not re.fullmatch(r'[0-9a-f]{8}', str(value.get('disk_signature', ''))) or value['disk_signature'] in ('00000000', 'ffffffff'):
            raise ValueError('Invalid MBR disk signature/metadata')
        if type(value.get('partition_number')) is not int or not 1 <= value['partition_number'] <= 4:
            raise ValueError('MBR requires a primary partition number 1-4')
    else:
        raise ValueError('Unknown USB storage target kind')
    for key in ('offset_bytes', 'size_bytes'):
        if type(value.get(key)) is not int or value[key] <= 0 or value[key] % 512:
            raise ValueError('Invalid USB partition geometry')
    return dict(value)


def computer_name(value):
    """A display label, never an authorization or filesystem identifier."""
    if value is None:
        return None
    if (not isinstance(value, str) or not 1 <= len(value) <= 255 or value != value.strip()
            or any(ord(c) > 0xffff or unicodedata.category(c).startswith('C') or c in '\u2028\u2029' for c in value)):
        raise ValueError('Invalid Windows PC name')
    return value


def mapping(value):
    return {k: v for k, v in value.items() if k not in ('checked_at_unix', 'windows_computer_name')}


def record(value, now=None):
    if not isinstance(value, dict) or type(value.get('schema')) is not int or value['schema'] != 1:
        raise ValueError('Invalid host schema')
    host = hardware_uuid(value.get('hardware_uuid'))
    if not re.fullmatch(r'[A-Fa-f0-9]{16}', str(value.get('ntfs_uuid', ''))):
        raise ValueError('Invalid NTFS UUID')
    test = value.get('boot_mode') == 'no-gpu-test'
    if 'boot_mode' in value and not test:
        raise ValueError('Unknown boot mode')
    if test and (value.get('gpu_bdf') is not None or value.get('gpu_pci_id') is not None or 'storage_target' not in value):
        raise ValueError('No-GPU test requires explicit USB storage and null GPU identity')
    if not test and not re.fullmatch(r'[a-f0-9]{4}:[a-f0-9]{2}:[a-f0-9]{2}\.[0-7]', str(value.get('gpu_bdf', ''))):
        raise ValueError('Explicit GPU PCI BDF required; register from Fedora')
    if not test and value.get('gpu_pci_id') not in GPU_NORMAL_IDS:
        raise ValueError('GPU is not in this release normal-mode PCI policy')
    checked = value.get('checked_at_unix')
    if type(checked) not in (int, float) or not math.isfinite(checked) or checked < 0:
        raise ValueError('Invalid Windows inventory timestamp')
    age = (time.time() if now is None else now) - checked
    if age < 0:
        raise ValueError('Windows inventory is future dated')
    if value.get('bitlocker_volume_status') != 'FullyDecrypted' or value.get('bitlocker_protection') != 'Off':
        raise ValueError('BitLocker encrypted/protected/unknown')
    if type(value.get('fast_startup_enabled')) is not bool or value.get('secure_boot_enabled') is not True:
        raise ValueError('Fast Startup observation must be boolean and Secure Boot explicitly checked')
    consent = validate_partition_policy(value)
    usb_target = None
    if 'storage_target' in value:
        usb_target = validate_usb_storage_target(value['storage_target'])
        if value.get('partition_is_boot') is not False or consent is not None:
            raise ValueError('USB root target must be a data partition without OS exception')
    validate_storage_directory(value.get('storage_directory'))
    allowed = ('schema', 'hardware_uuid', 'ntfs_uuid', 'gpu_bdf', 'gpu_pci_id', 'checked_at_unix',
               'bitlocker_volume_status', 'bitlocker_protection', 'fast_startup_enabled',
               'secure_boot_enabled', 'partition_is_boot', 'partition_is_system',
               'partition_is_hidden', 'storage_directory')
    result = {key: value[key] for key in allowed}
    if consent is not None:
        result['personal_os_volume_consent'] = dict(consent)
    if usb_target is not None:
        result['storage_target'] = usb_target
    if test:
        result['boot_mode'] = 'no-gpu-test'
    if 'windows_computer_name' in value:
        result['windows_computer_name'] = computer_name(value['windows_computer_name'])
    result['hardware_uuid'] = host
    result['ntfs_uuid'] = result['ntfs_uuid'].upper()
    return result


def encode(payload):
    raw = json.dumps(payload, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    return (json.dumps({'schema': payload['schema'], 'payload_base64': base64.b64encode(raw).decode(),
                        'sha256': hashlib.sha256(raw).hexdigest()}, indent=2) + '\n').encode()


def decode(data, now=None):
    if len(data) > MAX_BYTES:
        raise ValueError('Registry too large')
    envelope = json.loads(data)
    if type(envelope.get('schema')) is not int or envelope['schema'] not in SUPPORTED_REGISTRY_SCHEMAS:
        raise ValueError('Unknown registry envelope schema')
    raw = base64.b64decode(envelope['payload_base64'], validate=True)
    if hashlib.sha256(raw).hexdigest() != envelope.get('sha256'):
        raise ValueError('Registry checksum mismatch')
    value = json.loads(raw)
    if type(value.get('schema')) is not int or value['schema'] != envelope['schema']:
        raise ValueError('Unsupported registry schema')
    if type(value.get('generation')) is not int or value['generation'] < 1:
        raise ValueError('Invalid registry generation')
    if not isinstance(value.get('root_version'), str) or not re.fullmatch(r'[a-zA-Z0-9._-]{1,80}', value['root_version']):
        raise ValueError('Invalid root version')
    hosts = value.get('records')
    if not isinstance(hosts, list) or len(hosts) > 1000:
        raise ValueError('Invalid records list')
    if value['schema'] == 2 and any(not isinstance(item, dict) or 'windows_computer_name' not in item for item in hosts):
        raise ValueError('Schema 2 requires a Windows PC name field (null if unknown)')
    cleaned = [record(item, now) for item in hosts]
    if len({item['hardware_uuid'] for item in cleaned}) != len(cleaned):
        raise ValueError('Duplicate host records')
    return {**value, 'records': cleaned}


def load(path, now=None):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES:
        raise ValueError('Expected bounded regular registry file')
    return decode(path.read_bytes(), now)


def for_version(registry, version, now=None):
    """Legacy caller adapter. The root release does not change registry data."""
    return decode(encode(registry), now)


def merge(inputs, generation, root_version=None, now=None):
    hosts = {}
    prior = 0
    for value in inputs:
        if 'records' in value:
            value = decode(encode(value), now)
            if root_version is None:
                root_version = value['root_version']
            prior = max(prior, value['generation'])
            values = value['records']
        else:
            values = [value]
        for raw in values:
            item = record(raw, now)
            host = item['hardware_uuid']
            if host in hosts:
                # Only refresh time may differ. Mapping/safety conflicts need owner resolution.
                left = mapping(hosts[host])
                right = mapping(item)
                if left != right:
                    raise ValueError('Conflicting configuration for host ' + host)
                old_name = hosts[host].get('windows_computer_name')
                new_name = item.get('windows_computer_name')
                if old_name and new_name and old_name != new_name:
                    raise ValueError('Conflicting PC names; update the display name explicitly for host ' + host)
                item['windows_computer_name'] = new_name or old_name
                item['checked_at_unix'] = max(item['checked_at_unix'], hosts[host]['checked_at_unix'])
            item.setdefault('windows_computer_name', None)
            hosts[host] = item
    if type(generation) is not int or generation <= prior:
        raise ValueError('New generation must exceed all input generations')
    # Keep the schema-1 field for existing readers as origin information.
    value = {'schema': REGISTRY_SCHEMA, 'generation': generation, 'root_version': root_version or 'registry-v1',
             'records': [hosts[key] for key in sorted(hosts)]}
    return decode(encode(value), now)


def convert(registry, generation, now=None):
    """Preserve all mappings; create a new schema-2 generation, never overwrite input."""
    return merge([registry], generation, now=now)


def set_computer_name(registry, host, name, generation, now=None):
    host = hardware_uuid(host)
    name = computer_name(name)
    if name is None:
        raise ValueError('A PC name is required')
    value = convert(registry, generation, now)
    selected = [item for item in value['records'] if item['hardware_uuid'] == host]
    if len(selected) != 1:
        raise ValueError('Selected PC is not registered')
    selected[0]['windows_computer_name'] = name
    return decode(encode(value), now)


def atomic_write(path, data):
    path = Path(path)
    if path.is_symlink():
        raise ValueError('Refusing symlink target')
    temporary = path.with_name('.' + path.name + '.tmp-' + uuid.uuid4().hex)
    try:
        with temporary.open('xb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if temporary.read_bytes() != data:
            raise ValueError('Write readback mismatch')
        os.replace(temporary, path)
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        if temporary.exists():
            temporary.unlink()


def environment(bdf, unlock=True, default_normal=False):
    if not re.fullmatch(r'[a-f0-9]{4}:[a-f0-9]{2}:[a-f0-9]{2}\.[0-7]', bdf):
        raise ValueError('Invalid BDF')
    raw = ('# GRUB Environment Block\ngpu_targets=' + (bdf if unlock else 'unsupported') +
           '\ngpu_default=' + ('0' if default_normal else '1') + '\n').encode('ascii')
    return raw + b'#' * (1024 - len(raw))


def configuration_marker(value):
    if (not isinstance(value, dict) or type(value.get('schema')) is not int
            or value['schema'] != 1 or value.get('kind') != 'gpu-linux-config'
            or not isinstance(value.get('root_version'), str)
            or not re.fullmatch(r'[a-zA-Z0-9._-]{1,80}', value['root_version'])):
        raise ValueError('Invalid USB configuration marker')
    schema = value.get('registry_schema', 1)
    if type(schema) is not int or schema not in SUPPORTED_REGISTRY_SCHEMAS:
        raise ValueError('Unknown USB registry schema capability')
    return value


def deploy(registry, mount, now=None):
    mount = Path(mount)
    if mount.is_symlink() or not mount.is_dir():
        raise ValueError('Explicit configuration directory required')
    marker_path = mount / 'usb-config.json'
    if marker_path.is_symlink():
        raise ValueError('Unsafe USB marker')
    marker = configuration_marker(json.loads(marker_path.read_text()))
    value = decode(encode(registry), now)
    if value['schema'] > marker.get('registry_schema', 1):
        raise ValueError('USB boot files do not support registry schema 2; update the USB first')
    config = mount / 'gpu-config'
    config.mkdir(exist_ok=True)
    if config.is_symlink():
        raise ValueError('Unsafe config directory')
    current = config / 'registry.json'
    if current.exists():
        old = load(current, now)
        if old['generation'] > value['generation']:
            raise ValueError('Refusing registry rollback')
        prior_content = {key: item for key, item in old.items() if key != 'root_version'}
        new_content = {key: item for key, item in value.items() if key != 'root_version'}
        if old['generation'] == value['generation'] and prior_content != new_content:
            raise ValueError('Same generation has different contents')
        # Deployment must never silently remove a host or change its destination.
        prior = {v['hardware_uuid']: v for v in old['records']}
        new = {v['hardware_uuid']: v for v in value['records']}
        for key, item in prior.items():
            if key not in new or mapping(item) != mapping(new[key]):
                raise ValueError('Deployment would remove/change a registered host')
    hosts = config / 'hosts'
    hosts.mkdir(exist_ok=True)
    if hosts.is_symlink():
        raise ValueError('Unsafe host environment directory')
    for item in value['records']:
        if item.get('boot_mode') == 'no-gpu-test':
            # Never select the test entry automatically, including on a test PC.
            data = b'# GRUB Environment Block\ngpu_targets=unconfigured\ngpu_default=0\n'
            data += b'#' * (1024 - len(data))
        else:
            unlock = item['gpu_pci_id'] in GPU_UNLOCK_IDS
            data = environment(item['gpu_bdf'], unlock=unlock, default_normal=not unlock)
        atomic_write(hosts / (item['hardware_uuid'] + '.env'), data)
    # Commit registry last. Partial environment updates cannot bypass runtime matching.
    atomic_write(current, encode(value))


def removal_preview(mount):
    config = Path(mount) / 'gpu-config'
    if config.is_symlink() or not config.is_dir():
        raise ValueError('Unsafe config directory')
    value = load(config / 'registry.json')
    return value, hashlib.sha256(encode(value)).hexdigest()


def remove_pcs(mount, selected, review_digest):
    value, digest = removal_preview(mount)
    if review_digest != digest:
        raise ValueError('USB registry changed. Reopen the PC list to review it again.')
    if not isinstance(selected, list) or not 1 <= len(selected) <= len(value['records']):
        raise ValueError('Select one or more registered PCs.')
    ids = {hardware_uuid(item) for item in selected}
    registered = {item['hardware_uuid'] for item in value['records']}
    if len(ids) != len(selected) or not ids <= registered:
        raise ValueError('Expected distinct registered PC UUIDs.')

    config = Path(mount) / 'gpu-config'
    hosts = config / 'hosts'
    if hosts.is_symlink() or (hosts.exists() and not hosts.is_dir()):
        raise ValueError('Unsafe host environment directory')
    obsolete = [hosts / (host + '.env') for host in sorted(ids)]
    if any(path.is_symlink() or (path.exists() and not path.is_file()) for path in obsolete):
        raise ValueError('Unsafe host environment file')

    value['generation'] += 1
    value['records'] = [item for item in value['records'] if item['hardware_uuid'] not in ids]
    # Remove boot hints before committing the registry. Missing hints can be retried.
    for path in obsolete:
        path.unlink(missing_ok=True)
    atomic_write(config / 'registry.json', encode(value))
    return value['generation']
