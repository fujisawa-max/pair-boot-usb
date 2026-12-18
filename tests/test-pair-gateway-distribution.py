"""Check signed gateway distribution with generated test-only keys."""
import base64
import json
from pathlib import Path
import runpy
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
API = runpy.run_path(str(ROOT / 'runtime/pair-gateway.py'))
PUBLISHER = runpy.run_path(str(ROOT / 'scripts/publish-gateway-distribution.py'))
DNS = 'pair.example.org'
ENROLLMENT = {'schema': 1, 'kind': 'pair-gateway-distribution', 'dns_name': DNS,
              'distribution_base_url': 'https://config.example.org/pair'}
SETTINGS = {'schema': 1, 'generation': 2, 'dns_name': DNS, 'enabled': True,
            'virtual_ipv4': '192.0.2.100/24', 'virtual_router_id': 12,
            'client_ipv4_networks': ['198.51.100.0/24'], 'readiness_model_ids': ['PAIR-Code']}


class DistributionTests(unittest.TestCase):
    def test_waits_for_dns_and_route_before_http(self):
        stopped = Mock()
        stopped.is_set.return_value = False
        resolved = subprocess.CompletedProcess([], 0, stdout='192.0.2.53 STREAM config.example.org\n')
        routed = subprocess.CompletedProcess([], 0)
        with patch.object(subprocess, 'run', side_effect=[
                subprocess.TimeoutExpired('getent', 2), resolved, routed]) as run:
            API['wait_for_distribution_route']('config.example.org', stopped)
        self.assertEqual(run.call_args_list[-1].args[0],
                         ['/usr/sbin/ip', '-4', 'route', 'get', '192.0.2.53'])
        self.assertEqual(stopped.wait.call_count, 1)

    def test_https_enrollment_rejects_url_authority_and_path_changes(self):
        self.assertEqual(API['distribution_settings'](json.dumps(ENROLLMENT)), ENROLLMENT)
        for url in ('http://config.example.org/pair', 'https://user@config.example.org',
                    'https://config.example.org/path/../elsewhere', 'https://config.example.org/#x',
                    'https://config.example.org:70000', 'https://config.example.org/pair?x=1'):
            with self.subTest(url=url), self.assertRaises(ValueError):
                API['distribution_settings'](json.dumps({**ENROLLMENT, 'distribution_base_url': url}))

    def test_signed_pair_outage_rollback_and_token_revocation(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            key = root / 'test-private.pem'
            subprocess.run(['openssl', 'genpkey', '-algorithm', 'EC', '-pkeyopt',
                            'ec_paramgen_curve:P-256', '-out', str(key)], check=True)
            public = subprocess.check_output(['openssl', 'pkey', '-in', str(key), '-pubout'])
            expiry = int(time.time()) + 3600
            cache = root / 'cache'

            def document(name, data, generation):
                source = root / 'input.json'
                source.write_text(json.dumps(data))
                with tempfile.TemporaryDirectory(dir=root) as target:
                    output = Path(target) / name
                    subprocess.run([sys.executable, str(ROOT / 'scripts/sign-gateway-distribution.py'),
                                    '--input', str(source), '--output', str(output), '--dns-name', DNS,
                                    '--generation', str(generation), '--expires-at', str(expiry),
                                    '--signing-key', str(key)], check=True)
                    return output.read_bytes()

            settings = document('pair-gateway.json', SETTINGS, 2)
            token_document = document('token.json', {'tokens': [{'sha256': 'a' * 64, 'expires_at': expiry}]}, 2)
            revoked = document('token.json', {'tokens': []}, 3)
            stage = root / 'stage'
            stage.mkdir()
            web = root / 'web'
            web.mkdir()
            (stage / 'pair-gateway.json').write_bytes(settings)
            (stage / 'token.json').write_bytes(revoked)
            PUBLISHER['publish'](API, stage, web, DNS, public)
            self.assertEqual((web / DNS / 'token.json').read_bytes(), revoked)
            (stage / 'token.json').write_bytes(token_document)
            with self.assertRaises(ValueError):
                PUBLISHER['publish'](API, stage, web, DNS, public)
            self.assertEqual((web / DNS / 'token.json').read_bytes(), revoked)
            with self.assertRaises(ValueError):
                PUBLISHER['publish'](API, stage, web, 'other.example.org', public)
            bad = json.loads(settings)
            bad['payload'] = base64.b64encode(b'{}').decode()
            verify = API['verify_distribution']
            with self.assertRaises(subprocess.CalledProcessError):
                verify(json.dumps(bad), DNS, 'pair-gateway-settings', public)
            with self.assertRaises(ValueError):
                verify(settings, 'other.example.org', 'pair-gateway-settings', public)
            with self.assertRaises(ValueError):
                verify(settings, DNS, 'pair-gateway-tokens', public)

            resolve = API['resolve_distribution']
            documents = {'pair-gateway.json': settings, 'token.json': token_document}

            def download(base, dns, name, context):
                return documents[name]

            def read_cache(directory, name, **kwargs):
                path = directory / name
                return path.read_bytes() if path.exists() else None

            files = {name: b'tls' for name in API['TLS_FILES']}
            files.update({'gateway-distribution.json': json.dumps(ENROLLMENT).encode(),
                          'distribution-signing-public.pem': public})
            API['validate_credential_files'](files, DNS)
            API['validate_credential_files']({**files, 'token.json': b'{"tokens":[]}'}, DNS)
            with self.assertRaises(ValueError):
                API['validate_credential_files'](files, 'other.example.org')
            with patch.dict(resolve.__globals__, RUN=root, DISTRIBUTION_CACHE=cache, read_file=read_cache,
                            read_credential=lambda _: public, download_distribution=download,
                            wait_for_distribution_route=lambda *_: None):
                stopped = threading.Event()
                raw = json.dumps(ENROLLMENT)
                self.assertTrue(resolve(raw, stopped)[3])
                refresh = API['refresh_distribution_tokens']
                initial_cache = (cache / 'documents.json').read_bytes()
                with patch.dict(resolve.__globals__, download_distribution=Mock(
                        side_effect=ConnectionRefusedError('private address'))) as dependencies:
                    self.assertIsNone(refresh(raw))
                    self.assertTrue((root / 'distribution-refresh-failed').exists())
                    self.assertEqual(dependencies['download_distribution'].call_args.args[2], 'token.json')
                self.assertEqual((cache / 'documents.json').read_bytes(), initial_cache)
                documents['token.json'] = revoked
                self.assertEqual(refresh(raw), ([], expiry))
                self.assertFalse((root / 'distribution-refresh-failed').exists())
                refreshed_cache = (cache / 'documents.json').read_bytes()
                self.assertEqual(json.loads(refreshed_cache)['pair-gateway.json'],
                                 json.loads(initial_cache)['pair-gateway.json'])
                self.assertFalse(resolve(raw, stopped)[3])
                documents['token.json'] = token_document
                self.assertIsNone(refresh(raw))
                self.assertFalse(resolve(raw, stopped)[3])
                documents.clear()
                self.assertFalse(resolve(raw, stopped)[3])
                self.assertTrue((root / 'distribution-cache-in-use').exists())
                documents.update({'pair-gateway.json': settings, 'token.json': revoked})
                self.assertFalse(resolve(raw, stopped)[3])
                self.assertFalse((root / 'distribution-cache-in-use').exists())
                with patch.dict(resolve.__globals__, DISTRIBUTION_CACHE=root / 'new-boot'):
                    for error, reason in (
                        (ConnectionRefusedError('private address'), 'Distribution server unreachable'),
                        (ssl.SSLCertVerificationError('private certificate'), 'Server TLS certificate rejected'),
                        (API['GatewayFailure']('Distribution server HTTP 404'), 'Distribution server HTTP 404'),
                    ):
                        with patch.dict(resolve.__globals__, download_distribution=Mock(side_effect=error)):
                            with self.assertRaisesRegex(RuntimeError, f'^{reason}$'):
                                resolve(raw, stopped)


if __name__ == '__main__':
    unittest.main()
