"""Register Houdini Session Tools with the Claude desktop app.

Adds one `houdini_session` server to claude_desktop_config.json. Its tools take
connection='local' or 'studio', so the older separate `houdini_studio` entry is removed.
Other servers and settings are preserved and the previous file is backed up. Restart the
Claude desktop app afterwards. Run scripts/setup.py first so the .venv exists.

    python scripts/register_claude_desktop.py [--dry-run] [--config PATH]
"""
import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def default_config():
    if sys.platform == 'darwin':
        base = Path.home() / 'Library' / 'Application Support'
    elif sys.platform == 'win32':
        base = Path(os.environ.get('APPDATA', Path.home() / 'AppData' / 'Roaming'))
    else:
        base = Path(os.environ.get('XDG_CONFIG_HOME', Path.home() / '.config'))
    return base / 'Claude' / 'claude_desktop_config.json'


def interpreter():
    python = ROOT / '.venv' / ('Scripts/python.exe' if sys.platform == 'win32' else 'bin/python')
    if not (python.exists() or python.is_symlink()):
        raise SystemExit('Missing %s; run scripts/setup.py first.' % python)
    return str(python)


RETIRED = ('houdini_studio',)  # replaced by the connection parameter on every tool


def entries():
    python, server = interpreter(), str(ROOT / 'scripts' / 'run_server.py')
    return {'houdini_session': {'command': python, 'args': [server]}}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--studio', action='store_true', help=argparse.SUPPRESS)  # accepted; no longer needed
    parser.add_argument('--dry-run', action='store_true', help='print the result without writing')
    parser.add_argument('--config', type=Path, default=default_config(), help='config file path')
    options = parser.parse_args()

    config = options.config
    data = {}
    if config.exists() and config.read_text().strip():
        data = json.loads(config.read_text())
    servers = entries()
    registered = data.setdefault('mcpServers', {})
    removed = [name for name in RETIRED if registered.pop(name, None) is not None]
    registered.update(servers)
    if options.dry_run:
        print(json.dumps({'mcpServers': servers}, indent=2))
        return
    config.parent.mkdir(parents=True, exist_ok=True)
    if config.exists():
        backup = config.with_name(config.name + '.bak-' + time.strftime('%Y%m%d-%H%M%S'))
        shutil.copy2(config, backup)
        print('Backed up previous config to', backup)
    config.write_text(json.dumps(data, indent=2) + '\n')
    print('Registered %s in %s' % (', '.join(servers), config))
    if removed:
        print('Removed the retired %s entry; studio is now connection="studio" on each tool.' % ', '.join(removed))
    print('Restart the Claude desktop app to load them.')


if __name__ == '__main__':
    main()
