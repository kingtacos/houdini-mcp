"""Bounded localhost status/start, without UI automation or studio reconnection."""
import json
import socket
import subprocess
import sys
import time
from pathlib import Path


def request(file, method, timeout=2):
    if not file.exists():
        return {'status': 'offline', 'reason': 'No local recovery record; run scripts/install_shelf.py once in Houdini 21'}
    try:
        session = json.loads(file.read_text())
        if session.get('host') != '127.0.0.1':
            raise ValueError('Recovery must use localhost')
        with socket.create_connection(('127.0.0.1', session['port']), timeout=timeout) as connection:
            connection.sendall((json.dumps({'token': session['token'], 'method': method, 'params': {}})+'\n').encode())
            with connection.makefile('rb') as stream:
                response = json.loads(stream.readline(65536))
        if not response['ok']:
            return {'status': 'error', 'error': response['error']}
        return response['result']
    except PermissionError:
        return {'status': 'permission_denied', 'reason': 'OS or sandbox denied localhost access; Houdini may be running'}
    except (socket.timeout, TimeoutError):
        return {'status': 'busy', 'reason': 'Houdini did not respond within the bounded wait'}
    except (ConnectionError, OSError):
        return {'status': 'offline', 'reason': 'Houdini recovery endpoint is unavailable'}
    except (ValueError, KeyError, TypeError) as error:
        return {'status': 'invalid_configuration', 'reason': str(error)}


def status():
    root = Path(__file__).resolve().parents[1]
    return request(root / '.runtime/bootstrap.json', 'status')


def start(launch=False, wait_seconds=10):
    if not 0 <= wait_seconds <= 20:
        raise ValueError('wait_seconds must be between 0 and 20')
    root = Path(__file__).resolve().parents[1]
    file = root / '.runtime/bootstrap.json'
    result = request(file, 'start_local')
    if result['status'] != 'offline' or not launch:
        return result
    config = root / '.runtime/local_startup.json'
    if sys.platform != 'darwin' or not config.exists():
        return {'status': 'not_installed', 'reason': 'Install Session Tools (scripts/install_shelf.py) in local Houdini 21 first'}
    app = json.loads(config.read_text()).get('app')
    if not app or not Path(app).is_dir():
        return {'status': 'invalid_configuration', 'reason': 'Installed Houdini 21 app path no longer exists'}
    subprocess.run(['open', '-g', '-a', app], check=True, timeout=5)
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        result = request(file, 'start_local', timeout=min(2, max(.1, deadline-time.monotonic())))
        if result['status'] != 'offline':
            return result
        time.sleep(.25)
    return {'status': 'launching', 'reason': 'Houdini is opening; check status before retrying'}
