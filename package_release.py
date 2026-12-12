#!/usr/bin/env python3
"""Build a distributable OpenMedia zip (app files only — never runtime data).

Usage: python package_release.py [output.zip]
Default output: dist/openmedia-lite-<VERSION>.zip (version read from server.py).
"""
import pathlib, re, sys, zipfile

ROOT = pathlib.Path(__file__).resolve().parent
FILES = [
    'server.py', 'app.js', 'index.html', 'styles.css', 'sw.js',
    'manifest.webmanifest', 'README.md', 'run_windows.bat', 'run_mac_linux.sh',
    'docs/ROADMAP.md', 'docs/MARKET-AUDIT.md',
    'icons/icon-192.png', 'icons/icon-512.png', 'data/.gitkeep',
]


def app_version():
    text = (ROOT / 'server.py').read_text(encoding='utf-8')
    m = re.search(r"^VERSION='([^']+)'", text, re.M)
    if not m:
        raise RuntimeError('VERSION not found in server.py')
    return m.group(1)


def build(out=None):
    out = pathlib.Path(out) if out else ROOT / 'dist' / f'openmedia-lite-{app_version()}.zip'
    out.parent.mkdir(parents=True, exist_ok=True)
    entries = []
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as z:
        for name in FILES:
            p = ROOT / name
            if p.is_file():
                z.write(p, f'openmedia/{name}')
                entries.append(f'openmedia/{name}')
    return out, entries


if __name__ == '__main__':
    path, entries = build(sys.argv[1] if len(sys.argv) > 1 else None)
    print(f'{path} ({len(entries)} files)')
    for e in entries:
        print(' ', e)
