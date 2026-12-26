"""Mac GUI recovery endpoint. Starts only the local bridge, never the studio agent.
On the Mac the local connection also starts by itself once Houdini's UI runs
(artist decision 2026-10-12: no Start Local Connection button)."""
import json
import os
import queue
import secrets
import sys
import threading
import time
from pathlib import Path

_controller = None


class Controller:
    def __init__(self, hou, root):
        from .bridge import LocalServer, RequestHandler
        self.hou, self.root = hou, Path(root).resolve()
        self.jobs = queue.Queue(maxsize=8)
        self.token = secrets.token_urlsafe(32)
        self.server = LocalServer(('127.0.0.1', 0), RequestHandler)
        self.server.bridge = self
        self.callback = self.process_jobs
        self.file = self.root / '.runtime/bootstrap.json'
        self.file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        info = {'host': '127.0.0.1', 'port': self.server.server_address[1],
                'token': self.token, 'pid': os.getpid()}
        temporary = self.file.with_suffix('.tmp')
        fd = os.open(str(temporary), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w') as stream:
            json.dump(info, stream)
        temporary.replace(self.file)
        self.autostart = True
        hou.ui.addEventLoopCallback(self.callback)
        threading.Thread(target=self.server.serve_forever, daemon=True, name='Local Houdini recovery').start()

    def process_jobs(self):
        from . import bridge
        from .errors import error_details
        if self.autostart:
            # First event-loop pass: the UI is up, so the local connection can start.
            self.autostart = False
            if bridge._bridge is None:
                try:
                    info = bridge.start(self.root)
                    self.hou.ui.setStatusMessage('Local connection ready: Houdini ' + info['houdini'] + '.')
                except Exception as error:
                    print('Session Tools local connection did not start:', error)
        for _ in range(2):
            try:
                job = self.jobs.get_nowait()
            except queue.Empty:
                return
            try:
                if job.cancelled or time.monotonic() > job.deadline:
                    raise TimeoutError('Recovery request expired before execution')
                method = job.request['method']
                if method == 'start_local':
                    bridge.start(self.root)
                elif method != 'status':
                    raise ValueError('Recovery endpoint supports status and start_local only')
                job.response = {'ok': True, 'result': {
                    'status': 'running' if bridge._bridge else 'stopped',
                    'houdini': self.hou.applicationVersionString(), 'pid': os.getpid()}}
            except Exception as error:
                job.response = {'ok': False, 'error': error_details(error)}
            finally:
                job.done.set()


def ensure(root):
    import hou
    global _controller
    if sys.platform != 'darwin' or not hou.isUIAvailable():
        return False  # Studio startup remains explicit.
    if hou.applicationVersion()[0] != 21:
        raise RuntimeError('Local recovery requires Houdini 21')
    if _controller is None:
        _controller = Controller(hou, root)
    return True


def install(root):
    """Preserve pythonrc.py; add one marked, idempotent Mac-only startup hook."""
    import hou
    if sys.platform != 'darwin':
        return {'installed': False, 'reason': 'Local recovery is Mac only'}
    root = Path(root).resolve()
    prefs = Path(hou.expandString('$HOUDINI_USER_PREF_DIR'))
    hook = prefs / 'scripts/python/pythonrc.py'
    begin, end = '# BEGIN HOUDINI SESSION TOOLS LOCAL RECOVERY', '# END HOUDINI SESSION TOOLS LOCAL RECOVERY'
    source = hook.read_text() if hook.exists() else ''
    if begin in source:
        first = source.index(begin)
        last = source.index(end, first) + len(end)
        source = source[:first] + source[last:]
    block = f'''{begin}
try:
    import sys
    if {str(root)!r} not in sys.path:
        sys.path.insert(0, {str(root)!r})
    from houdini_session_tools import self_update
    print(self_update.message(self_update.pull({str(root)!r})) or "Session Tools checkout is current")
    from houdini_session_tools.bootstrap import ensure
    ensure({str(root)!r})
except Exception as error:
    print("Session Tools local recovery unavailable:", error)
{end}
'''
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(source.rstrip() + '\n\n' + block)
    houdini_bin = Path(hou.expandString('$HFS')) / 'bin'
    bundle = next((parent for parent in houdini_bin.parents if parent.name.startswith('Houdini21.')), None)
    apps = sorted(bundle.glob('Houdini FX 21*.app')) if bundle else []
    config = {'hook': str(hook), 'root': str(root), 'app': str(apps[0]) if apps else None}
    directory = root / '.runtime'
    directory.mkdir(parents=True, exist_ok=True)
    (directory / 'local_startup.json').write_text(json.dumps(config))
    ensure(root)
    return {'installed': True, 'hook': str(hook), 'launch_available': bool(apps)}
