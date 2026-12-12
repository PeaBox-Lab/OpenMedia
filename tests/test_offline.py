import importlib.util, os, tempfile, unittest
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


if __name__ == '__main__':
    unittest.main()
