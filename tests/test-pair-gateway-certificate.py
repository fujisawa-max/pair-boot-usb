"""Exercise the operator CLI only with short-lived, synthetic OpenSSL fixtures."""
import base64
import hashlib
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/issue-pair-gateway-certificate.py'
CHECK = ROOT / 'scripts/check-pair-gateway-bundle.py'


class GatewayEnrollmentPathsTests(unittest.TestCase):
    def test_approved_digest_file_and_node_output(self):
        checker = runpy.run_path(str(CHECK))

        def read_file(directory, name):
            return (directory / name).read_bytes()

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            digest_file = root / 'approved.sha256'
            digest = 'a1' * 32
            for content in (digest, digest.upper() + '  pcr-policy-public.pem\n'):
                digest_file.write_text(content)
                self.assertEqual(checker['read_digest'](digest_file, read_file), digest)
            for content in ('invalid', digest + '\n' + digest):
                digest_file.write_text(content)
                with self.assertRaises(ValueError):
                    checker['read_digest'](digest_file, read_file)

            self.assertEqual(checker['node_output'](root, 'node-1'), root / 'node-1/pair-gateway-v2.cred')
            with self.assertRaises(ValueError):
                checker['node_output'](root, '../outside')
            (root / 'linked-node').symlink_to(root, target_is_directory=True)
            with self.assertRaises(ValueError):
                checker['node_output'](root, 'linked-node')

    def test_node_output_creates_private_directory_without_overwriting(self):
        checker = runpy.run_path(str(CHECK))
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            key = root / 'public.pem'
            key.write_bytes(b'synthetic public key')
            digest = hashlib.sha256(key.read_bytes()).hexdigest()
            scratch = root / 'scratch'
            scratch.mkdir()
            target = checker['node_output'](root, 'node-1')
            blob = base64.b64encode(bytes.fromhex('faf7eb9341e3412ca1a436f95a29362f'))
            with patch.object(Path, 'is_char_device', return_value=True), patch(
                    'subprocess.run', return_value=subprocess.CompletedProcess([], 0, blob)):
                def encrypt(expected):
                    checker['encrypt']({}, 'pair.example', key, expected, target, scratch,
                                       lambda directory, name: (directory / name).read_bytes(),
                                       create_node_dir=True)

                with self.assertRaises(ValueError):
                    encrypt('0' * 64)
                self.assertFalse(target.parent.exists())
                encrypt(digest)
                self.assertEqual(target.read_bytes(), blob)
                self.assertEqual(os.stat(target.parent).st_mode & 0o777, 0o700)
                self.assertEqual(os.stat(target).st_mode & 0o777, 0o600)
                with self.assertRaises(ValueError):
                    encrypt(digest)


@unittest.skipUnless(shutil.which('openssl'), 'OpenSSL is needed for the synthetic certificate fixture')
class GatewayCertificateTests(unittest.TestCase):
    def test_bundle_check_rejects_certificate_without_authority_key_identifier(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            output = directory / 'credentials'
            hostname = 'pair-lab.example'
            passphrase = 'synthetic-passphrase'
            generated = subprocess.run(
                ['bash', str(ROOT / 'scripts/make-pair-test-credentials.sh'),
                 '--passphrase-stdin', str(output), hostname, 'node-a'],
                input=passphrase + '\n', capture_output=True, text=True, timeout=45)
            self.assertEqual(generated.returncode, 0, generated.stderr)
            node = output / 'nodes/node-a'
            ca = node / 'ca.pem'
            leaf = node / 'fullchain.pem'
            check = [sys.executable, str(CHECK), '--directory', str(node),
                     '--dns-name', hostname, '--trusted-ca', str(ca)]
            accepted = subprocess.run(check, capture_output=True, text=True, timeout=15)
            self.assertEqual(accepted.returncode, 0, accepted.stderr)

            extensions = directory / 'without-aki.cnf'
            extensions.write_text(
                'basicConstraints=critical,CA:FALSE\n'
                'keyUsage=critical,digitalSignature\n'
                'extendedKeyUsage=serverAuth\n'
                'authorityKeyIdentifier=none\n'
                f'subjectAltName=DNS:{hostname}\n', encoding='ascii')
            self.run_ssl('x509', '-req', '-in', output / 'node-a.csr.pem',
                         '-CA', ca, '-CAkey', output / 'ca-signing.key.pem',
                         '-passin', 'pass:' + passphrase, '-set_serial', '2',
                         '-days', '1', '-extfile', extensions, '-out', leaf)
            self.run_ssl('verify', '-CAfile', ca, '-purpose', 'sslserver',
                         '-verify_hostname', hostname, leaf)
            rejected = subprocess.run(check, capture_output=True, text=True, timeout=15)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn('Gateway bundle check failed', rejected.stderr)

    def test_issue_checks_csr_ca_hostname_and_safe_output(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            ca, key, csr, other = [directory / name for name in
                                   ('ca.pem', 'ca.key', 'node.csr', 'other.csr')]
            self.run_ssl('req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:P-256',
                         '-noenc', '-days', '5', '-subj', '/CN=Synthetic Test CA',
                         '-addext', 'basicConstraints=critical,CA:TRUE',
                         '-addext', 'keyUsage=critical,keyCertSign',
                         '-keyout', key, '-out', ca)
            key.chmod(0o600)
            for request in (csr, other):
                self.run_ssl('req', '-new', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:P-256',
                             '-noenc', '-subj', '/CN=unapproved.example',
                             '-addext', 'subjectAltName=DNS:unapproved.example',
                             '-addext', 'basicConstraints=critical,CA:TRUE',
                             '-keyout', directory / (request.stem + '.key'), '-out', request)
            output = directory / 'result'
            common = ['--ca-cert', ca, '--dns-name', 'pair-lab.example']
            issuing = ['issue', *common, '--days', '1', '--ca-key', key, '--output', output]
            result = self.cli(*issuing, '--csr', csr)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual({file.name for file in output.iterdir()}, {'fullchain.pem', 'ca.pem'})
            self.assertEqual((output / 'ca.pem').read_bytes(), ca.read_bytes())
            leaf = output / 'fullchain.pem'
            original = leaf.read_bytes()
            self.assertNotEqual(self.cli(*issuing, '--csr', csr).returncode, 0)
            self.assertEqual(leaf.read_bytes(), original)
            self.assertEqual(self.cli('verify', *common, '--csr', csr, '--certificate', leaf).returncode, 0)
            self.assertNotEqual(self.cli('verify', *common, '--csr', other, '--certificate', leaf).returncode, 0)
            self.assertNotEqual(self.cli('verify', '--ca-cert', ca, '--dns-name', 'wrong.example',
                                         '--csr', csr, '--certificate', leaf).returncode, 0)
            link = directory / 'linked.csr'
            link.symlink_to(csr)
            self.assertNotEqual(self.cli('verify', *common, '--csr', link, '--certificate', leaf).returncode, 0)
            extra = directory / 'extra.csr'
            extra.write_bytes(csr.read_bytes() * 2)
            self.assertNotEqual(self.cli('verify', *common, '--csr', extra, '--certificate', leaf).returncode, 0)
            self.assertIn(b'DNS:pair-lab.example', self.run_ssl(
                'x509', '-in', leaf, '-noout', '-ext', 'subjectAltName'))
            self.assertIn(b'CA:FALSE', self.run_ssl(
                'x509', '-in', leaf, '-noout', '-ext', 'basicConstraints'))

            node = directory / 'node'
            request = ['request', '--dns-name', 'pair-lab.example', '--output', node]
            result = self.cli(*request)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(node.stat().st_mode & 0o777, 0o700)
            self.assertEqual({file.name for file in node.iterdir()}, {'key.pem', 'node.csr.pem'})
            node_key = node / 'key.pem'
            node_csr = node / 'node.csr.pem'
            self.assertEqual(node_key.stat().st_mode & 0o777, 0o600)
            public_key = self.run_ssl('pkey', '-in', node_key, '-pubout')
            self.assertEqual(public_key, self.run_ssl('req', '-in', node_csr, '-noout', '-pubkey'))
            self.assertNotEqual(self.cli(*request).returncode, 0)
            self.assertEqual(public_key, self.run_ssl('pkey', '-in', node_key, '-pubout'))
            issued = directory / 'issued-node'
            self.assertEqual(self.cli('issue', *common, '--days', '1', '--ca-key', key,
                                      '--output', issued, '--csr', node_csr).returncode, 0)
            self.assertEqual(public_key, self.run_ssl(
                'x509', '-in', issued / 'fullchain.pem', '-noout', '-pubkey'))
            verify = ['verify', *common, '--csr', node_csr,
                      '--certificate', issued / 'fullchain.pem']
            result = self.cli(*verify, '--node-key', node_key)
            self.assertEqual(result.returncode, 0, result.stderr)
            other_key = directory / 'other.key'
            other_key.chmod(0o600)
            result = self.cli(*verify, '--node-key', other_key)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('does not match the local node key', result.stderr)
            key_link = directory / 'linked.key'
            key_link.symlink_to(node_key)
            self.assertNotEqual(self.cli(*verify, '--node-key', key_link).returncode, 0)
            node_key.chmod(0o644)
            self.assertNotEqual(self.cli(*verify, '--node-key', node_key).returncode, 0)

    @staticmethod
    def run_ssl(*args):
        return subprocess.run(['openssl', *map(str, args)], capture_output=True, check=True, timeout=15).stdout

    @staticmethod
    def cli(*args):
        return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)],
                              capture_output=True, text=True, timeout=15)
