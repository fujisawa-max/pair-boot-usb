#!/usr/bin/env python3
"""Optional, single-VIP HTTPS gateway for the managed PAIR session."""
from contextlib import ExitStack
import base64
import hashlib
import hmac
from http import HTTPStatus
from http.client import HTTPConnection, HTTPSConnection, HTTPException
from http.server import BaseHTTPRequestHandler
import ipaddress
import json
import os
from pathlib import Path
import random
import re
import signal
import socket
from socketserver import UnixStreamServer
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit

RUN = Path('/run/pair-gateway')
CREDENTIALS = Path('/run/pair-gateway-credentials')
BOOT = Path('/run/gpu-root')
MODELS = Path('/models')
DISTRIBUTION_CACHE = BOOT / 'gateway-distribution-cache'
TLS_FILES = ('fullchain.pem', 'key.pem', 'ca.pem')
DISTRIBUTION_FILES = ('gateway-distribution.json', 'distribution-signing-public.pem', 'distribution-ca.pem')
HELPER = '/usr/lib/gpu-root/pair-gateway.py'
GATEWAY_USER = 'pair-gateway'
GATEWAY_GID = 997
NFT = '/usr/sbin/nft'
PAIR_PORT = 8080
LIMIT = 1048576
NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,14}', re.ASCII)
DNS = re.compile(r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+'
                 r'[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?', re.ASCII)
TOKEN = re.compile(r'Bearer ([A-Za-z0-9_-]{43})', re.ASCII)
READINESS_GRACE = 90


def unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError('Duplicate JSON field')
        value[key] = item
    return value


def read_file(directory, name, *, private=False, optional=False):
    # Directory-relative opens prevent a path replacement from redirecting a read.
    directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(directory_fd)
        if private and (info.st_uid != 0 or info.st_mode & 0o077):
            raise ValueError('Credential directory permissions')
        if any(item.casefold() == name.casefold() and item != name for item in os.listdir(directory_fd)):
            raise ValueError('Case collision')
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
        except FileNotFoundError:
            if optional:
                return None
            raise
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or (private and (info.st_uid != 0 or info.st_mode & 0o077)):
                raise ValueError('Unsafe file')
            data = stream.read(LIMIT + 1)
            if len(data) > LIMIT:
                raise ValueError('Oversized file')
            return data
    finally:
        os.close(directory_fd)


def parse(data):
    return json.loads(data, object_pairs_hook=unique_object)


def integer(value, minimum, maximum):
    return type(value) is int and minimum <= value <= maximum


def settings(data):
    cfg = parse(data)
    if not isinstance(cfg, dict) or set(cfg) != {
        'schema', 'generation', 'enabled', 'virtual_ipv4', 'dns_name',
        'virtual_router_id', 'client_ipv4_networks', 'readiness_model_ids',
    }:
        raise ValueError('Gateway configuration fields')
    if not integer(cfg['schema'], 1, 1) or not integer(cfg['generation'], 1, 2**31 - 1):
        raise ValueError('Invalid gateway configuration version')
    if type(cfg['enabled']) is not bool:
        raise ValueError('Invalid enabled flag')
    if not isinstance(cfg['virtual_ipv4'], str):
        raise ValueError('Invalid VIP')
    vip = ipaddress.IPv4Interface(cfg['virtual_ipv4'])
    if (str(vip) != cfg['virtual_ipv4']
            or vip.network.prefixlen not in range(1, 31)
            or vip.ip in (vip.network.network_address, vip.network.broadcast_address)
            or vip.ip.is_multicast or vip.ip.is_loopback or vip.ip.is_unspecified or vip.ip.is_link_local
            or vip.ip.is_reserved):
        raise ValueError('Invalid VIP')
    hostname = cfg['dns_name']
    if not isinstance(hostname, str) or len(hostname) > 253 or not DNS.fullmatch(hostname):
        raise ValueError('Invalid DNS name')
    if not integer(cfg['virtual_router_id'], 1, 255):
        raise ValueError('Invalid VRID')
    networks = cfg['client_ipv4_networks']
    if (not isinstance(networks, list) or not 1 <= len(networks) <= 64
            or any(not isinstance(net, str) or str(ipaddress.IPv4Network(net)) != net
                   or ipaddress.IPv4Network(net).prefixlen == 0 for net in networks)):
        raise ValueError('Invalid client networks')
    cfg['client_ipv4_networks'] = [str(network) for network in
                                   ipaddress.collapse_addresses(map(ipaddress.IPv4Network, networks))]
    if cfg['client_ipv4_networks'] == ['0.0.0.0/0']:
        raise ValueError('Client networks cover all IPv4 addresses')
    models = cfg['readiness_model_ids']
    if (not isinstance(models, list) or not 1 <= len(models) <= 64
            or any(not isinstance(model, str) or not model.strip() or len(model) > 256 for model in models)):
        raise ValueError('Invalid readiness models')
    return cfg


def command(*args, env=None):
    return subprocess.run(args, check=True, capture_output=True, timeout=8, env=env).stdout


def node_interface(data):
    if data is None:
        return None
    value = parse(data)
    if (not isinstance(value, dict) or set(value) != {'interface'}
            or not isinstance(value['interface'], str) or not NAME.fullmatch(value['interface'])):
        raise ValueError('Invalid node interface')
    return value['interface']


class GatewayFailure(RuntimeError):
    """A fixed, operator-facing message with no server data."""


class InterfaceNotReady(ValueError):
    pass


def select_interface(vip, links, wired, requested):
    eligible = []
    for link in links:
        name = link['ifname']
        addresses = link.get('addr_info', [])
        if any(row['local'] == str(vip.ip) for row in addresses):
            raise ValueError('VIP already configured on this node')
        if (not NAME.fullmatch(name) or link.get('link_type') != 'ether'
                or not {'UP', 'LOWER_UP', 'MULTICAST'} <= set(link['flags'])
                or not wired(name)):
            continue
        if any(row.get('scope') == 'global' and row['prefixlen'] == vip.network.prefixlen
               and ipaddress.IPv4Address(row['local']) in vip.network for row in addresses):
            eligible.append(name)
    candidates = [name for name in eligible if requested is None or name == requested]
    if not candidates:
        raise InterfaceNotReady('Cannot select one eligible wired interface')
    if len(candidates) != 1:
        raise ValueError('Cannot select one eligible wired interface')
    return candidates[0]


def is_wired(name):
    device = Path('/sys/class/net') / name
    return (device / 'device').exists() and not any(
        (device / entry).exists() for entry in ('wireless', 'phy80211'))


def wait_for_interface(vip, requested, stopped, timeout=30):
    deadline = time.monotonic() + timeout
    while not stopped.is_set():
        # IPv4-only iproute2 output omits link_type unless details are requested.
        links = parse(command('/usr/sbin/ip', '-j', '-4', '-details', 'address', 'show'))
        try:
            return select_interface(vip, links, is_wired, requested)
        except InterfaceNotReady:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise GatewayFailure('No eligible wired IPv4 interface')
            stopped.wait(min(1, remaining))
    return None


def credential_metadata(data, *, allow_inactive=False):
    value = parse(data)
    entries = value['tokens'] if isinstance(value, dict) and set(value) == {'tokens'} else [value]
    if not isinstance(entries, list) or (not entries and not allow_inactive):
        raise ValueError('Token metadata requires a nonempty list')
    hashes = set()
    for entry in entries:
        if (not isinstance(entry, dict) or set(entry) != {'sha256', 'expires_at'}
                or not isinstance(entry['sha256'], str)
                or not re.fullmatch('[0-9a-f]{64}', entry['sha256'])
                or not integer(entry['expires_at'], 1, 2**63 - 1)
                or entry['sha256'] in hashes):
            raise ValueError('Invalid or duplicate token metadata')
        hashes.add(entry['sha256'])
    if not allow_inactive and max(entry['expires_at'] for entry in entries) <= time.time():
        raise ValueError('All student tokens have expired')
    return entries


def authorized(headers, metadata, now):
    match = TOKEN.fullmatch(headers[0]) if len(headers) == 1 else None
    if match is None:
        return False
    digest = hashlib.sha256(match[1].encode('ascii')).hexdigest()
    return any(hmac.compare_digest(digest, entry['sha256']) and now < entry['expires_at']
               for entry in metadata)


def write_file(name, data, group=False):
    path = RUN / name
    with path.open('xb') as stream:
        if group:
            os.fchown(stream.fileno(), 0, GATEWAY_GID)
            os.fchmod(stream.fileno(), 0o640)
        stream.write(data if isinstance(data, bytes) else data.encode())


def read_credential(name, source=CREDENTIALS):
    try:
        return read_file(source, name, private=True)
    except FileNotFoundError:
        raise RuntimeError(f'Missing gateway credential: {name}') from None


def enrolled_distribution():
    if CREDENTIALS.exists():
        return read_file(CREDENTIALS, DISTRIBUTION_FILES[0], private=True, optional=True)
    return None


def setup_credentials(hostname, directory=None, *, source=CREDENTIALS, token_data=None, tls_only=False):
    metadata = None if tls_only else credential_metadata(
        read_credential('token.json', source) if token_data is None else token_data)
    for name in TLS_FILES:
        content = read_credential(name, source)
        if directory is None:
            write_file(name, content, group=name != 'ca.pem')
        else:
            fd = os.open(directory / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'wb') as stream:
                stream.write(content)
    directory = RUN if directory is None else directory
    verify_tls_files(hostname, directory)
    return metadata


def verify_tls_files(hostname, directory):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(directory / 'fullchain.pem', directory / 'key.pem', password=lambda: '')
    san = command('/usr/bin/openssl', 'x509', '-in', str(directory / 'fullchain.pem'), '-noout',
                  '-ext', 'subjectAltName')
    names = san.partition(b'\n')[2].split(b',')
    if b'DNS:' + hostname.encode('ascii') not in [name.strip() for name in names]:
        raise ValueError('TLS certificate requires the configured DNS SAN')
    # Match the strict chain checks in the Python 3.13 readiness probe.
    command('/usr/bin/openssl', 'verify', '-x509_strict', '-purpose', 'sslserver', '-verify_hostname', hostname,
            '-CAfile', str(directory / 'ca.pem'), '-no-CApath', '-no-CAstore', '-untrusted',
            str(directory / 'fullchain.pem'), str(directory / 'fullchain.pem'))


def caddy_config(hostname):
    return f'''{{
    admin off
    auto_https disable_redirects
    servers {{
        protocols h1 h2
        strict_sni_host
    }}
}}
(authenticated_pair) {{
    route {{
        forward_auth unix/{RUN}/auth.sock {{
            uri /verify
        }}
        rewrite * {{args.0}}
        reverse_proxy 127.0.0.1:{PAIR_PORT} {{
            header_up -Authorization
            header_up -Proxy-Authorization
            header_up -Upgrade
            header_up -Connection
            header_up Host 127.0.0.1:{PAIR_PORT}
            flush_interval -1
        }}
    }}
}}
https://{hostname} {{
    bind 0.0.0.0
    tls {RUN}/fullchain.pem {RUN}/key.pem
    @models {{
        method GET
        expression {{http.request.uri.path}} == "/v1/models"
    }}
    @chat {{
        method POST
        expression {{http.request.uri.path}} == "/v1/chat/completions"
    }}
    handle @models {{
        import authenticated_pair /v1/models
    }}
    handle @chat {{
        import authenticated_pair /v1/chat/completions
    }}
    handle {{
        respond 404
    }}
}}
https:// {{
    bind 0.0.0.0
    respond 404
}}
'''


def firewall_config(cfg, interface):
    vip = ipaddress.IPv4Interface(cfg['virtual_ipv4'])
    networks = ', '.join(cfg['client_ipv4_networks'])
    return f'''create table inet pair_student_gateway
add chain inet pair_student_gateway input {{ type filter hook input priority -10; policy accept; }}
add rule inet pair_student_gateway input iifname "lo" ip daddr 127.0.0.1 tcp dport 443 accept
add rule inet pair_student_gateway input iifname "{interface}" ip daddr {vip.ip} ip saddr {{ {networks} }} tcp dport 443 accept
add rule inet pair_student_gateway input tcp dport 443 drop
'''


def keepalived_config(cfg, interface):
    return f'''global_defs {{
    enable_script_security
    script_user root
}}
vrrp_script pair_availability {{
    script "/usr/bin/python3 {HELPER} check"
    interval 5
    timeout 4
    fall 2
    rise 2
    init_fail
    weight 0
}}
vrrp_instance PAIR_STUDENT {{
    state BACKUP
    interface {interface}
    version 3
    virtual_router_id {cfg['virtual_router_id']}
    priority 100
    advert_int 1
    nopreempt
    notify_master "/usr/bin/python3 {HELPER} vrrp-status master"
    notify_backup "/usr/bin/python3 {HELPER} vrrp-status backup"
    notify_fault "/usr/bin/python3 {HELPER} vrrp-status fault"
    virtual_ipaddress {{
        {cfg['virtual_ipv4']} dev {interface}
    }}
    track_script {{
        pair_availability
    }}
}}
'''


class AuthHandler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(2)
        super().setup()

    def do_GET(self):
        metadata, expires = self.server.token_state
        if self.path.partition('?')[0] != '/verify':
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        now = time.time()
        valid = (expires is None or now < expires) and authorized(
            self.headers.get_all('Authorization', []), metadata, now)
        self.send_response(HTTPStatus.NO_CONTENT if valid else HTTPStatus.UNAUTHORIZED)
        if not valid:
            self.send_header('WWW-Authenticate', 'Bearer')
        self.send_header('Content-Length', '0')
        self.end_headers()

    def log_message(self, *_args):
        pass


class AuthServer(UnixStreamServer):
    request_queue_size = 64

    def server_bind(self):
        super().server_bind()
        os.chown(self.server_address, 0, GATEWAY_GID)
        os.chmod(self.server_address, 0o660)

    def handle_error(self, *_args):
        pass


class LocalHTTPS(HTTPSConnection):
    def connect(self):
        self.sock = self._context.wrap_socket(
            socket.create_connection(('127.0.0.1', self.port), timeout=self.timeout),
            server_hostname=self.host)


def healthy():
    cfg = parse((RUN / 'health.json').read_bytes())
    if time.time() >= cfg['expires_at']:
        return False
    context = ssl.create_default_context(cafile=str(RUN / 'ca.pem'))
    context.hostname_checks_common_name = False
    https = LocalHTTPS(cfg['dns_name'], 443, context=context, timeout=1)
    pair = HTTPConnection('127.0.0.1', PAIR_PORT, timeout=1)
    with ExitStack() as stack:
        stack.callback(https.close)
        stack.callback(pair.close)
        https.request('GET', '/v1/models')
        response = https.getresponse()
        if response.status != 401 or response.getheader('WWW-Authenticate') != 'Bearer':
            return False
        pair.request('GET', '/v1/models')
        response = pair.getresponse()
        if response.status != 200:
            return False
        payload = response.read(LIMIT + 1)
        if len(payload) > LIMIT:
            return False
        items = parse(payload)['data']
        return isinstance(items, list) and any(isinstance(item, dict) and item.get('id') in cfg['readiness_model_ids'] for item in items)


def terminate(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=4)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=2)


def write_vrrp_status(state):
    if state not in ('master', 'backup', 'fault'):
        raise ValueError('Invalid VRRP state')
    with tempfile.NamedTemporaryFile(mode='w', dir=RUN, prefix='.vrrp-', delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(state)
            stream.close()
            os.replace(temporary, RUN / 'vrrp-state')
        finally:
            temporary.unlink(missing_ok=True)


def distribution_failure(error, phase):
    if isinstance(error, GatewayFailure):
        return error
    if isinstance(error, ssl.SSLCertVerificationError):
        return GatewayFailure('Server TLS certificate rejected')
    if isinstance(error, ssl.SSLError):
        return GatewayFailure('Distribution TLS failed')
    if phase == 'route':
        return GatewayFailure('Distribution DNS or route failed')
    if phase == 'download':
        if isinstance(error, (OSError, HTTPException)):
            return GatewayFailure('Distribution server unreachable')
        return GatewayFailure('Distribution download rejected')
    return GatewayFailure('Signed distribution data rejected')


def retry_failures():
    try:
        return min(5, max(0, int((BOOT / 'gateway-retry-count').read_text())))
    except (FileNotFoundError, ValueError):
        return 0


def retry_delay(failures):
    if failures == 0:
        return 0
    limit = min(120, 10 * 2 ** (failures - 1))
    # systemd already waits one second before running ExecStartPre.
    return random.randint(limit // 2, limit) - 1


def owns_vip(interface, vip):
    addresses = json.loads(command('/usr/sbin/ip', '-j', '-4', 'address', 'show', 'dev', interface))
    address = str(ipaddress.IPv4Interface(vip).ip)
    return any(addr.get('local') == address for link in addresses for addr in link.get('addr_info', []))


def check_vrrp_readiness(interface, vip, last_ready, now):
    try:
        state = (RUN / 'vrrp-state').read_text()
    except FileNotFoundError:
        state = ''
    if state == 'backup' or (state == 'master' and owns_vip(interface, vip)):
        (BOOT / 'gateway-retry-count').unlink(missing_ok=True)
        return now
    if now - last_ready >= READINESS_GRACE:
        if state == 'master':
            raise GatewayFailure('Could not acquire VIP')
        raise GatewayFailure('Gateway health checks failed')
    return last_ready


def console_status():
    unit = command('/usr/bin/systemctl', 'show', '-p', 'ActiveState', '--value',
                   'gpu-pair-gateway.service').decode('ascii').strip()
    if unit == 'activating' and retry_failures():
        try:
            reason = (BOOT / 'gateway-failure').read_text()
        except FileNotFoundError:
            reason = 'check gateway log'
        try:
            deadline = int((RUN / 'retry-deadline').read_text())
        except FileNotFoundError:
            return 'RETRYING - ' + reason
        remaining = max(0, deadline - int(time.monotonic()))
        return f'RETRY in {remaining}s - {reason}'
    if unit in ('failed', 'inactive'):
        try:
            reason = (BOOT / 'gateway-failure').read_text()
        except FileNotFoundError:
            if unit == 'failed':
                return 'FAILED - check gateway log'
        else:
            return 'FAILED - ' + reason
    if unit not in ('active', 'activating'):
        return 'STOPPED / NOT CONFIGURED'
    try:
        state = (RUN / 'vrrp-state').read_text()
        endpoint = parse((RUN / 'console-endpoint.json').read_bytes())
    except FileNotFoundError:
        if retry_failures():
            return 'RETRYING - starting gateway'
        return 'STARTING - waiting for prerequisites'
    distribution_error = ((RUN / 'distribution-cache-in-use').exists()
                          or (RUN / 'distribution-refresh-failed').exists())
    if state == 'backup':
        if distribution_error:
            return 'DEGRADED - waiting for VIP / distribution error'
        return 'READY - waiting for VIP'
    if state == 'master':
        if owns_vip(endpoint['interface'], endpoint['vip']):
            if distribution_error:
                return 'DEGRADED - VIP active / distribution error'
            return f"ACTIVE - VIP {ipaddress.IPv4Interface(endpoint['vip']).ip}"
        return 'STARTING - assigning VIP'
    if state == 'fault':
        return 'NOT READY - check network / HTTPS / models'
    return 'STATUS UNAVAILABLE'


def console_status_line(status, *, tmux=False):
    prefix = ''
    if tmux:
        color = 'brightwhite'
        if status.startswith('ACTIVE - '):
            color = 'brightgreen'
        elif status.startswith(('FAILED - ', 'RETRY', 'NOT READY - ', 'DEGRADED - ', 'STATUS UNAVAILABLE')):
            color = 'brightred'
        prefix = f'#[fg={color}]'
        status = status.replace('#', '##')
    return f'{prefix}GATEWAY: {status}'


def console_models_line():
    try:
        names = sorted(entry.name for entry in MODELS.iterdir() if entry.is_dir())
    except OSError:
        names = []
    visible = [''.join(char if char.isprintable() else '?' for char in name).replace('#', '##')
               for name in names]
    return 'MODELS: ' + (', '.join(visible) if visible else '-')


def cleanup():
    if (RUN / 'nft-installed').exists():
        command(NFT, 'delete', 'table', 'inet', 'pair_student_gateway')
        (RUN / 'nft-installed').unlink()


def distribution_settings(data):
    cfg = parse(data)
    if (not isinstance(cfg, dict)
            or set(cfg) != {'schema', 'kind', 'dns_name', 'distribution_base_url'}
            or not integer(cfg['schema'], 1, 1) or cfg['kind'] != 'pair-gateway-distribution'):
        raise ValueError('Invalid distribution configuration')
    dns = cfg['dns_name']
    url = cfg['distribution_base_url']
    if (not isinstance(dns, str) or len(dns) > 253 or not DNS.fullmatch(dns)
            or not isinstance(url, str) or len(url) > 2048
            or not re.fullmatch(r'https://[a-z0-9.-]+(?::[0-9]{1,5})?(?:/[A-Za-z0-9._~-]+)*/?', url)):
        raise ValueError('Invalid distribution address')
    base = urlsplit(url)
    if (not base.hostname or not DNS.fullmatch(base.hostname) or base.port == 0
            or any(part in ('.', '..') for part in base.path.split('/'))):
        raise ValueError('Invalid distribution server')
    return cfg


def validate_credential_files(files, hostname):
    names = set(files)
    tls = set(TLS_FILES)
    if names == tls | {'token.json'}:
        credential_metadata(files['token.json'])
        return
    if names - {'token.json'} not in (tls | set(DISTRIBUTION_FILES[:2]), tls | set(DISTRIBUTION_FILES)):
        raise ValueError('Unexpected gateway credential files')
    if 'token.json' in files:
        credential_metadata(files['token.json'], allow_inactive=True)
    cfg = distribution_settings(files[DISTRIBUTION_FILES[0]])
    if cfg['dns_name'] != hostname:
        raise ValueError('Distribution DNS name differs from the enrolled DNS name')
    with tempfile.TemporaryDirectory() as directory:
        key = Path(directory) / 'public.pem'
        key.write_bytes(files[DISTRIBUTION_FILES[1]])
        command('/usr/bin/openssl', 'pkey', '-pubin', '-in', str(key), '-pubcheck', '-noout')
    if DISTRIBUTION_FILES[2] in files:
        ssl.create_default_context(cadata=files[DISTRIBUTION_FILES[2]].decode('ascii'))


def download_distribution(base, dns, name, context):
    connection = HTTPSConnection(base.hostname, base.port, context=context, timeout=5)
    try:
        connection.request('GET', f"{base.path.rstrip('/')}/{dns}/{name}",
                           headers={'Accept': 'application/json'})
        response = connection.getresponse()
        if response.status != HTTPStatus.OK:
            raise GatewayFailure(f'Distribution server HTTP {response.status:d}')
        # Bound the duration even if a peer keeps sending very slowly.
        deadline = time.monotonic() + 8
        data = bytearray()
        while len(data) <= LIMIT:
            chunk = response.read1(min(65536, LIMIT + 1 - len(data)))
            if time.monotonic() > deadline:
                raise TimeoutError('Distribution download deadline')
            if not chunk:
                return bytes(data)
            data.extend(chunk)
        raise ValueError('Oversized distributed file')
    finally:
        connection.close()


def verify_distribution(raw, dns, kind, public_key):
    envelope = parse(raw)
    if not isinstance(envelope, dict) or set(envelope) != {'payload', 'signature'}:
        raise ValueError('Invalid signed envelope')
    payload = base64.b64decode(envelope['payload'], validate=True)
    signature = base64.b64decode(envelope['signature'], validate=True)
    if len(signature) > 8192:
        raise ValueError('Oversized distribution signature')
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory)
        (path / 'signature').write_bytes(signature)
        (path / 'public.pem').write_bytes(public_key)
        subprocess.run(['/usr/bin/openssl', 'dgst', '-sha256', '-verify', str(path / 'public.pem'),
                        '-signature', str(path / 'signature')],
                       input=payload, capture_output=True, timeout=8, check=True)
    item = parse(payload)
    if (not isinstance(item, dict) or set(item) != {'schema', 'kind', 'dns_name', 'generation', 'expires_at', 'data'}
            or not integer(item['schema'], 1, 1) or item['kind'] != kind or item['dns_name'] != dns
            or not integer(item['generation'], 1, 2**31 - 1)
            or not integer(item['expires_at'], 1, 2**63 - 1)):
        raise ValueError('Invalid signed distribution metadata')
    return item, hashlib.sha256(payload).hexdigest()


def wait_for_distribution_route(host, stopped, timeout=30):
    deadline = time.monotonic() + timeout
    while not stopped.is_set():
        try:
            result = subprocess.run(['/usr/bin/getent', 'ahostsv4', host], capture_output=True,
                                    timeout=2, check=True, text=True)
        except subprocess.SubprocessError:
            result = None
        if result is not None:
            addresses = {line.split()[0] for line in result.stdout.splitlines() if line.strip()}
            for address in sorted(addresses):
                if stopped.is_set() or time.monotonic() >= deadline:
                    break
                try:
                    ip = ipaddress.IPv4Address(address)
                    if ip.is_loopback or ip.is_link_local or ip.is_unspecified:
                        continue
                    subprocess.run(['/usr/sbin/ip', '-4', 'route', 'get', str(ip)],
                                   capture_output=True, timeout=2, check=True)
                    return
                except (ValueError, subprocess.SubprocessError):
                    continue
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        stopped.wait(min(1, remaining))
    raise TimeoutError('Distribution network is unavailable')


def distribution_connection(raw):
    config = distribution_settings(raw)
    dns = config['dns_name']
    public_key = read_credential(DISTRIBUTION_FILES[1])
    ca = read_file(CREDENTIALS, DISTRIBUTION_FILES[2], private=True, optional=True)
    context = (ssl.create_default_context() if ca is None
               else ssl.create_default_context(cadata=ca.decode('ascii')))
    return dns, public_key, context, urlsplit(config['distribution_base_url'])


def save_distribution(documents):
    encoded = json.dumps(documents).encode()
    if len(encoded) > LIMIT:
        raise ValueError('Distribution documents exceed cache limit')
    replace_runtime_file(DISTRIBUTION_CACHE / 'documents.json', encoded)


def replace_runtime_file(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        pending = Path(stream.name)
        try:
            stream.write(data)
            stream.close()
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)


def check_distribution_generation(new, new_hash, old, old_hash):
    if new['generation'] < old['generation'] or (
            new['generation'] == old['generation'] and new_hash != old_hash):
        raise GatewayFailure('Distribution generation rejected')


def resolve_distribution(raw, stopped):
    dns, public_key, context, base = distribution_connection(raw)
    names = ('pair-gateway.json', 'token.json')
    kinds = ('pair-gateway-settings', 'pair-gateway-tokens')
    DISTRIBUTION_CACHE.mkdir(mode=0o700, exist_ok=True)

    def inspect(documents):
        return [verify_distribution(base64.b64decode(documents[name], validate=True), dns, kind, public_key)
                for name, kind in zip(names, kinds)]

    def usable(verified):
        config_item, token_item = (entry[0] for entry in verified)
        expires = min(config_item['expires_at'], token_item['expires_at'])
        if expires <= time.time():
            raise GatewayFailure('Distribution data expired')
        cfg = settings(json.dumps(config_item['data']))
        if cfg['dns_name'] != dns or cfg['generation'] != config_item['generation']:
            raise ValueError('Signed settings do not match distribution metadata')
        tokens = json.dumps(token_item['data'])
        active = any(entry['expires_at'] > time.time() for entry in
                     credential_metadata(tokens, allow_inactive=True))
        return cfg, tokens, expires, active

    cache = read_file(DISTRIBUTION_CACHE, 'documents.json', private=True, optional=True)
    previous = inspect(parse(cache)) if cache is not None else None
    phase = 'route'
    try:
        wait_for_distribution_route(base.hostname, stopped)
        phase = 'download'
        documents = {name: base64.b64encode(download_distribution(base, dns, name, context)).decode('ascii')
                     for name in names}
        phase = 'verify'
        current = inspect(documents)
        if previous is not None:
            for (new, new_hash), (old, old_hash) in zip(current, previous):
                check_distribution_generation(new, new_hash, old, old_hash)
        result = usable(current)
        save_distribution(documents)
    except (OSError, ValueError, TypeError, KeyError, HTTPException, subprocess.SubprocessError,
            GatewayFailure) as error:
        if previous is None:
            raise distribution_failure(error, phase) from None
        result = usable(previous)
        replace_runtime_file(RUN / 'distribution-cache-in-use', b'')
        print('PAIR Gateway using cached distribution files', file=sys.stderr)
        return result
    (RUN / 'distribution-cache-in-use').unlink(missing_ok=True)
    return result


def refresh_distribution_tokens(raw):
    """Refresh the token document while retaining the settings used for this VIP."""
    phase = 'verify'
    try:
        dns, public_key, context, base = distribution_connection(raw)
        documents = parse(read_file(DISTRIBUTION_CACHE, 'documents.json', private=True))
        config, _ = verify_distribution(base64.b64decode(documents['pair-gateway.json'], validate=True),
                                        dns, 'pair-gateway-settings', public_key)
        old, old_hash = verify_distribution(base64.b64decode(documents['token.json'], validate=True),
                                            dns, 'pair-gateway-tokens', public_key)
        phase = 'download'
        raw_tokens = download_distribution(base, dns, 'token.json', context)
        phase = 'verify'
        new, new_hash = verify_distribution(raw_tokens, dns, 'pair-gateway-tokens', public_key)
        check_distribution_generation(new, new_hash, old, old_hash)
        expires = min(config['expires_at'], new['expires_at'])
        if expires <= time.time():
            raise GatewayFailure('Distribution data expired')
        metadata = credential_metadata(json.dumps(new['data']), allow_inactive=True)
        documents['token.json'] = base64.b64encode(raw_tokens).decode('ascii')
        save_distribution(documents)
    except (OSError, ValueError, TypeError, KeyError, HTTPException, subprocess.SubprocessError,
            GatewayFailure) as error:
        replace_runtime_file(RUN / 'distribution-refresh-failed', b'')
        print(f'PAIR Gateway token refresh failed: {distribution_failure(error, phase)}', file=sys.stderr)
        return None
    (RUN / 'distribution-refresh-failed').unlink(missing_ok=True)
    print('PAIR Gateway token list verified on VIP acquisition', file=sys.stderr)
    return metadata, expires


def master_notification():
    try:
        with (RUN / 'vrrp-state').open() as stream:
            if stream.read() == 'master':
                info = os.fstat(stream.fileno())
                return info.st_ino, info.st_mtime_ns
    except FileNotFoundError:
        pass
    return None


def registered_storage():
    boot = parse((BOOT / 'state.json').read_bytes())
    if boot.get('mode') not in ('Normal', 'Unlock'):
        return
    directory = boot.get('storage_directory')
    if not directory:
        return
    if not isinstance(directory, str) or Path(directory).name != directory or directory in ('.', '..'):
        raise ValueError('Invalid registered storage directory')
    if not (BOOT / 'ntfs').is_mount():
        raise ValueError('Registered NTFS mount is missing')
    storage = BOOT / 'ntfs' / directory
    return storage


def configured_gateway():
    storage = registered_storage()
    if storage is None:
        return
    raw = read_file(storage, 'pair-gateway.json', optional=True)
    if raw is None:
        return
    cfg = settings(raw)
    if not cfg['enabled']:
        return
    return storage, cfg


def serve():
    storage = registered_storage()
    if storage is None:
        return
    distribution = enrolled_distribution()
    stopped = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopped.set())
    tokens = expires = None
    if distribution is None:
        configured = configured_gateway()
        if configured is None:
            return
        _, cfg = configured
    else:
        cfg, tokens, expires, active = resolve_distribution(distribution, stopped)
        if not cfg['enabled'] or not active:
            return
    requested = None if distribution is not None else node_interface(
        read_file(storage, 'pair-gateway-node.json', optional=True))
    interface = wait_for_interface(ipaddress.IPv4Interface(cfg['virtual_ipv4']), requested, stopped)
    if interface is None or stopped.is_set():
        return
    os.chown(RUN, 0, GATEWAY_GID)
    metadata = setup_credentials(cfg['dns_name'], token_data=tokens)
    token_expiry = max(entry['expires_at'] for entry in metadata)
    health = {
        'dns_name': cfg['dns_name'],
        'expires_at': token_expiry if expires is None else min(token_expiry, expires),
        'readiness_model_ids': cfg['readiness_model_ids'],
    }
    write_file('health.json', json.dumps(health))
    write_file('console-endpoint.json', json.dumps({'vip': cfg['virtual_ipv4'], 'interface': interface}))
    write_file('Caddyfile', caddy_config(cfg['dns_name']), group=True)
    write_file('keepalived.conf', keepalived_config(cfg, interface))
    write_file('gateway.nft', firewall_config(cfg, interface))

    caddy = ('/usr/bin/setpriv', '--reuid=' + GATEWAY_USER, '--regid=' + GATEWAY_USER,
             '--clear-groups', '--inh-caps=-all,+net_bind_service',
             '--ambient-caps=-all,+net_bind_service', '--no-new-privs', '/usr/bin/caddy')
    caddy_args = ('--config', str(RUN / 'Caddyfile'), '--adapter', 'caddyfile')
    caddy_env = {**os.environ, 'HOME': str(RUN), 'XDG_DATA_HOME': str(RUN / 'caddy'),
                 'XDG_CONFIG_HOME': str(RUN / 'caddy')}
    (RUN / 'caddy').mkdir(mode=0o700)
    os.chown(RUN / 'caddy', GATEWAY_GID, GATEWAY_GID)
    keepalived = ('/usr/sbin/keepalived', '--vrrp', '--dont-fork', '--use-file', str(RUN / 'keepalived.conf'),
                  '--pid', str(RUN / 'keepalived.pid'), '--vrrp_pid', str(RUN / 'vrrp.pid'))

    command(*caddy, 'validate', *caddy_args, env=caddy_env)
    command(*keepalived, '--config-test')
    if stopped.is_set():
        return
    if expires is not None and time.time() >= expires:
        raise RuntimeError('Gateway distribution expired before startup')
    command(NFT, '-f', str(RUN / 'gateway.nft'))
    write_file('nft-installed', b'')
    with ExitStack() as stack:
        auth = stack.enter_context(AuthServer(str(RUN / 'auth.sock'), AuthHandler))
        auth.token_state = metadata, expires
        thread = threading.Thread(target=auth.serve_forever, daemon=True)
        thread.start()
        stack.callback(auth.shutdown)
        proxy = subprocess.Popen((*caddy, 'run', *caddy_args), stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, env=caddy_env)
        stack.callback(terminate, proxy)
        if stopped.is_set():
            return
        # init_fail holds the VRRP instance in FAULT until the HTTPS probe succeeds twice.
        vrrp = subprocess.Popen(keepalived)
        stack.callback(terminate, vrrp)
        last_ready = next_check = time.monotonic()
        refreshed_master = None
        while not stopped.wait(0.5):
            if expires is not None and time.time() >= expires:
                raise GatewayFailure('Distribution data expired')
            if proxy.poll() is not None or vrrp.poll() is not None or not thread.is_alive():
                raise GatewayFailure('Gateway component exited')
            now = time.monotonic()
            if now >= next_check:
                last_ready = check_vrrp_readiness(interface, cfg['virtual_ipv4'], last_ready, now)
                next_check = now + 5
            if distribution is not None:
                master = master_notification()
                if master is not None and master != refreshed_master and owns_vip(interface, cfg['virtual_ipv4']):
                    refreshed_master = master
                    refreshed = refresh_distribution_tokens(distribution)
                    if refreshed is not None and not stopped.is_set():
                        metadata, expires = refreshed
                        auth.token_state = refreshed
                        latest_token = max((entry['expires_at'] for entry in metadata), default=0)
                        if latest_token <= time.time():
                            return
                        health['expires_at'] = min(latest_token, expires)
                        replace_runtime_file(RUN / 'health.json', json.dumps(health).encode())


def main():
    action = sys.argv[1]
    try:
        if action in ('console-status', 'console-status-tmux'):
            print(console_status_line(console_status(), tmux=action == 'console-status-tmux'))
            return 0
        if action == 'console-models-tmux':
            print(console_models_line())
            return 0
        if action == 'vrrp-status':
            write_vrrp_status(sys.argv[2])
            return 0
        if action == 'check':
            return 0 if healthy() else 1
        if action == 'retry-delay':
            delay = retry_delay(retry_failures())
            if delay:
                deadline = RUN / 'retry-deadline'
                deadline.write_text(str(int(time.monotonic()) + delay))
                print(f'Gateway retry in {delay} seconds', file=sys.stderr)
                try:
                    time.sleep(delay)
                finally:
                    deadline.unlink(missing_ok=True)
        elif action == 'cleanup':
            try:
                cleanup()
            finally:
                result = os.environ.get('SERVICE_RESULT')
                if result == 'success':
                    (BOOT / 'gateway-retry-count').unlink(missing_ok=True)
                    (BOOT / 'gateway-failure').unlink(missing_ok=True)
                elif result is not None:
                    (BOOT / 'gateway-retry-count').write_text(str(min(5, retry_failures() + 1)))
        elif action == 'serve':
            (BOOT / 'gateway-failure').unlink(missing_ok=True)
            serve()
        elif action == 'credential-preflight':
            if os.geteuid() != 0:
                raise RuntimeError('Credential preflight requires root')
            distribution = enrolled_distribution()
            if distribution is None:
                configured = configured_gateway()
                if configured is None:
                    raise RuntimeError('No enabled gateway configuration for this boot')
                _, cfg = configured
            else:
                cfg = distribution_settings(distribution)
            with tempfile.TemporaryDirectory(prefix='pair-credential-check-', dir='/run') as directory:
                setup_credentials(cfg['dns_name'], Path(directory), tls_only=distribution is not None)
            print('Gateway credential preflight passed.')
        else:
            raise ValueError('Unknown gateway action')
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, AttributeError, HTTPException,
            subprocess.SubprocessError) as error:
        if action in ('console-status', 'console-status-tmux'):
            print(console_status_line('STATUS UNAVAILABLE', tmux=action == 'console-status-tmux'))
            return 0
        if action == 'serve':
            try:
                reason = str(error) if isinstance(error, GatewayFailure) else 'check gateway log'
                (BOOT / 'gateway-failure').write_text(reason, encoding='ascii')
            except OSError:
                pass
        if action != 'check':
            # Configuration, command stderr and request data can contain private values.
            detail = str(error) if type(error) in (RuntimeError, GatewayFailure) else type(error).__name__
            print(f'PAIR student gateway {action} failed ({detail})', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
