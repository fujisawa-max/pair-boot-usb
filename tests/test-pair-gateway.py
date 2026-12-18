"""Student gateway fixtures use synthetic configuration and credentials."""
import hashlib
import ipaddress
import json
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import Mock, patch

API = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'runtime/pair-gateway.py'))
CONFIG = {
    'schema': 1, 'generation': 1, 'enabled': True,
    'virtual_ipv4': '192.0.2.240/24', 'dns_name': 'pair-lab.example',
    'virtual_router_id': 42, 'client_ipv4_networks': ['198.51.100.0/24'],
    'readiness_model_ids': ['PAIR-Code'],
}


def link(name, ip):
    return {'ifname': name, 'flags': ['UP', 'LOWER_UP', 'MULTICAST'], 'link_type': 'ether',
            'addr_info': [{'local': ip, 'prefixlen': 24, 'scope': 'global'}]}


class GatewayTests(unittest.TestCase):
    def test_settings_reject_unsafe_and_ambiguous_values(self):
        self.assertEqual(API['settings'](json.dumps(CONFIG)), CONFIG)
        invalid = [
            {'enabled': 1}, {'schema': True}, {'generation': 0}, {'virtual_router_id': 256},
            {'virtual_ipv4': '192.0.2.255/24'}, {'virtual_ipv4': '2001:db8::1/64'},
            {'dns_name': 'pair.example\nrespond 200'}, {'client_ipv4_networks': ['0.0.0.0/0']},
            {'client_ipv4_networks': ['198.51.100.1/24']}, {'readiness_model_ids': []},
            {'extra': True},
        ]
        for changed in invalid:
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                API['settings'](json.dumps({**CONFIG, **changed}))
        with self.assertRaisesRegex(ValueError, 'Duplicate'):
            API['settings']('{"enabled":true,"enabled":false}')

    def test_gateway_files_are_optional_but_links_and_case_collisions_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            storage = Path(temporary)
            name = 'pair-gateway.json'
            path = storage / name
            self.assertIsNone(API['read_file'](storage, name, optional=True))
            path.write_text('{}')
            self.assertEqual(API['read_file'](storage, name), b'{}')
            (storage / name.upper()).write_text('{}')
            with self.assertRaisesRegex(ValueError, 'Case collision'):
                API['read_file'](storage, name)
            (storage / name.upper()).unlink()
            path.unlink()
            path.symlink_to(storage / 'missing')
            with self.assertRaises(OSError):
                API['read_file'](storage, name, optional=True)

    def test_missing_disabled_invalid_and_test_mode_never_start_services(self):
        serve = API['serve']
        with tempfile.TemporaryDirectory() as temporary:
            boot = Path(temporary)
            with patch.dict(serve.__globals__, {'BOOT': boot}), patch.object(Path, 'is_mount', return_value=True):
                (boot / 'ntfs' / 'GPU-Linux').mkdir(parents=True)
                state = boot / 'state.json'
                cfg = boot / 'ntfs/GPU-Linux/pair-gateway.json'
                state.write_text(json.dumps({'mode': 'Normal', 'storage_directory': 'GPU-Linux'}))
                with patch.dict(serve.__globals__, {'command': lambda *_: self.fail('Unexpected service')}):
                    serve()
                    cfg.write_text(json.dumps({**CONFIG, 'enabled': False}))
                    serve()
                    cfg.write_text('{')
                    with self.assertRaises(ValueError):
                        serve()
                    state.write_text(json.dumps({'mode': 'TEST', 'storage_directory': 'GPU-Linux'}))
                    serve()

    def test_interface_requires_unique_wired_link_in_vip_subnet(self):
        select = API['select_interface']
        vip = ipaddress.IPv4Interface(CONFIG['virtual_ipv4'])
        links = [link('enp1s0', '192.0.2.2'), link('enp2s0', '192.0.2.3'),
                 link('enp3s0', '203.0.113.2'), link('wlan0', '192.0.2.4')]
        wired = lambda name: name.startswith('en')
        self.assertEqual(select(vip, links, wired, 'enp2s0'), 'enp2s0')
        for requested in (None, 'wlan0', 'enp3s0'):
            with self.subTest(requested=requested), self.assertRaises(ValueError):
                select(vip, links, wired, requested)
        with self.assertRaisesRegex(ValueError, 'already configured'):
            select(vip, links + [link('enp4s0', str(vip.ip))], wired, 'enp2s0')

    def test_gateway_waits_for_ipv4_and_rejects_ambiguous_links(self):
        wait = API['wait_for_interface']
        vip = ipaddress.IPv4Interface(CONFIG['virtual_ipv4'])
        stopped = Mock()
        stopped.is_set.return_value = False
        ready = link('enp1s0', '192.0.2.2')
        with patch.dict(wait.__globals__, {'is_wired': lambda _: True,
                                           'command': Mock(side_effect=[b'[]', json.dumps([ready]).encode()])}):
            self.assertEqual(wait(vip, None, stopped), 'enp1s0')
        stopped.wait.assert_called_once_with(1)

        with patch.dict(wait.__globals__, {'command': Mock(return_value=b'[]')}):
            with self.assertRaisesRegex(RuntimeError, 'No eligible wired IPv4 interface'):
                wait(vip, None, stopped, timeout=0)
        links = json.dumps([ready, link('enp2s0', '192.0.2.3')]).encode()
        with patch.dict(wait.__globals__, {'is_wired': lambda _: True,
                                           'command': Mock(return_value=links)}):
            with self.assertRaises(ValueError) as error:
                wait(vip, None, stopped)
        self.assertNotIsInstance(error.exception, API['InterfaceNotReady'])
        stopped.wait.assert_called_once_with(1)

    def test_bearer_checks_hash_expiry_and_duplicate_headers(self):
        token = 'A' * 43
        metadata = {'sha256': hashlib.sha256(token.encode()).hexdigest(), 'expires_at': 20}
        valid = 'Bearer ' + token
        self.assertTrue(API['authorized']([valid], [metadata], 19))
        for headers in ([], [token], ['Bearer ' + 'B' * 43], [valid, valid], [valid + ' ']):
            self.assertFalse(API['authorized'](headers, [metadata], 19))
        self.assertFalse(API['authorized']([valid], [metadata], 20))
        with self.assertRaises(ValueError):
            API['credential_metadata'](json.dumps(metadata))

    def test_multiple_tokens_keep_independent_expirations(self):
        first = {'sha256': hashlib.sha256(b'A' * 43).hexdigest(), 'expires_at': 20}
        second = {'sha256': hashlib.sha256(b'B' * 43).hexdigest(), 'expires_at': 2**63 - 1}
        parse_metadata = API['credential_metadata']
        self.assertEqual(parse_metadata(json.dumps(second)), [second])
        entries = parse_metadata(json.dumps({'tokens': [first, second]}))
        self.assertTrue(API['authorized'](['Bearer ' + 'A' * 43], entries, 19))
        self.assertFalse(API['authorized'](['Bearer ' + 'A' * 43], entries, 20))
        self.assertTrue(API['authorized'](['Bearer ' + 'B' * 43], entries, 20))
        for invalid in ([], [second, second], [second, {}], [first]):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                parse_metadata(json.dumps({'tokens': invalid}))

    def test_console_distinguishes_starting_standby_vip_and_failure(self):
        status = API['console_status']
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory)
            command = Mock(return_value=b'active\n')
            with patch.dict(status.__globals__, {'RUN': run, 'BOOT': run, 'command': command}):
                self.assertIn('STARTING', status())
                (run / 'console-endpoint.json').write_text(
                    json.dumps({'vip': CONFIG['virtual_ipv4'], 'interface': 'enp1s0'}))
                (run / 'vrrp-state').write_text('backup')
                self.assertEqual(status(), 'READY - waiting for VIP')
                (run / 'vrrp-state').write_text('fault')
                self.assertTrue(status().startswith('NOT READY'))
                (run / 'vrrp-state').write_text('master')
                command.side_effect = [b'active', b'[]']
                self.assertEqual(status(), 'STARTING - assigning VIP')
                vip = str(ipaddress.IPv4Interface(CONFIG['virtual_ipv4']).ip)
                addresses = json.dumps([{'addr_info': [{'local': vip}]}]).encode()
                command.side_effect = [b'active', addresses, b'active', addresses, b'active', b'failed', b'inactive']
                self.assertEqual(status(), f'ACTIVE - VIP {vip}')
                (run / 'distribution-refresh-failed').touch()
                self.assertEqual(status(), 'DEGRADED - VIP active / distribution error')
                (run / 'distribution-refresh-failed').unlink()
                (run / 'distribution-cache-in-use').touch()
                (run / 'vrrp-state').write_text('backup')
                self.assertEqual(status(), 'DEGRADED - waiting for VIP / distribution error')
                self.assertTrue(status().startswith('FAILED'))
                self.assertEqual(status(), 'STOPPED / NOT CONFIGURED')
                (run / 'gateway-failure').write_text('Distribution server unreachable')
                command.side_effect = [b'inactive']
                self.assertEqual(status(), 'FAILED - Distribution server unreachable')
                (run / 'gateway-retry-count').write_text('2')
                (run / 'retry-deadline').write_text('110')
                command.side_effect = [b'activating']
                with patch('time.monotonic', return_value=100):
                    self.assertEqual(status(), 'RETRY in 10s - Distribution server unreachable')

    def test_tmux_gateway_status_colors_keep_plain_status_available(self):
        line = API['console_status_line']
        for status, color in (
            ('ACTIVE - VIP 192.0.2.240', 'brightgreen'),
            ('READY - waiting for VIP', 'brightwhite'),
            ('STARTING - assigning VIP', 'brightwhite'),
            ('STOPPED / NOT CONFIGURED', 'brightwhite'),
            ('STOPPED / NOT CONNECTED', 'brightwhite'),
            ('FAILED - Distribution server unreachable', 'brightred'),
            ('RETRY in 10s - Distribution server unreachable', 'brightred'),
            ('RETRYING - starting gateway', 'brightred'),
            ('NOT READY - check network / HTTPS / models', 'brightred'),
            ('DEGRADED - VIP active / distribution error', 'brightred'),
            ('STATUS UNAVAILABLE', 'brightred'),
        ):
            with self.subTest(status=status):
                self.assertEqual(line(status), f'GATEWAY: {status}')
                self.assertEqual(line(status, tmux=True), f'#[fg={color}]GATEWAY: {status}')
        self.assertIn('##[fg=blue]', line('FAILED - #[fg=blue]', tmux=True))

    def test_tmux_model_line_lists_folders_and_escapes_terminal_text(self):
        line = API['console_models_line']
        with tempfile.TemporaryDirectory() as directory:
            models = Path(directory) / 'models'
            with patch.dict(line.__globals__, MODELS=models):
                self.assertEqual(line(), 'MODELS: -')
                models.mkdir()
                (models / 'llama-presets.ini').touch()
                (models / 'loose-model.gguf').touch()
                self.assertEqual(line(), 'MODELS: -')
                for name in ('PAIR-Vision', 'PAIR-Fast', 'PAIR-Code', 'bad\n#[fg=red]'):
                    (models / name).mkdir()
                self.assertEqual(line(),
                                 'MODELS: PAIR-Code, PAIR-Fast, PAIR-Vision, bad?##[fg=red]')

    def test_restart_delay_grows_with_jitter_and_caps_at_two_minutes(self):
        self.assertEqual(API['retry_delay'](0), 0)
        for failures, limits in enumerate(((5, 10), (10, 20), (20, 40), (40, 80), (60, 120)), 1):
            with patch('random.randint', side_effect=lambda lower, upper: upper) as draw:
                self.assertEqual(API['retry_delay'](failures) + 1, limits[1])
                draw.assert_called_once_with(*limits)

    def test_waiting_for_vip_is_healthy_but_missing_vip_as_master_times_out(self):
        check = API['check_vrrp_readiness']
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            count = state / 'gateway-retry-count'
            count.write_text('3')
            role = state / 'vrrp-state'
            with patch.dict(check.__globals__, RUN=state, BOOT=state, owns_vip=Mock(return_value=False)):
                role.write_text('backup')
                self.assertEqual(check('eth0', CONFIG['virtual_ipv4'], 0, 200), 200)
                self.assertFalse(count.exists())
                role.write_text('master')
                self.assertEqual(check('eth0', CONFIG['virtual_ipv4'], 200, 220), 200)
                with self.assertRaisesRegex(RuntimeError, 'Could not acquire VIP'):
                    check('eth0', CONFIG['virtual_ipv4'], 200, 300)
                role.write_text('fault')
                with self.assertRaisesRegex(RuntimeError, 'Gateway health checks failed'):
                    check('eth0', CONFIG['virtual_ipv4'], 200, 300)

    def test_generated_configs_limit_routes_and_network_scope(self):
        caddy = API['caddy_config'](CONFIG['dns_name'])
        self.assertIn('strict_sni_host', caddy)
        self.assertIn('protocols h1 h2', caddy)
        self.assertIn('header_up -Authorization', caddy)
        self.assertIn('forward_auth unix/', caddy)
        self.assertIn('flush_interval -1', caddy)
        self.assertIn('method GET', caddy)
        self.assertIn('method POST', caddy)
        nft = API['firewall_config'](CONFIG, 'enp1s0')
        self.assertIn('iifname "enp1s0" ip daddr 192.0.2.240 ip saddr { 198.51.100.0/24 } tcp dport 443 accept', nft)
        self.assertIn('tcp dport 443 drop', nft)
        self.assertNotIn('flush ruleset', nft)
        keepalived = API['keepalived_config'](CONFIG, 'enp1s0')
        for item in ('state BACKUP', 'nopreempt', 'init_fail', 'fall 2', 'rise 2', '192.0.2.240/24 dev enp1s0'):
            self.assertIn(item, keepalived)
