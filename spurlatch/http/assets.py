from pathlib import Path

WEB = Path(__file__).resolve().parents[2] / 'web'
ASSETS = {
    '/': ('index.html', 'text/html'), '/surface.css': ('surface.css', 'text/css'),
    '/desk.js': ('desk.js', 'text/javascript'), '/wire.js': ('wire.js', 'text/javascript'),
    '/map.js': ('map.js', 'text/javascript'),
}


def asset(path):
    if path not in ASSETS:
        return None
    name, mime = ASSETS[path]
    return mime, (WEB / name).read_bytes()
