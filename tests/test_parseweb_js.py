import json, shutil, subprocess, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which('node')


@unittest.skipUnless(NODE, 'node not available')
class ParseWebJsTests(unittest.TestCase):
    def run_cases(self, urls):
        js = (ROOT / 'app.js').read_text(encoding='utf-8')
        seg = js[js.index('function parseWeb'):js.index('function addUrl')]
        prelude = """
let mediaExt=/\\.(mp4|webm|mov|mp3|wav|ogg|flac|jpg|jpeg|png|gif|webp|svg)$/i;
function normalize(x){return {id:x.id||'uuid',name:x.title||x.name||'Untitled',type:x.type||'video',url:x.url||'',embed:x.embedUrl||x.embed||'',resolveUrl:x.resolveUrl||'',source:x.provider||x.source||'Local file',sourceUrl:x.sourceUrl||x.url||''}}
let location={hostname:'127.0.0.1'};
"""
        calls = ''.join(f"console.log(JSON.stringify(parseWeb({json.dumps(u)})));\n" for u in urls)
        with tempfile.NamedTemporaryFile('w', suffix='.js', delete=False, encoding='utf-8') as f:
            f.write(prelude + seg + calls); path = f.name
        r = subprocess.run([NODE, path], capture_output=True, text=True, timeout=20)
        self.assertEqual(r.returncode, 0, r.stderr)
        return [json.loads(l) for l in r.stdout.splitlines() if l.strip()]

    def test_provider_parsing(self):
        out = self.run_cases([
            'https://www.youtube.com/watch?v=abc123',
            'https://youtu.be/xyz789',
            'https://www.youtube.com/',
            'https://rumble.com/v1a2b3-some-title.html',
            'https://media.ccc.de/v/2026-9-a-talk',
            'https://www.reddit.com/r/videos/comments/q1/title/',
            'https://x.com/someone/status/123456',
            'https://www.instagram.com/reel/ABC123xyz/',
            'https://www.twitch.tv/somechannel',
            'https://example.com/a-page',
            'https://example.com/movie.mp4',
        ])
        yt, short, empty, rumble, ccc, reddit, x, ig, twitch, unknown, direct = out
        self.assertIn('youtube-nocookie.com/embed/abc123', yt['embed'])
        self.assertIn('embed/xyz789', short['embed'])
        self.assertIsNone(empty)
        self.assertEqual(rumble['id'], 'Rumble:video:v1a2b3')
        self.assertEqual(rumble['embed'], 'https://rumble.com/embed/v1a2b3/')
        self.assertEqual(ccc['embed'], '')
        self.assertEqual(ccc['resolveUrl'], 'https://media.ccc.de/v/2026-9-a-talk')
        self.assertEqual(reddit['embed'], 'widget:reddit')
        self.assertEqual(x['embed'], 'widget:twitter')
        self.assertEqual(ig['embed'], 'https://www.instagram.com/reel/ABC123xyz/embed/')
        self.assertIn('channel=somechannel', twitch['embed'])
        self.assertIn('parent=127.0.0.1', twitch['embed'])
        self.assertIsNone(unknown)
        self.assertEqual(direct['url'], 'https://example.com/movie.mp4')
        self.assertEqual(direct['source'], 'Direct URL')


if __name__ == '__main__':
    unittest.main()
