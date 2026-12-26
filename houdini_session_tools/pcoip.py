"""PCoIP studio transport: the Mac end, and the studio transport switch, 2026-10-12.

Studio commands can go over the relay (relay.py) or over a running Rust PCoIP
session's audio channels to the studio agent (pcoip_agent.py). client.py
chooses by the switch in .runtime/studio_transport, read before every command:
`relay` (also when the file is missing: until scripts/pcoip_bootstrap.py has set
the bridge up) or `pcoip` (then always PCoIP, never the relay on its own; if the
bridge cannot carry a command, NotReady says why and nothing is sent).

call(method, **params) keeps the relay's contract: a failed command raises
BridgeError(details); no answer raises TimeoutError carrying request_id (use
request_status, never resubmit).

The Rust PCoIP app does the transport. Its bridge socket
~/Library/Application Support/Rust PCoIP/mcp-bridge.sock (rx/tx files beside it
as a fallback) takes command lines and returns every incoming line: messages
(base64 zlib JSON), `!gap` (frames lost), `!busy` (a message arriving) and, on
connect, `!caps dense`. A line sent as `*<base64>` goes on the air binary.

Recovery: a command whose answer is late is sent again with the same id, at
once after `!gap`, else after a growing silence; the agent never runs an id
twice (a finished one is answered again, a running one with a pending note).
Agents before 2026-10-12 did, so other commands are asked again only once a
response has shown a recovering agent (.runtime/pcoip_agent.json).

    python3 -m houdini_session_tools.pcoip transport [pcoip|relay]
    python3 -m houdini_session_tools.pcoip ping
    python3 -m houdini_session_tools.pcoip call get_context '{}'
    python3 -m houdini_session_tools.pcoip status REQUEST_ID
"""
import json
import os
import queue
import secrets
import select
import socket
import sys
import threading
import time
import uuid
from pathlib import Path

from .pcoip_protocol import decode_message, encode_message

RUNTIME = Path(__file__).resolve().parents[1] / '.runtime'

DIRECTORY = os.environ.get("RUST_PCOIP_SUPPORT", os.path.expanduser("~/Library/Application Support/Rust PCoIP"))
TX = os.path.join(DIRECTORY, "mcp-bridge-tx.txt")
RX = os.path.join(DIRECTORY, "mcp-bridge-rx.txt")
SOCKET = os.path.join(DIRECTORY, "mcp-bridge.sock")   # the app's live link (rust/src/mcp_socket.rs)
AGENT = str(RUNTIME / "pcoip_agent.json")              # last agent seen: {"version", "caps"}
RECOVERY_SINCE = "2026-10-12"                           # agents that never run an id twice
REPEATABLE = ("bridge_ping", "request_status")
TRANSPORT = str(RUNTIME / "studio_transport")
TRANSPORTS = ("pcoip", "relay")


def transport():
    """The studio transport switch: relay (also when unset) or pcoip."""
    try:
        with open(TRANSPORT) as handle:
            value = handle.read().strip()
    except OSError:
        return "relay"
    return value if value in TRANSPORTS else "relay"


def set_transport(mode):
    if mode not in TRANSPORTS:
        raise ValueError("transport must be one of %s" % ", ".join(TRANSPORTS))
    os.makedirs(os.path.dirname(TRANSPORT), mode=0o700, exist_ok=True)
    fd = os.open(TRANSPORT + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(mode + "\n")
    os.replace(TRANSPORT + ".tmp", TRANSPORT)
    return mode


class NotReady(RuntimeError):
    """PCoIP cannot carry a command now; nothing was sent."""
# The command's own wait (Session Tools' 90 s) plus the time to play a large
# response at ~12 KB/s compressed.
TIMEOUT = 180.0
# Silence before asking again: a ping answers in ~0.7 s; a large response plays
# for a while before it is complete, and a pending note means the command runs.
RETRY_SECONDS = (1.5, 3.0, 5.0, 8.0)
PENDING_RETRY_SECONDS = 8.0
GAP_RETRY_MIN_SECONDS = 0.5
BUSY_GRACE_SECONDS = 15.0       # a reply still arriving keeps the wait open this long past its last "!busy"


def token():
    """The bridge token, shared with the studio agent (.runtime/pcoip.json,
    owner-only; created on first use)."""
    from .pcoip_agent import load_token, save_token
    from .relay import config_path
    try:
        return load_token()
    except RuntimeError:
        if config_path("pcoip").exists():
            raise
        value = secrets.token_urlsafe(24)
        save_token(value)
        return value


def _append(line):
    os.makedirs(DIRECTORY, mode=0o700, exist_ok=True)
    fd = os.open(TX, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.write(fd, line)   # one write: the app only sends whole lines
    finally:
        os.close(fd)


def _size(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


class _Tail:
    """New lines of the rx file from a starting offset."""
    def __init__(self, offset):
        self.offset, self.partial = offset, b""

    def lines(self):
        size = _size(RX)
        if size < self.offset:       # a new session truncated the file
            self.offset, self.partial = 0, b""
        if size <= self.offset:
            return []
        with open(RX, "rb") as handle:
            handle.seek(self.offset)
            data = handle.read()
        self.offset += len(data)
        *lines, self.partial = (self.partial + data).split(b"\n")
        return lines


class _FileLink:
    """The rx/tx files (apps before the socket, or no session listening)."""
    kind = "files"
    caps = ()

    def __init__(self, offset=None):
        self.tail = _Tail(_size(RX) if offset is None else offset)

    def send(self, line):
        _append(line)

    def lines(self, wait):
        got = self.tail.lines()
        if not got:
            time.sleep(wait)
        return got

    def close(self):
        pass


class _SocketLink:
    """The app's bridge socket: lines out, every incoming line back as it
    arrives (no polling)."""
    kind = "socket"

    def __init__(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            self.sock.connect(SOCKET)
        except OSError:
            self.sock.close()
            raise
        self.partial = b""
        self.caps, self.early, self.returning = (), [], None
        # The app greets with what it reads ("!caps dense") and whether it can send
        # ("!return on" / "!return off REASON"); apps before them say nothing.
        deadline = time.monotonic() + 0.2
        try:
            while time.monotonic() < deadline and not (self.caps and self.returning):
                lines = self._read(max(0.0, deadline - time.monotonic()))
                if not lines and not self.partial and self.caps:
                    break
                self.early.extend(lines)
                self._note(lines)
        except BaseException:
            self.sock.close()
            raise

    def _note(self, lines):
        for line in lines:
            words = line.decode("ascii", "replace").split()
            if words[:1] == ["!caps"]:
                self.caps = tuple(words[1:])
            elif words[:1] == ["!return"]:
                self.returning = tuple(words[1:]) or None

    def send(self, line):
        self.sock.sendall(line)

    def lines(self, wait):
        if self.early:
            early, self.early = self.early, []
            return early
        lines = self._read(wait)
        self._note(lines)
        return lines

    def _read(self, wait):
        ready, _, _ = select.select([self.sock], [], [], wait)
        if not ready:
            return []
        data = self.sock.recv(1 << 16)
        if not data:
            raise ConnectionError("the session's bridge socket closed")
        *lines, self.partial = (self.partial + data).split(b"\n")
        return lines

    def close(self):
        self.sock.close()


class _SocketMux:
    """One persistent connection to the app's bridge socket, shared by all
    callers in this process. Tracks live `!caps` / `!return` state without
    per-call reconnects and fans incoming lines out to active waits."""
    def __init__(self, path, ino):
        self.path, self.ino = path, ino
        self._link = _SocketLink()
        self._link.early.clear()
        self._write_lock = threading.Lock()
        self._sub_lock = threading.Lock()
        self._subs = set()
        self.alive = True
        self._thread = threading.Thread(target=self._run, daemon=True, name="pcoip-socket-mux")
        self._thread.start()

    @property
    def caps(self):
        return self._link.caps

    @property
    def returning(self):
        return self._link.returning

    def _run(self):
        try:
            while self.alive:
                lines = self._link._read(0.1)
                if not lines:
                    continue
                self._link._note(lines)
                with self._sub_lock:
                    subs = list(self._subs)
                for q in subs:
                    for line in lines:
                        q.put(line)
        except BaseException:
            pass
        finally:
            self.close()

    def send(self, line):
        with self._write_lock:
            if not self.alive:
                raise ConnectionError("the session's bridge socket closed")
            try:
                self._link.send(line)
            except OSError:
                self.close()
                raise

    def subscribe(self):
        q = queue.Queue()
        with self._sub_lock:
            if not self.alive:
                raise ConnectionError("the session's bridge socket closed")
            self._subs.add(q)
        return _MuxLink(self, q)

    def unsubscribe(self, q):
        with self._sub_lock:
            self._subs.discard(q)

    def close(self):
        self.alive = False
        try:
            self._link.close()
        except OSError:
            pass
        with self._sub_lock:
            subs = list(self._subs)
            self._subs.clear()
        for q in subs:
            q.put(None)
        with _MUX_LOCK:
            global _MUX
            if _MUX is self:
                _MUX = None


class _MuxLink:
    """One caller's handle onto the shared `_SocketMux`."""
    kind = "socket"

    def __init__(self, mux, inbox):
        self._mux, self._inbox = mux, inbox

    @property
    def caps(self):
        return self._mux.caps

    @property
    def returning(self):
        return self._mux.returning

    def send(self, line):
        self._mux.send(line)

    def lines(self, wait):
        try:
            first = self._inbox.get(timeout=wait)
        except queue.Empty:
            if not self._mux.alive:
                raise ConnectionError("the session's bridge socket closed")
            return []
        if first is None:
            raise ConnectionError("the session's bridge socket closed")
        out = [first]
        while True:
            try:
                nxt = self._inbox.get_nowait()
            except queue.Empty:
                return out
            if nxt is None:
                if out:
                    self._inbox.put(None)
                    return out
                raise ConnectionError("the session's bridge socket closed")
            out.append(nxt)

    def close(self):
        self._mux.unsubscribe(self._inbox)


_MUX_LOCK = threading.Lock()
_MUX = None


def _get_mux():
    """Return the live shared `_SocketMux` for `SOCKET` (connecting if needed)."""
    global _MUX
    path = SOCKET
    try:
        ino = os.stat(path).st_ino
    except OSError:
        with _MUX_LOCK:
            old, _MUX = _MUX, None
        if old is not None:
            old.close()
        raise
    with _MUX_LOCK:
        if _MUX is not None and _MUX.alive and _MUX.path == path and _MUX.ino == ino:
            return _MUX
        old, _MUX = _MUX, None
    if old is not None:
        old.close()
    mux = _SocketMux(path, ino)
    with _MUX_LOCK:
        if _MUX is not None and _MUX.alive and _MUX.path == path and _MUX.ino == ino:
            mux.close()
            return _MUX
        _MUX = mux
        return mux


def _link():
    try:
        return _get_mux().subscribe()
    except OSError:
        return _FileLink()


def _command(request_id, method, params, retry=None, accept=()):
    value = {"token": token(), "id": request_id, "method": method, "params": params}
    if retry:
        value["retry"] = retry           # "gap" or "silence": why the agent sees this id again
    # Codings the app reads ("dense": about 2 bits per ADPCM code), and "packed" (T51): this end
    # reads whole replies with arrays as raw blocks; the agent sends them only to binary commands.
    value["accept"] = list(accept) + ["packed"]
    # "*": the app sends it binary (no base64 on the air), and the agent answers
    # binary; only once the agent has said it can.
    prefix = b"*" if "binary" in (_agent().get("caps") or []) else b""
    return prefix + encode_message(value) + b"\n"


def submit(method, params, request_id=None):
    """Send one command; returns (request_id, rx offset to wait from)."""
    request_id = request_id or uuid.uuid4().hex
    offset = _size(RX)
    link = _link()
    try:
        link.send(_command(request_id, method, params, accept=link.caps))
    finally:
        link.close()
    return request_id, offset


def _agent():
    try:
        with open(AGENT) as handle:
            text = handle.read().strip()
    except OSError:
        return {}
    if not text.startswith("{"):
        return {"version": text}               # written by the first recovery version
    try:
        value = json.loads(text)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _agent_version():
    return str(_agent().get("version") or "")


def _heard():
    """The agent was just heard from (the agent file's time is the record)."""
    try:
        os.utime(AGENT)
    except OSError:
        pass


def last_heard():
    try:
        return time.time() - os.path.getmtime(AGENT)
    except OSError:
        return float("inf")


def link_up():
    """The app's bridge socket accepts a connection (a session with MCP Bridge on)."""
    return link_state() is not None


def link_state():
    """None when the app's socket is not there, else its return path state:
    ('on',), ('off', REASON) or () for apps that do not report it."""
    try:
        mux = _get_mux()
    except OSError:
        return None
    return mux.returning or ()


RETURN_OFF = {
    "opus": "Rust PCoIP's microphone uses Opus, so commands cannot be sent: turn on Sound > Uncompressed Audio "
            "and reconnect.",
    "mic-off": "Sound > Use Microphone is off in Rust PCoIP, so commands cannot be sent.",
    "not-started": "The workstation is not recording the PCoIP microphone, so commands cannot reach it: click "
                   "Session Tools → Start PCoIP Relay in studio Houdini.",
}


def _reset_mux():
    global _MUX
    with _MUX_LOCK:
        old, _MUX = _MUX, None
    if old is not None:
        old.close()


def ensure_ready(max_age=60.0, timeout=3.0):
    """Raise NotReady, saying what to do, unless a command sent now is likely to
    be answered over PCoIP. Nothing is sent but, if the agent has been quiet, a
    ping (safe to repeat)."""
    switch = "python3 -m houdini_session_tools.pcoip transport relay"
    state = link_state()
    if state is not None and state[:1] == ("off",):
        # Refresh once in case an older app or test harness updated its greeting without broadcasting.
        _reset_mux()
        state = link_state()
    if state is None:
        raise NotReady("The PCoIP relay is not connected (no Rust PCoIP session, or Sound > MCP Bridge off). "
                       "Nothing was sent. Connect the session, or switch studio to the backup relay: " + switch)
    if state[:1] == ("off",):
        reason = state[1] if len(state) > 1 else ""
        raise NotReady(RETURN_OFF.get(reason, "Rust PCoIP cannot send commands now (%s)." % reason) +
                       " Nothing was sent. Or switch studio to the backup relay: " + switch)
    if last_heard() <= max_age:
        return
    try:
        ping(timeout=timeout)
    except Exception:
        raise NotReady("The studio PCoIP agent is not answering. Click Session Tools → Start PCoIP Relay in studio Houdini "
                       "(Uncompressed Audio and Use Microphone on in Rust PCoIP). Nothing was sent. "
                       "Or switch studio to the backup relay: " + switch) from None

def _saw_agent(value):
    version, caps = value.get("agent"), value.get("caps") or []
    if not isinstance(version, str):
        return
    _heard()
    seen = {"version": version, "caps": sorted(c for c in caps if isinstance(c, str))}
    if seen != _agent():
        os.makedirs(os.path.dirname(AGENT), mode=0o700, exist_ok=True)
        tmp = "%s.tmp.%d.%d" % (AGENT, os.getpid(), threading.get_ident())
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w") as handle:
                json.dump(seen, handle)
            os.replace(tmp, AGENT)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise


def exchange(method, params, timeout, request_id=None, stats=None):
    """Send a command and wait for its response, asking again with the same id
    after a gap or a silence. Returns the agent's message, or None."""
    stats = stats if stats is not None else {}
    stats.setdefault("resent", 0)
    started = time.monotonic()
    deadline = started + timeout
    request_id = request_id or uuid.uuid4().hex
    stats["request_id"] = request_id
    rx_offset = _size(RX)
    active = [_link()]
    stats["link"] = active[0].kind
    answered = None
    try:
        active[0].send(_command(request_id, method, params, accept=active[0].caps))
        answered = _await(active, rx_offset, request_id, method, params, deadline, stats)
        return answered
    finally:
        if answered is None:
            drop(active[0], [request_id], stats)
        active[0].close()


def drop(link, request_ids, stats=None):
    """Tell the agent this end no longer waits for these replies (2026-11-05): it skips them and their resends,
    so one abandoned reply (a slow capture the app timed out) cannot hold the audio line for later commands.
    A reply already on the air finishes. Best effort; nothing is waited for."""
    try:
        link.send(_command(uuid.uuid4().hex, "_drop", {"ids": list(request_ids)}, accept=link.caps))
        if stats is not None:
            stats["dropped"] = True
    except Exception:
        pass


def _await(active, rx_offset, request_id, method, params, deadline, stats):
    tries, sent_at, wait, gap = 0, time.monotonic(), RETRY_SECONDS[0], False
    while True:
        now = time.monotonic()
        if now >= deadline:
            return None
        ask_again = now - sent_at >= wait
        try:
            received = active[0].lines(0.05)
        except OSError:            # the session ended: the files may carry on
            active[0].close()
            active[0] = _FileLink(offset=rx_offset)
            stats["link"] = "socket, then files"
            received = []
        for raw in received:
            if raw == b"!busy":              # a message is arriving: the agent is sending
                _heard()
                # T51: whole replies can play for minutes; wait while one arrives
                # (the app says so about once a second) instead of asking again.
                deadline = max(deadline, now + BUSY_GRACE_SECONDS)
                sent_at = now
                gap = False
                wait = max(wait, RETRY_SECONDS[0])
                continue
            if raw == b"!gap":           # ask again soon (not in a burst)
                gap = True
                wait = min(wait, GAP_RETRY_MIN_SECONDS)
                ask_again = ask_again or now - sent_at >= wait
                continue
            try:
                value = decode_message(raw)
            except Exception:
                continue
            if not isinstance(value, dict) or value.get("id") != request_id:
                continue
            _saw_agent(value)
            if "response" in value:
                return value
            if "pending" in value:       # it runs; ask less often
                stats["pending"] = value["pending"]
                sent_at, wait, ask_again, gap = now, PENDING_RETRY_SECONDS, False, False
        if ask_again and method not in REPEATABLE and _agent_version() < RECOVERY_SINCE:
            ask_again = False                # an older agent would run it again
            wait = float("inf")
        if ask_again:
            line = _command(request_id, method, params, "gap" if gap else "silence", accept=active[0].caps)
            try:
                active[0].send(line)
            except OSError:
                active[0].close()
                active[0] = _FileLink(offset=rx_offset)
                stats["link"] = "socket, then files"
                active[0].send(line)
            gap = False
            stats["resent"] += 1
            tries += 1
            sent_at = now
            wait = RETRY_SECONDS[min(tries, len(RETRY_SECONDS) - 1)]


SOFT_SECONDS = 40          # a call still waiting then comes back as a ticket (under the Claude app's MCP limit)
KEPT_SECONDS = 3600
# Calls that outlived SOFT_SECONDS: their wait goes on in the background and the result is kept here for
# request_status, so a big reply (a capture) is never sent twice nor cut off by the app (2026-11-05).
KEPT = {}
KEPT_LOCK = threading.Lock()


class StillArriving(TimeoutError):
    """The command runs or its reply is still on the air; request_status(request_id) has it once it is in."""
    pending = True


def call(method, timeout=TIMEOUT, soft=SOFT_SECONDS, **params):
    started = time.monotonic()
    if soft is None or soft >= timeout:
        stats = {}
        value = exchange(method, params, timeout, stats=stats)
        return _result(method, value, stats["request_id"], started)
    request_id = uuid.uuid4().hex
    entry = {"method": method, "started": time.time(), "done": threading.Event(),
             "value": None, "error": None, "finished": None}
    _keep(request_id, entry)

    def wait():
        try:
            entry["value"] = exchange(method, params, timeout, request_id=request_id)
        except Exception as exc:
            entry["error"] = exc
        finally:
            entry["finished"] = time.time()
            entry["done"].set()
    threading.Thread(target=wait, daemon=True, name="pcoip-call-%s" % request_id[:8]).start()
    if not entry["done"].wait(soft):
        error = StillArriving("Request %s is still running or arriving over PCoIP after %d s. Call request_status "
                              "with this ID in a little while: the result is kept on this Mac when it is in. Do not "
                              "repeat it." % (request_id, soft))
        error.request_id = request_id
        raise error
    with KEPT_LOCK:
        KEPT.pop(request_id, None)
    if entry["error"] is not None:
        raise entry["error"]
    return _result(method, entry["value"], request_id, started)


def _keep(request_id, entry):
    now = time.time()
    with KEPT_LOCK:
        for key in [key for key, kept in KEPT.items() if kept["finished"] and now - kept["finished"] > KEPT_SECONDS]:
            del KEPT[key]
        KEPT[request_id] = entry


def _result(method, value, request_id, started):
    if value is None:
        error = TimeoutError("No answer over PCoIP for request %s. Call request_status with this ID for the "
                             "outcome; do not repeat an edit. (Is the session connected with MCP Bridge and "
                             "Uncompressed Audio on, and the studio agent running?)" % request_id)
        error.request_id = request_id
        raise error
    response = value["response"]
    timing = _phases(value, time.monotonic() - started)
    if timing:
        response.setdefault("timings", {}).update(timing)
    if not response.get("ok"):
        details = response.get("error") or {"type": "RuntimeError", "message": "Studio command failed"}
        if not isinstance(details, dict):
            details = {"type": "RuntimeError", "message": str(details)}
        details.setdefault("method", method)
        details.setdefault("timings", {}).update(response.get("timings", {}))
        from .errors import BridgeError
        raise BridgeError(details)
    from .timing import attach
    return attach(response.get("result"), response, time.monotonic() - started, connection="studio")


def _phases(value, roundtrip):
    """The agent's phase timings and what is left for the link: the command's and the reply's time on the audio
    line, PCoIP's buffering both ways and this Mac's side (roundtrip minus the agent's arrival-to-playing time)."""
    timing = value.get("timing") if isinstance(value.get("timing"), dict) else {}
    out = {key: timing[key] for key in ("agent_seconds", "speaker_wait_seconds") if isinstance(timing.get(key), (int, float))}
    if "agent_seconds" in out:
        out["link_seconds"] = round(max(0.0, roundtrip - out["agent_seconds"]), 4)
    return out


def request_status(request_id):
    """A studio command's state: a call this Mac still waits for (or kept the reply of) answers from here, so a
    big reply is never asked for twice; anything else is asked of the agent, without running it again."""
    with KEPT_LOCK:
        kept = KEPT.get(str(request_id))
    if kept is not None:
        if not kept["done"].is_set():
            return {"request_id": request_id, "status": "arriving", "method": kept["method"],
                    "age_seconds": round(time.time() - kept["started"], 1)}
        if kept.get("error") is not None:
            err = kept["error"]
            return {"request_id": request_id, "status": "error", "method": kept["method"],
                    "message": "%s: %s" % (type(err).__name__, err)}
        value = kept["value"]
        if value is None:
            return {"request_id": request_id, "status": "lost", "method": kept["method"],
                    "message": "No answer within %d s; its reply was dropped on the agent." % TIMEOUT}
        return {"request_id": request_id, "status": "complete", "method": kept["method"],
                "response": value["response"]}
    return call("request_status", timeout=60, soft=None, request_id=request_id)


def ping(timeout=30):
    return call("bridge_ping", timeout=timeout, soft=None)


def main(arguments):
    if arguments[:1] == ["ping"]:
        started = time.monotonic()
        result = ping()
        result["roundtrip_seconds"] = round(time.monotonic() - started, 3)
    elif arguments[:1] == ["call"] and len(arguments) >= 2:
        result = call(arguments[1], **(json.loads(arguments[2]) if len(arguments) > 2 else {}))
    elif arguments[:1] == ["status"] and len(arguments) == 2:
        result = request_status(arguments[1])
    elif arguments[:1] == ["transport"] and len(arguments) <= 2:
        if len(arguments) == 2:
            set_transport(arguments[1])
        result = {"transport": transport(), "pcoip_link": link_up(),
                  "agent_last_heard_seconds": None if last_heard() == float("inf") else round(last_heard(), 1)}
    else:
        print(__doc__)
        return 2
    print(json.dumps(result, default=str))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except Exception as error:
        print(json.dumps({"error": "%s: %s" % (type(error).__name__, error),
                          "request_id": getattr(error, "request_id", None)}))
        sys.exit(1)
