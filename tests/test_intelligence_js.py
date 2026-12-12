import json, shutil, subprocess, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which('node')


def extract(js, start_marker, end_marker):
    a = js.index(start_marker)
    b = js.index(end_marker, a) if end_marker else len(js)
    return js[a:b]


@unittest.skipUnless(NODE, 'node not available')
class IntelligenceJsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.js = (ROOT / 'app.js').read_text(encoding='utf-8')

    def run_js(self, code):
        with tempfile.NamedTemporaryFile('w', suffix='.js', delete=False, encoding='utf-8') as f:
            f.write(code); path = f.name
        r = subprocess.run([NODE, path], capture_output=True, text=True, timeout=20)
        self.assertEqual(r.returncode, 0, r.stderr)
        return [json.loads(l) for l in r.stdout.splitlines() if l.strip()]

    def test_text_tokens_filters_stopwords_and_short_words(self):
        code = extract(self.js, 'const STOPWORDS', 'function weeklyDigestLines')
        code += "\nconsole.log(JSON.stringify([...textTokens('The Python Video: a guide to AST parsing!')]));"
        out = self.run_js(code)[0]
        self.assertEqual(sorted(out), ['ast', 'guide', 'parsing', 'python'])

    def test_weekly_digest_lines(self):
        seg = extract(self.js, 'function weeklyDigestLines', 'const _origCompute34')
        now = 1797000000000
        code = f"""
let items=[{{id:'1',name:'Alpha',source:'YouTube',watchLater:true,rating:5,feedAddedAt:{now}}},{{id:'2',name:'Beta',source:'Vimeo',watchLater:false,rating:0,feedAddedAt:0}}];
let history=[{{id:'1',playedAt:{now}}}];
let progress={{'2':{{position:50,duration:100}}}};
let inboxReadAt=0;
{seg}
console.log(JSON.stringify(weeklyDigestLines()));
"""
        lines = self.run_js(code)[0]
        self.assertTrue(any('watched 1 item' in l and 'YouTube' in l for l in lines), lines)
        self.assertTrue(any('1 new episode' in l for l in lines), lines)
        self.assertTrue(any('Alpha' in l for l in lines), lines)
        self.assertTrue(any('still in progress' in l for l in lines), lines)


if __name__ == '__main__':
    unittest.main()
