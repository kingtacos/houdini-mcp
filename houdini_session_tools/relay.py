"""Outbound HTTPS transport. This module has no Houdini or MCP dependencies."""
import json
import os
import ssl
import sys
import time
import uuid
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from .errors import BridgeError


def config_path(role):
    root = Path(__file__).resolve().parents[1]
    return Path(os.environ.get('HOUDINI_RELAY_CONFIG', root / '.runtime' / (role + '.json')))


def load_config(role):
    path = config_path(role)
    try:
        if not path.exists():
            raise RuntimeError('Missing relay configuration: ' + str(path))
        config = json.loads(path.read_text())
    except PermissionError as error:
        # F74: macOS privacy controls can withdraw Documents access from a restarted MCP host.
        raise PermissionError(
            'macOS blocked access to %s. In System Settings > Privacy & Security > Files and Folders, '
            'allow the Claude app to access the Documents folder, then restart it.' % path.parent) from error
    url = config['url'].rstrip('/')
    if not url.startswith('https://'):
        raise ValueError('Relay URL must use HTTPS')
    session = config['session']
    if not session or len(session) > 80 or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-' for c in session):
        raise ValueError('Invalid relay session name')
    if not config.get('token'):
        raise ValueError('Missing relay token')
    return config


class Relay:
    def __init__(self, config):
        self.base = config['url'].rstrip('/') + '/sessions/' + config['session'] + '/'
        self.token = config['token']
        self.context = ssl.create_default_context()
        # Houdini's macOS Python may ship without a usable default CA path.
        if sys.platform == 'darwin' and Path('/etc/ssl/cert.pem').is_file():
            self.context.load_verify_locations(cafile='/etc/ssl/cert.pem')

    def request(self, action, **body):
        data = json.dumps(body).encode()
        if len(data) > 4 * 1024 * 1024:
            raise ValueError('Relay message exceeds 4 MiB')
        request = Request(self.base + action, data=data, headers={
            'Authorization': 'Bearer ' + self.token, 'Content-Type': 'application/json',
            'User-Agent': 'Houdini-Session-Tools/0.2'})
        try:
            with urlopen(request, timeout=10, context=self.context) as response:
                value = json.loads(response.read(4 * 1024 * 1024 + 1))
        except HTTPError as error:
            try:
                value = json.loads(error.read(8192))
            except ValueError:
                raise RuntimeError('Relay HTTP error ' + str(error.code)) from error
        if not value.get('ok'):
            raise BridgeError(value.get('error', {'type': 'RelayError', 'message': 'Relay request failed'}))
        return value


def call(method, expected_instance=None, **params):
    started = time.monotonic()
    relay = Relay(load_config('studio'))
    status = relay.request('status')
    if not status['online']:
        raise RuntimeError('Studio Houdini is offline. Click Session Tools → Start Backup Relay on the workstation.')
    if expected_instance is not None and status['instance'] != expected_instance:
        raise RuntimeError('Studio connection changed. Inspect the current session before retrying.')
    request_id = uuid.uuid4().hex
    # Never retry submission: a timeout can mean the command was accepted.
    try:
        relay.request('submit', id=request_id, instance=status['instance'], method=method, params=params)
    except OSError as error:
        raise unknown('Submission outcome unknown', request_id, 'unknown') from error
    deadline = time.monotonic() + 100
    state = 'queued'
    while time.monotonic() < deadline:
        try:
            result = relay.request('result', id=request_id)
        except OSError as error:
            raise unknown('Connection lost after submission', request_id, state) from error
        state = result['status']
        if state == 'complete':
            return finished(result['response'], started)
        if state == 'expired':
            raise TimeoutError('Command expired before execution; nothing ran')
        if state == 'lost':
            raise unknown('Studio Houdini disconnected while running the command', request_id, state)
        time.sleep(0.5)
    raise unknown('Studio command still ' + state, request_id, state)


def unknown(message, request_id, state):
    error = TimeoutError(message + ' (request ' + request_id + '). Call request_status with this ID '
                         'for the outcome; do not repeat an edit.')
    error.request_id = request_id
    error.request_status = state
    return error


def finished(response, started=None):
    if not response['ok']:
        details = response['error']
        details.setdefault('timings', {}).update(response.get('timings', {}))
        raise BridgeError(details)
    from .timing import attach
    return attach(response['result'], response,
                  None if started is None else time.monotonic() - started, connection='studio')


def request_status(request_id):
    """T27: read a studio command's state from the relay without resubmitting it."""
    relay = Relay(load_config('studio'))
    try:
        result = relay.request('result', id=request_id)
    except BridgeError as error:
        return {'request_id': request_id, 'status': 'unknown', 'message': str(error)}
    value = {'request_id': request_id, 'status': result['status']}
    if result['status'] == 'complete':
        try:
            value['result'] = finished(result['response'])
        except BridgeError as error:
            value['error'] = error.details
    return value
