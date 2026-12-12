import base64, hashlib, hmac, importlib.util, json, os, pathlib, tempfile, unittest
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


class MergeStateTests(unittest.TestCase):
    def test_union_remote_wins(self):
        local = {'items': [{'id': '1', 'name': 'local1'}, {'id': '2', 'name': 'local2'}], 'libraries': ['A', 'B'],
                 'progress': {'1': {'position': 9, 'duration': 10, 'updated': 2}}, 'queue': ['2'], 'history': [{'id': '2', 'playedAt': 5}],
                 'preferences': {'subscriptions': [{'url': 'https://x', 'name': 'old'}], 'playlists': [{'id': 'p', 'name': 'PL', 'items': ['1']}]}}
        remote = {'items': [{'id': '1', 'name': 'remote1'}, {'id': '3', 'name': 'remote3'}], 'libraries': ['B', 'C'],
                  'progress': {'1': {'position': 1, 'duration': 10, 'updated': 1}}, 'queue': ['3'], 'history': [{'id': '2', 'playedAt': 9}],
                  'preferences': {'subscriptions': [{'url': 'https://x', 'name': 'new'}, {'url': 'https://y', 'name': 'why'}], 'playlists': [{'id': 'p2', 'name': 'PL', 'items': ['3']}]}}
        m = server.merge_state(local, remote)
        names = {i['id']: i['name'] for i in m['items']}
        self.assertEqual(names, {'1': 'remote1', '2': 'local2', '3': 'remote3'})
        self.assertEqual(m['libraries'], ['B', 'C', 'A'])
        self.assertEqual(m['progress']['1']['position'], 9)  # newer local progress kept
        self.assertEqual(m['queue'], ['3', '2'])
        self.assertEqual(m['history'][0]['playedAt'], 9)
        subs = {s['url']: s['name'] for s in m['preferences']['subscriptions']}
        self.assertEqual(subs, {'https://x': 'new', 'https://y': 'why'})
        self.assertEqual(m['preferences']['playlists'][0]['items'], ['1', '3'])


class S3AuthTests(unittest.TestCase):
    def test_deterministic_sigv4_shape(self):
        from datetime import datetime, timezone
        now = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
        a = server.s3_auth_headers('PUT', 'https://bucket.s3.example.com/key.enc', 'AKIDEXAMPLE', 'secretkey', 'eu-west-1', b'data', now)
        b = server.s3_auth_headers('PUT', 'https://bucket.s3.example.com/key.enc', 'AKIDEXAMPLE', 'secretkey', 'eu-west-1', b'data', now)
        self.assertEqual(a, b)
        self.assertTrue(a['Authorization'].startswith('AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/20260102/eu-west-1/s3/aws4_request'), a['Authorization'])
        self.assertIn('SignedHeaders=host;x-amz-content-sha256;x-amz-date', a['Authorization'])
        other = server.s3_auth_headers('PUT', 'https://bucket.s3.example.com/key.enc', 'AKIDEXAMPLE', 'secretkey', 'eu-west-1', b'other', now)
        self.assertNotEqual(a['Authorization'], other['Authorization'])


class SharesAndRotateTests(unittest.TestCase):
    def test_share_lifecycle_cleans_blob_items(self):
        made = server.create_share('My share', [{'id': 'S:1', 'name': 'One'}, {'id': 'S:2', 'name': 'Blob', 'url': 'blob:http://x'}, {'bad': 1}])
        self.assertEqual(made['count'], 1)
        payload = server.get_share(made['token'])
        self.assertEqual(payload['items'][0]['id'], 'S:1')
        self.assertIn(made['token'], [s['token'] for s in server.list_shares()])
        self.assertTrue(server.delete_share(made['token']))
        self.assertIsNone(server.get_share(made['token']))

    def test_rotate_preserves_secrets(self):
        server.write_secrets({'ROTATE_TEST_KEY': 'keep-me'})
        before = server.KEY.read_bytes()
        result = server.rotate_vault_key()
        self.assertTrue(result['rotated'])
        self.assertNotEqual(server.KEY.read_bytes(), before)
        self.assertEqual(server.read_secrets().get('ROTATE_TEST_KEY'), 'keep-me')


class SchemaAndPackagerTests(unittest.TestCase):
    def test_schema_version_and_indexes(self):
        with server.db_conn() as con:
            version = con.execute('PRAGMA user_version').fetchone()[0]
            indexes = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        self.assertEqual(version, server.SCHEMA_VERSION)
        self.assertTrue({'idx_items_updated', 'idx_items_library', 'idx_downloads_created', 'idx_cache_created'} <= indexes, indexes)

    def test_release_packager_excludes_runtime_data(self):
        import importlib.util as iu, zipfile
        spec = iu.spec_from_file_location('package_release', ROOT / 'package_release.py')
        mod = iu.module_from_spec(spec); spec.loader.exec_module(mod)
        out = pathlib.Path(tempfile.mkdtemp()) / 'release.zip'
        path, entries = mod.build(out)
        self.assertTrue(path.is_file())
        self.assertTrue(entries)
        self.assertIn('openmedia/server.py', entries)
        self.assertFalse(any(e.endswith(('.db', '.db-wal', '.db-shm')) or '.vault-key' in e or 'provider-secrets' in e for e in entries), entries)
        with zipfile.ZipFile(path) as z:
            self.assertEqual(sorted(z.namelist()), sorted(entries))


if __name__ == '__main__':
    unittest.main()
