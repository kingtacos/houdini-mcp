"""Used by the MCP server and by short local Python scripts."""
import json
import os
import socket
import time
import uuid
from pathlib import Path
from .errors import BridgeError


def session_file():
    default = Path(__file__).resolve().parents[1] / ".runtime/session.json"
    return Path(os.environ.get("HOUDINI_SESSION_FILE", default))


def read_session(path):
    try:
        return json.loads(path.read_text())
    except PermissionError as error:
        # F74: macOS privacy controls can withdraw Documents access from a restarted MCP host.
        raise PermissionError(
            'macOS blocked access to %s. In System Settings > Privacy & Security > Files and Folders, '
            'allow the Claude app to access the Documents folder, then restart it.' % path.parent) from error


def call(method, **params):
    return call_connection(os.environ.get("HOUDINI_CONNECTION", "local"), method, **params)


# Studio request ids that timed out -> the transport they went out on, so
# request_status asks the side that has them.
SENT_BY = {}


def _studio(transport, function, method, **params):
    try:
        return function(method, **params)
    except Exception as error:
        request_id = getattr(error, "request_id", None)
        if request_id:
            SENT_BY[str(request_id)] = transport
            while len(SENT_BY) > 1000:
                SENT_BY.pop(next(iter(SENT_BY)))
        raise


def call_connection(connection_kind, method, **params):
    if connection_kind == "studio":
        # The studio transport switch (pcoip.py): the Rust PCoIP relay, or the relay.
        # A command finishes on the transport it went out on; nothing falls back on its own.
        from . import pcoip
        from .capture_policy import CAPTURES, CLIPS, CLIP_REFUSAL, RELAY_REFUSAL
        if method in CLIPS:
            raise PermissionError(CLIP_REFUSAL)
        if method in CAPTURES and pcoip.transport() != "pcoip":
            raise PermissionError(RELAY_REFUSAL)       # T52: studio screenshots only over PCoIP
        if pcoip.transport() == "pcoip":
            checked = time.monotonic()
            pcoip.ensure_ready()          # NotReady, nothing sent, if the bridge cannot carry it
            checked = time.monotonic() - checked
            result = _studio("pcoip", pcoip.call, method, **params)
            if checked > 0.05 and isinstance(result, dict) and isinstance(result.get("timings"), dict):
                result["timings"]["ready_check_seconds"] = round(checked, 4)   # a ping first: the agent was quiet
            return result
        from .relay import call as remote_call
        return _studio("relay", remote_call, method, **params)
    started = time.monotonic()
    path = session_file()
    if not path.exists():
        raise RuntimeError("Houdini bridge is offline. Use start_local_connection, or restart Houdini 21 (it starts the connection).")
    session = read_session(path)
    if session.get("host") != "127.0.0.1":
        raise RuntimeError("The bridge must be local")
    request_id = uuid.uuid4().hex
    request = {"token": session["token"], "id": request_id, "method": method, "params": params}
    try:
        with socket.create_connection(("127.0.0.1", session["port"]), timeout=100) as connection:
            connection.sendall((json.dumps(request) + "\n").encode())
            with connection.makefile("rb") as stream:
                response = json.loads(stream.readline(4 * 1024 * 1024))
    except (socket.timeout, TimeoutError) as error:
        failure = TimeoutError('No reply for request %s. Call request_status with this ID for the outcome; '
                               'do not repeat an edit.' % request_id)
        failure.request_id = request_id
        raise failure from error
    except PermissionError as error:
        raise RuntimeError('Access to the local Houdini socket was denied by the OS or sandbox; '
                           'the bridge may still be running.') from error
    except (ConnectionError, OSError) as error:
        raise RuntimeError("Houdini bridge is unavailable. Use get_local_connection_status/start_local_connection for recovery.") from error
    if not response["ok"]:
        details = response['error']
        if not isinstance(details, dict):
            details = {"type": response.get('type', 'RuntimeError'), "message": str(details)}
        details.setdefault('method', method)
        details.setdefault('timings', {}).update(response.get('timings', {}))
        raise BridgeError(details)
    from .timing import attach
    if 'serialization_seconds' in response:
        response.setdefault('timings', {})['serialization_seconds'] = response['serialization_seconds']
    return attach(response['result'], response, time.monotonic() - started, connection='local')


def request_status(request_id, connection_kind=None):
    """T27: outcome of an earlier request that timed out, without running it again."""
    connection_kind = connection_kind or os.environ.get("HOUDINI_CONNECTION", "local")
    if connection_kind == "studio":
        from . import pcoip
        from .relay import request_status as remote_status
        sent_by = SENT_BY.get(str(request_id))
        if sent_by == "relay" or (sent_by is None and pcoip.transport() == "relay"):
            value = remote_status(request_id)
            # In relay mode an id the relay does not know may have gone over PCoIP (asked locally).
            if sent_by is None and value.get("status") == "unknown" and pcoip.link_up():
                return pcoip.request_status(request_id)
            return value
        # PCoIP: never the internet relay for ids that did not go out by relay.
        if not pcoip.link_up():
            from .pcoip import NotReady
            raise NotReady("The PCoIP relay is not connected, so request %s cannot be checked now; "
                           "connect the Rust PCoIP session and ask again." % request_id)
        return pcoip.request_status(request_id)
    return call_connection("local", "request_status", request_id=request_id)
