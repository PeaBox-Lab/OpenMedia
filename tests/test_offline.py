import base64, hashlib, hmac, importlib.util, json, os, tempfile, unittest
from pathlib import Path

os.environ['OPENMEDIA_DATA'] = tempfile.mkdtemp(prefix='openmedia-offline-')
ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('openmedia_server32', ROOT / 'server.py')
server = importlib.util.module_from_spec(spec)
spec.loader.exec_module(server)


class DownloadUrlTests(unittest.TestCase):
    def test_valid_public_url(self):
        server.validate_download_url('https://www.youtube.com/watch?v=dQw4w9WgXcQ')
        server.validate_download_url('https://archive.org/download/foo/bar.mp4')

    def test_rejects_bad_urls(self):
        for bad in ('', 'not a url', 'ftp://example.com/x.mp4', 'file:///etc/passwd',
                    'http://127.0.0.1/x.mp4', 'http://192.168.1.10/x.mp4',
                    'http://169.254.169.254/latest/meta-data', 'http://[::1]/x.mp4',
                    'https://user:pass@example.com/x.mp4', 'http://localhost/x.mp4'):
            with self.assertRaises(ValueError, msg=bad):
                server.validate_download_url(bad)

    def test_args_are_list_form_no_shell(self):
        args = server.yt_dlp_args('/tmp/out/%(title)s.%(ext)s', 'https://example.com/v; rm -rf /')
        self.assertIsInstance(args, list)
        self.assertIn('--no-playlist', args); self.assertIn('--restrict-filenames', args)
        self.assertEqual(args[-1], 'https://example.com/v; rm -rf /')  # passed as one argv entry, never a shell string


class RangeTests(unittest.TestCase):
    def test_ranges(self):
        self.assertEqual(server.parse_range(None, 1000), (0, 999))
        self.assertEqual(server.parse_range('bytes=0-99', 1000), (0, 99))
        self.assertEqual(server.parse_range('bytes=950-', 1000), (950, 999))
        self.assertEqual(server.parse_range('bytes=-100', 1000), (900, 999))
        self.assertEqual(server.parse_range('bytes=0-99999', 1000), (0, 999))
        self.assertIsNone(server.parse_range('bytes=1000-2000', 1000))
        self.assertIsNone(server.parse_range('bytes=500-400', 1000))


class FramePolicyTests(unittest.TestCase):
    def test_classification(self):
        self.assertEqual(server.frame_policy({}), 'allowed')
        self.assertEqual(server.frame_policy({'x-frame-options': 'DENY'}), 'blocked')
        self.assertEqual(server.frame_policy({'x-frame-options': 'SAMEORIGIN'}), 'blocked')
        self.assertEqual(server.frame_policy({'content-security-policy': "frame-ancestors 'none'"}), 'blocked')
        self.assertEqual(server.frame_policy({'content-security-policy': 'frame-ancestors *'}), 'allowed')
        # frame-ancestors does NOT fall back to default-src (CSP spec): default-src 'self' alone does not block framing
        self.assertEqual(server.frame_policy({'content-security-policy': "default-src 'self'; script-src 'self'"}), 'allowed')
        self.assertEqual(server.frame_policy({'content-security-policy': "frame-ancestors 'self'"}), 'blocked')


class InstanceOrderTests(unittest.TestCase):
    def test_healthy_first_stable(self):
        self.assertEqual(server.order_instances(['a', 'b', 'c'], {'c'}), ['c', 'a', 'b'])
        self.assertEqual(server.order_instances(['a', 'b'], set()), ['a', 'b'])


class VaultV2Tests(unittest.TestCase):
    def test_v1_token_still_reads(self):
        key = server.vault_key(); raw = json.dumps({'K': 'v1-value'}).encode(); nonce = b'\x01' * 16
        cipher = server.xor_bytes(raw, server.stream(key, nonce, len(raw)))
        tag = hmac.new(key, nonce + cipher, hashlib.sha256).digest()
        token = base64.urlsafe_b64encode(nonce + tag + cipher).decode()
        self.assertEqual(server.unprotect(token), {'K': 'v1-value'})

    def test_v2_roundtrip_and_format(self):
        token = server.protect({'K': 'v2-value'})
        self.assertTrue(token.startswith('v2'), token[:12])
        self.assertEqual(server.unprotect(token), {'K': 'v2-value'})

    def test_hmac_fallback_without_cryptography(self):
        saved = server.AESGCM
        try:
            server.AESGCM = None
            token = server.aead_encrypt(b'k' * 32, b'fallback-data')
            self.assertTrue(token.startswith('v2hmac.'))
            self.assertEqual(server.aead_decrypt(b'k' * 32, token), b'fallback-data')
            self.assertIsNone(server.aead_decrypt(b'x' * 32, token))
        finally:
            server.AESGCM = saved
        # tokens written by the fallback stay readable after AES-GCM is available again
        self.assertEqual(server.aead_decrypt(b'k' * 32, token), b'fallback-data')


class SyncCryptoTests(unittest.TestCase):
    STATE = {'items': [{'id': 'a:1', 'name': 'Example'}], 'libraries': ['L'], 'queue': ['a:1'], 'history': [], 'preferences': {}}

    def test_roundtrip(self):
        blob = server.encrypt_sync(self.STATE, 'correct horse battery')
        self.assertEqual(server.decrypt_sync(blob, 'correct horse battery')['items'][0]['id'], 'a:1')

    def test_wrong_passphrase_rejected(self):
        blob = server.encrypt_sync(self.STATE, 'correct horse battery')
        with self.assertRaises(ValueError):
            server.decrypt_sync(blob, 'Tr0ub4dor&3')

    def test_short_passphrase_rejected(self):
        with self.assertRaises(ValueError):
            server.encrypt_sync(self.STATE, 'short')

    def test_tampered_cipher_rejected(self):
        blob = server.encrypt_sync(self.STATE, 'correct horse battery')
        c = blob['cipher']; i = len(c) // 2
        blob['cipher'] = c[:i] + ('A' if c[i] != 'A' else 'B') + c[i + 1:]
        with self.assertRaises(ValueError):
            server.decrypt_sync(blob, 'correct horse battery')

    def test_remote_url_join(self):
        self.assertEqual(server.sync_remote_url({'url': 'https://dav.example.com/sync/', 'remotePath': 'openmedia-sync.enc'}),
                         'https://dav.example.com/sync/openmedia-sync.enc')
        self.assertEqual(server.sync_remote_url({'url': 'https://dav.example.com/openmedia-sync.enc'}),
                         'https://dav.example.com/openmedia-sync.enc')


if __name__ == '__main__':
    unittest.main()
