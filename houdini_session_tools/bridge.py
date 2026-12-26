"""Authenticated local requests, dispatched by Houdini's UI event loop."""
import json
import os
import queue
import secrets
import socketserver
import threading
import time
import uuid
from collections import OrderedDict
from pathlib import Path
from .errors import error_details

MAX_MESSAGE = 2 * 1024 * 1024
REQUEST_WAIT_SECONDS = 90
RESULT_RETENTION_SECONDS = 3600
RESULT_LIMIT = 200
_bridge = None


class Job:
    def __init__(self, request):
        self.request = request
        # T27: every request has an ID so a caller that timed out can recover the outcome.
        self.id = str(request.get('id') or uuid.uuid4().hex)
        self.done = threading.Event()
        # Deadline to START executing. Once running, an operation always completes.
        self.deadline = time.monotonic() + REQUEST_WAIT_SECONDS
        self.cancelled = False
        self.response = None
        self.status = 'queued'
        self.queued_at = time.monotonic()
        self.finished_at = None
        self.reply = 'limited'          # T51: 'packed' for PCoIP commands that read packed replies
        self.route = None               # T52: 'pcoip' for commands from the PCoIP agent

    def finish(self, response, status='complete'):
        self.response = response
        self.status = status
        self.finished_at = time.monotonic()
        self.done.set()


class RequestHandler(socketserver.StreamRequestHandler):
    def handle(self):
        self.connection.settimeout(100)
        try:
            raw = self.rfile.readline(MAX_MESSAGE + 1)
            if len(raw) > MAX_MESSAGE or not raw.endswith(b"\n"):
                raise ValueError("Request exceeds limit or is incomplete")
            request = json.loads(raw)
            bridge = self.server.bridge
            if not secrets.compare_digest(str(request.get("token", "")), bridge.token):
                raise PermissionError("Invalid session token")
            if request.get("method") == "request_status" and hasattr(bridge, "request_status"):
                # Answered on this socket thread, so it works while Houdini is busy.
                response = {"ok": True, "result": bridge.request_status(**request.get("params", {}))}
            elif (off_thread := __import__('houdini_session_tools.extensions', fromlist=['off_thread_handler']).off_thread_handler(request.get("method"))) is not None:
                response = {"ok": True, "result": off_thread(**request.get("params", {}))}
            else:
                job = Job(request)
                if hasattr(bridge, "remember"):
                    bridge.remember(job)
                bridge.jobs.put_nowait(job)
                if not job.done.wait(REQUEST_WAIT_SECONDS):
                    job.cancelled = True
                    error = TimeoutError(
                        "Houdini is still busy with request %s (%s). It will not start if it has not "
                        "started; if it is running it will finish. Call request_status with this ID "
                        "for the outcome; do not repeat an edit." % (job.id, job.status))
                    error.request_id = job.id
                    error.request_status = job.status
                    raise error
                response = job.response
        except Exception as error:
            response = {"ok": False, "error": error_details(error)}
        try:
            started = time.monotonic()
            payload = json.dumps(response, default=str).encode()
            # Append the measured duration without serializing a large response twice.
            seconds = round(time.monotonic() - started, 6)
            payload = payload[:-1] + b',"serialization_seconds":' + str(seconds).encode() + b'}\n'
            self.wfile.write(payload)
        except (OSError, TimeoutError):
            pass


class LocalServer(socketserver.ThreadingTCPServer):
    daemon_threads = True


class Bridge:
    def __init__(self, hou, root):
        from .operations import Operations
        self.hou = hou
        self.operations = Operations(hou, root)
        self.jobs = queue.Queue(maxsize=32)
        self.results = OrderedDict()
        self.results_lock = threading.Lock()
        self.token = secrets.token_urlsafe(32)
        self.root = Path(root).resolve()
        self.session_file = self.root / ".runtime/session.json"
        self.server = LocalServer(("127.0.0.1", 0), RequestHandler)
        self.server.bridge = self
        self.deferred_save = None
        self.deferred_capture = None
        self.processing = False
        self.indicator = None
        self.callback = self.process_jobs
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def start(self):
        self.publish_session()
        self.hou.ui.addEventLoopCallback(self.callback)
        self.thread.start()
        if self.hou.isUIAvailable():
            from .connection_indicator import ConnectionIndicator
            self.indicator = ConnectionIndicator(self)

    def publish_session(self):
        self.session_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.info = {"host": "127.0.0.1", "port": self.server.server_address[1],
                     "token": self.token, "pid": os.getpid(), "houdini": self.hou.applicationVersionString()}
        temporary = self.session_file.with_name(f"session-{os.getpid()}.tmp")
        fd = os.open(str(temporary), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as stream:
            json.dump(self.info, stream)
        temporary.replace(self.session_file)

    def remember(self, job):
        """Keep recent local requests so request_status can report them after a client timeout."""
        with self.results_lock:
            now = time.monotonic()
            for key in list(self.results):
                old = self.results[key]
                if len(self.results) > RESULT_LIMIT or (
                        old.finished_at is not None and now - old.finished_at > RESULT_RETENTION_SECONDS):
                    del self.results[key]
            self.results[job.id] = job

    def request_status(self, request_id):
        with self.results_lock:
            job = self.results.get(str(request_id))
        if job is None:
            return {"request_id": request_id, "status": "unknown",
                    "message": "No record of this request (bridge restarted or result older than an hour). Inspect the scene."}
        status = job.status
        if status == 'queued' and job.cancelled:
            status = 'expired'
        value = {"request_id": job.id, "method": job.request.get("method"), "status": status,
                 "age_seconds": round(time.monotonic() - job.queued_at, 3)}
        if job.done.is_set():
            value["response"] = job.response
        return value

    def execute_job(self, job):
        if job.cancelled or time.monotonic() > job.deadline:
            job.finish({"ok": False, "error": {"type": "TimeoutError", "message": "Request expired before execution; nothing ran"}}, 'expired')
            return
        execution_started = time.monotonic()
        job.status = 'running'
        # T51: a PCoIP command that reads packed replies gets them whole (packed.py).
        self.operations.reply_mode = getattr(job, 'reply', 'limited')
        self.operations.route = getattr(job, 'route', None)
        try:
            result = self.operations.dispatch(job.request["method"], job.request.get("params", {}))
            response = {"ok": True, "result": result}
        except Exception as error:
            response = {"ok": False, "error": error_details(error, job.request.get("method"))}
        finally:
            self.operations.reply_mode, self.operations.route = 'limited', None
        response['timings'] = {'queue_seconds': round(execution_started - job.queued_at, 6),
            'execution_seconds': round(time.monotonic() - execution_started, 6)}
        try:
            # F59: name the scene that answered, so clients with several connections can tell.
            response['scene'] = self.operations.hou.hipFile.basename()
        except Exception:
            pass
        job.finish(response)

    def _job_mode(self, job):
        """A job's reply mode and route on operations (None: back to the defaults)."""
        self.operations.reply_mode = getattr(job, 'reply', 'limited') if job else 'limited'
        self.operations.route = getattr(job, 'route', None) if job else None

    def process_jobs(self):
        # UI waits may pump callbacks. Do not dispatch another command while the
        # current operation has temporarily changed the artist's view or flags.
        if self.processing:
            return
        self.processing = True
        try:
            self._process_jobs()
        finally:
            self.processing = False

    def _process_jobs(self):
        if self.deferred_capture is not None:
            job, steps, started = self.deferred_capture
            if time.monotonic() - started < .25:
                return
            try:
                if job.cancelled or time.monotonic() > job.deadline:
                    steps.close()
                    raise TimeoutError('Node graph capture expired; artist view restored')
                try:
                    self._job_mode(job)
                    next(steps)
                    raise RuntimeError('Unexpected extra node graph capture stage')
                except StopIteration as completed:
                    from .capture_policy import attach_image
                    response = {'ok': True, 'result': attach_image(self.operations, completed.value)}
                finally:
                    self._job_mode(None)
            except Exception as error:
                steps.close()
                response = {'ok': False, 'error': error_details(error, 'capture_nodegraph')}
            response['timings'] = {'queue_seconds': round(started - job.queued_at, 6),
                'execution_seconds': round(time.monotonic() - started, 6)}
            self.deferred_capture = None
            job.finish(response)
            return
        # All HOM operations stay on the UI thread. An isolated native save gets
        # a fresh event callback; later requests cannot race it or alter its scene.
        if self.deferred_save is not None:
            return
        for _ in range(4):
            try:
                job = self.jobs.get_nowait()
            except queue.Empty:
                return
            if job.request['method'] == 'capture_nodegraph':
                from .nodegraph_capture import capture_steps
                started = time.monotonic()
                steps = capture_steps(self.operations, **job.request.get('params', {}))
                try:
                    if job.cancelled or started > job.deadline:
                        raise TimeoutError('Capture expired before preparation')
                    job.status = 'running'
                    self._job_mode(job)          # T52: the policy check runs in this first stage
                    next(steps)
                    self.deferred_capture = (job, steps, started)
                except Exception as error:
                    steps.close()
                    job.finish({'ok': False, 'error': error_details(error, 'capture_nodegraph')})
                finally:
                    self._job_mode(None)
                return
            if job.request['method'] in ('save_scene', 'open_scene', 'save_scene_version') and not job.cancelled:
                def save_callback(job=job):
                    self.hou.ui.removeEventLoopCallback(save_callback)
                    try:
                        self.execute_job(job)
                    finally:
                        self.deferred_save = None
                self.deferred_save = (job, save_callback)
                try:
                    self.hou.ui.addEventLoopCallback(save_callback)
                except Exception as error:
                    self.deferred_save = None
                    job.finish({'ok':False, 'error':error_details(error, job.request['method'])})
                return
            self.execute_job(job)

    def stop(self):
        if self.indicator is not None:
            self.indicator.stop()
            self.indicator = None
        from .remote import stop as stop_remote
        stop_remote()
        from .pcoip_agent import stop as stop_pcoip
        stop_pcoip()
        if self.deferred_capture is not None:
            job, steps, _ = self.deferred_capture
            steps.close()
            job.finish({'ok': False, 'error': {'type': 'ConnectionError',
                'message': 'Bridge stopped before capture; artist view restored'}}, 'stopped')
            self.deferred_capture = None
        if self.deferred_save is not None:
            job, callback = self.deferred_save
            self.hou.ui.removeEventLoopCallback(callback)
            job.finish({"ok":False, "error":{"type":"ConnectionError", "message":"Bridge stopped before save"}}, 'stopped')
            self.deferred_save = None
        self.hou.ui.removeEventLoopCallback(self.callback)
        self.server.shutdown()
        self.server.server_close()
        while not self.jobs.empty():
            job = self.jobs.get_nowait()
            job.finish({"ok": False, "error": {"type": "ConnectionError", "message": "Bridge stopped; nothing ran"}}, 'stopped')
        if self.session_file.exists():
            if json.loads(self.session_file.read_text()).get("token") == self.token:
                self.session_file.unlink()


def start(root):
    import hou
    global _bridge
    if hou.applicationVersion()[0] != 21:
        raise RuntimeError("This bridge targets Houdini 21. Start it from your Houdini 21 session.")
    if _bridge is None:
        _bridge = Bridge(hou, root)
        _bridge.start()
    else:
        _bridge.publish_session()
    from .bootstrap import ensure
    ensure(root)
    return {key: value for key, value in _bridge.info.items() if key != "token"}


def stop():
    global _bridge
    if _bridge is not None:
        _bridge.stop()
        _bridge = None
