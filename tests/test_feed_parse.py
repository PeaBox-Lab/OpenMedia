import importlib.util, os, tempfile, unittest
from pathlib import Path

# server.py resolves its data dir at import time; point it at a throwaway dir first.
os.environ['OPENMEDIA_DATA'] = tempfile.mkdtemp(prefix='openmedia-unit-')
ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('openmedia_server', ROOT / 'server.py')
server = importlib.util.module_from_spec(spec)
spec.loader.exec_module(server)


class FeedTargetTests(unittest.TestCase):
    def test_youtube_channel_id(self):
        self.assertEqual(server.parse_feed_target('YouTube', 'https://www.youtube.com/channel/UC1234567890abcdef'),
                         ('youtube-channel', 'UC1234567890abcdef', None))

    def test_youtube_handle(self):
        self.assertEqual(server.parse_feed_target('youtube', 'https://www.youtube.com/@somecreator'),
                         ('youtube-handle', '@somecreator', None))

    def test_youtube_video_is_not_a_channel(self):
        self.assertIsNone(server.parse_feed_target('YouTube', 'https://youtu.be/dQw4w9WgXcQ'))
        self.assertIsNone(server.parse_feed_target('YouTube', 'https://www.youtube.com/watch?v=dQw4w9WgXcQ'))

    def test_peertube_account_and_channel(self):
        kind, key, base = server.parse_feed_target('PeerTube', 'https://peertube.example/a/alice@example.social')
        self.assertEqual(kind, 'peertube-account'); self.assertEqual(key, 'alice@example.social'); self.assertEqual(base, 'https://peertube.example')
        kind2, key2, _ = server.parse_feed_target('peertube', 'https://peertube.example/c/my-channel')
        self.assertEqual((kind2, key2), ('peertube-channel', 'my-channel'))

    def test_archive_collection_from_display_name(self):
        self.assertEqual(server.parse_feed_target('Internet Archive', 'https://archive.org/details/movies'),
                         ('archive-collection', 'movies', None))

    def test_unsupported_and_garbage(self):
        self.assertIsNone(server.parse_feed_target('TikTok', 'https://www.tiktok.com/@someone'))
        self.assertIsNone(server.parse_feed_target('', 'not a url'))
        self.assertIsNone(server.parse_feed_target('YouTube', ''))

    def test_provider_aliases(self):
        self.assertEqual(server.canon_provider('Internet Archive'), 'archive')
        self.assertEqual(server.canon_provider('X (Twitter)'), 'x')
        self.assertEqual(server.canon_provider('Other'), '')


class PipedResultTests(unittest.TestCase):
    def test_maps_search_item(self):
        r = server.piped_result({'url': '/watch?v=abc123', 'title': 'Hi', 'duration': 61, 'thumbnail': 'https://x/y.jpg'})
        self.assertEqual(r['id'], 'YouTube:video:abc123'); self.assertEqual(r['embedUrl'], 'https://www.youtube-nocookie.com/embed/abc123?autoplay=1')

    def test_missing_id_returns_none(self):
        self.assertIsNone(server.piped_result({'title': 'no id'}))


class VaultTests(unittest.TestCase):
    def test_roundtrip_and_tamper(self):
        token = server.protect({'YOUTUBE_API_KEY': 'secret-value'})
        self.assertEqual(server.unprotect(token)['YOUTUBE_API_KEY'], 'secret-value')
        tampered = token[:-3] + ('AAA' if not token.endswith('AAA') else 'BBB')
        self.assertEqual(server.unprotect(tampered), {})


if __name__ == '__main__':
    unittest.main()
