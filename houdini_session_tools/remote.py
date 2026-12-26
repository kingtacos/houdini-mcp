"""Studio polling thread; HOM runs only through the existing UI-thread job queue."""
import base64
import json
import threading
import time
import uuid
from pathlib import Path
from .relay import Relay, load_config, config_path
from .bridge import Job
from .errors import error_details

_agent = None


class RemoteAgent:
    def __init__(self, bridge, config):
        self.bridge = bridge
        self.bridge.operations.is_studio = True
        self.relay = Relay(config)
        self.instance = uuid.uuid4().hex
        self.stopped = threading.Event()
        self.job = None
        self.status = 'Connecting'
        self.started_at = self.last_command_at = time.monotonic()
        self.idle_seconds = float(config.get('idle_timeout_minutes', 360)) * 60
        self.maximum_seconds = float(config.get('max_session_hours', 6)) * 3600
        if not 60 <= self.idle_seconds <= 12 * 3600 or not 3600 <= self.maximum_seconds <= 24 * 3600:
            raise ValueError('Idle timeout must be 1–720 minutes; maximum session must be 1–24 hours')
        self.thread = threading.Thread(target=self.run, daemon=True)

    def stop(self):
        self.stopped.set()
        if self.job is not None:
            self.job.cancelled = True
        self.status = 'Stopped'

    def run(self):
        registered = False
        pending_result = None
        try:
            while not self.stopped.is_set():
                if time.monotonic() - self.last_command_at >= self.idle_seconds or \
                   time.monotonic() - self.started_at >= self.maximum_seconds:
                    self.status = 'Disconnected automatically: session timeout. Click Session Tools → Start Backup Relay to reconnect.'
                    self.stopped.set()
                    break
                try:
                    if not registered:
                        self.relay.request('start', instance=self.instance)
                        registered = True
                    if pending_result is not None:
                        self.relay.request('complete', instance=self.instance, **pending_result)
                        pending_result = None
                    packet = self.relay.request('poll', instance=self.instance)
                    self.status = 'Connected'
                    command = packet['job']
                    if command:
                        self.last_command_at = time.monotonic()
                        from .capture_policy import CAPTURES, RELAY_REFUSAL
                        if command['method'] in CAPTURES:
                            pending_result = {'id': command['id'], 'response': {'ok': False,
                                'error': {'type': 'PermissionError', 'message': RELAY_REFUSAL}}}
                            continue
                        from . import extensions
                        forwarder = extensions.forwarder_for(command['method'])
                        if forwarder is not None:
                            response = forwarder(
                                getattr(self.bridge, 'root', None),
                                command['method'],
                                command.get('params') or {},
                                request_id=command['id'],
                                reply_mode='limited',
                                route='relay',
                            )
                            self.last_command_at = time.monotonic()
                            pending_result = {'id': command['id'], 'response': response}
                            continue
                        self.job = Job(command)
                        self.job.deadline = time.monotonic() + max(0, command['remaining_ms'] / 1000)
                        if self.stopped.is_set():
                            break
                        try:
                            self.bridge.jobs.put_nowait(self.job)
                            # A queued job expires on Stop; a running one finishes on the UI thread.
                            # Either way wait for its outcome and report it, so the relay never
                            # leaves the command claimed with no result.
                            while not self.job.done.wait(0.2):
                                if self.stopped.is_set():
                                    self.job.cancelled = True
                            response = self.job.response
                            self.last_command_at = time.monotonic()
                        except Exception as error:
                            response = {'ok': False, 'error': error_details(error, command['method'])}
                        finally:
                            self.job = None
                        pending_result = {'id': command['id'], 'response': response}
                        if self.stopped.is_set():
                            break
                        continue
                    self.stopped.wait(1)
                except Exception as error:
                    self.status = type(error).__name__ + ': ' + str(error)
                    # Lost result acknowledgements are safe to retry. Claimed commands are never re-run.
                    self.stopped.wait(3)
        finally:
            if registered:
                try:
                    if pending_result is not None:
                        self.relay.request('complete', instance=self.instance, **pending_result)
                except Exception:
                    pass
                try:
                    self.relay.request('stop', instance=self.instance)
                except Exception:
                    pass


def start(root):
    from . import bridge
    global _agent
    if _agent is not None and _agent.thread.is_alive():
        if _agent.stopped.is_set():
            raise RuntimeError('Remote Session is stopping; try again in a moment')
        return _agent.status
    config = load_config('agent')
    bridge.start(root)
    _agent = RemoteAgent(bridge._bridge, config)
    _agent.thread.start()
    return 'Connecting to studio relay'


def stop():
    if _agent is not None:
        _agent.stop()


def configure():
    import hou
    path = config_path('agent')
    defaults = json.loads(path.read_text()) if path.exists() else {'url': '', 'session': 'studio', 'token': ''}
    index, values = hou.ui.readMultiInput('Studio relay configuration', ('HTTPS Relay URL', 'Session', 'Agent Token'),
                                        initial_contents=tuple(defaults[key] for key in ('url', 'session', 'token')),
                                        buttons=('Save', 'Cancel'), close_choice=1)
    if index != 0:
        return
    config = dict(zip(('url', 'session', 'token'), values))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(config, indent=2))
    path.chmod(0o600)
    load_config('agent')
    hou.ui.setStatusMessage('Studio connection configured. Click Session Tools → Start Backup Relay.')
