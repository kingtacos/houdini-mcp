"""PCoIP studio transport: the studio Houdini end (Session Tools → Start PCoIP Relay), 2026-10-12.

Does with commands that arrive over a Rust PCoIP session's microphone channel
what remote.py does with relay commands, with no internet connection:

- receive: pw-record of pcoip-virtual-in (the Mac's L16 return path), streamed
  through a raw pipe where pw-cat has a raw mode, else a growing WAV; frames are put in
  order and repeats dropped; each message is binary or a base64 line of zlib
  JSON {token, id, method, params, accept}.
- execute: a command with the right token becomes a bridge Job on the UI-thread
  queue exactly as remote.py makes one (studio rules: captures refused);
  bridge_ping and request_status are answered at once.
- recovery: a repeated id is never run again (finished: the response again;
  unfinished: a pending note); "!resend FIRST END|-" from the Mac's app replays
  kept frames by sequence.
- send: responses go back the way their command came (binary or line) and in
  the coding its app reads (dense ~2 bits/code, else sign bits), through one
  continuous pw-play into pcoip-virtual-out at unity.

The token is the one the Mac uses (.runtime/pcoip.json on both machines;
written on the workstation once by scripts/pcoip_bootstrap.py over the relay).
start(root) starts the bridge itself if needed, so the relay need not run.

    python3 -m houdini_session_tools.pcoip_agent --selftest   # offline loop, no Houdini/PipeWire
"""
import array
import atexit
import collections
import glob
import json
import os
import queue
import select
import secrets
import shutil
import signal
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid

from .pcoip_protocol import (Assembler, Binary, DenseReader, StreamReader, decode_message, encode_binary,
                             encode_message, message_frames, pcm_for_frames, RATE, STREAM_PREAMBLE_FRAMES)
from . import packed as packed_codec
from . import private_temp

AGENT_VERSION = "2026-11-05.3"
# What this agent does beyond the first version: never runs an id twice
# (recovery); takes and answers binary messages (no base64 on the air); answers
# commands that accept "packed" whole, arrays as raw blocks (T51, packed.py).
CAPS = ["recovery", "binary", "dense", "replay", "packed"]
MAX_REPLY = 3584 << 10          # bytes on the air per reply: under the app's 4 MiB message cap and the resend store
PIECE_FRAMES = 16               # a long reply is encoded and queued this many frames at a time (streaming player)
from .capture_policy import CAPTURES, CLIPS, CLIP_REFUSAL   # T52: studio stills allowed over PCoIP
CHUNK = 1024                    # frame payload on the forward path
ROTATE_BYTES = 64 << 20         # start a new recording file after about 11 minutes
OVERLAP_SECONDS = 0.5           # both recordings run this long; repeats are dropped
JOB_WAIT_SECONDS = 90           # Session Tools' REQUEST_WAIT_SECONDS
VOLUME_CHECK_SECONDS = 30
STREAM_AHEAD_SECONDS = 0.02     # PCM kept queued in the player's pipe (latency)
# pw-record/pw-play keep pw-cat's default node latency (100ms): 20ms was tried 2026-11-05 and made the link worse
# (link_seconds median 0.346 -> 0.394 s over 30 calls, no gain; F101).
STALL_SECONDS = 5.0             # no capture this long: check whether the mic node was re-created
PW_RECORD, PW_PLAY = "pw-record", "pw-play"
SENT_FRAMES = 4096               # frames kept for "!resend" (about 4 MB, minutes of traffic)
SESSION_SETTLE_SECONDS = 5.0    # start the recorder this long after a PCoIP session's server appears
# /run/user is tmpfs, so the recordings are RAM. 2026-10-19: an agent left 13.2 GB there, /run/user filled,
# every new pw-record failed at once and the PCoIP microphone never started. The workdir is kept bounded
# and cleaned: a dead or oversized recorder is restarted, workdirs of agents whose Houdini is gone are
# removed at start, the agent stops (removing its workdir) when Houdini exits, and a nearly full
# /run/user is not used.
RECORDER_RETRY_SECONDS = 5.0    # a recorder that died is started again this long after
MAX_RECORDING_BYTES = 3 * ROTATE_BYTES   # a recording past this (its reader stalled) is restarted
MIN_FREE_BYTES = 512 << 20      # use /run/user only with at least this much free
OWNER_FILE = "owner.json"       # in each workdir: the Houdini process that owns it
# A dead PCoIP session (F93, 2026-10-22): the session's server never opens the microphone pipe that PipeWire's
# pipe-tunnel reads (pcoip-virtual-in), so the recorder hears only zeros and no command arrives; seen when a
# long-running pipewire-pulse's tunnel has stalled. Healthy: the server holds the pipe open for writing and
# its path is gone from disk. Checked once per session; the cure is restarting the user's audio services and
# one new PCoIP session (the artist reconnects).
MIC_PIPE = "pcoip-pipe-source"
MIC_PIPE_CHECK_SECONDS = 15.0   # after the recorder starts: by then a healthy server has opened the pipe
AUDIO_RESTART = ("systemctl", "--user", "restart", "pipewire", "pipewire-pulse", "wireplumber")
RECONNECT = "PCoIP audio was stuck (F93): the workstation's audio was restarted; reconnect PCoIP once."
MARK = "HOUDINI_SESSION_TOOLS_PCOIP"   # in the environment of every pw-record/pw-play started here
RESEND_HOLD_SECONDS = 0.5       # a silence repeat this soon after the response played crossed it


def _process_start(pid):
    """A process's start time (clock ticks since boot), or None when it is gone."""
    try:
        with open("/proc/%d/stat" % pid) as handle:
            return int(handle.read().rsplit(")", 1)[1].split()[19])
    except (OSError, ValueError, IndexError):
        return None


def workdir_parent():
    """Where a new agent's workdir goes: local tmpfs (/run/user) while it has room, else .runtime/tmp."""
    local = private_temp.local_runtime()
    if local is not None:
        try:
            if shutil.disk_usage(str(local)).free >= MIN_FREE_BYTES:
                return str(local)
        except OSError:
            pass
    return str(private_temp.folder("pcoip-agent"))


def clean_orphans(keep=None, grace=60.0):
    """Remove pcoip-agent-* workdirs whose owning Houdini is gone (or, without an owner file, untouched
    for `grace` seconds), in /run/user and .runtime/tmp. Returns the folders removed."""
    parents = [str(p) for p in (private_temp.local_runtime(), private_temp.folder("pcoip-agent")) if p]
    removed = []
    for parent in parents:
        for path in glob.glob(os.path.join(parent, "pcoip-agent-*")):
            if keep and os.path.realpath(path) == os.path.realpath(keep):
                continue
            try:
                info = os.lstat(path)
                if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
                    continue
                try:
                    with open(os.path.join(path, OWNER_FILE)) as handle:
                        owner = json.load(handle)
                    gone = _process_start(int(owner["pid"])) != owner.get("started")
                except (OSError, ValueError, KeyError, TypeError):
                    gone = time.time() - info.st_mtime > grace
            except OSError:
                continue
            if gone:
                shutil.rmtree(path, ignore_errors=True)
                removed.append(os.path.basename(path))
    return removed


def mic_pipe():
    """The microphone pipe PCoIP's server writes and pcoip-virtual-in reads."""
    runtime = os.environ.get("XDG_RUNTIME_DIR") or "/run/user/%d" % os.getuid()
    return os.path.join(runtime, MIC_PIPE)


def pipe_dead(server_pid, pipe, proc_root="/proc"):
    """True when the session's server never opened the microphone pipe: its path is still on disk and none of
    the server's descriptors points to it. False when healthy or when it cannot be told."""
    if not os.path.exists(pipe):
        return False                    # the server opened it and its path was removed
    fd_dir = os.path.join(proc_root, str(server_pid), "fd")
    try:
        names = os.listdir(fd_dir)
    except OSError:
        return False
    for name in names:
        try:
            if os.readlink(os.path.join(fd_dir, name)).startswith(pipe):
                return False
        except OSError:
            continue
    return True


def _child_env():
    return dict(os.environ, **{MARK: "1"})


def sweep(keep=(), names=(b"pw-record", b"pw-play")):
    """End pw-record/pw-play processes started by agents of this checkout (they
    carry MARK in their environment) other than `keep`. On 2026-10-12 a recorder
    outlived its agent and kept the PCoIP microphone input busy. Linux /proc
    only; returns the pids ended."""
    ended = []
    for path in glob.glob("/proc/[0-9]*/environ"):
        try:
            pid = int(path.split("/")[2])
            if pid in keep:
                continue
            with open("/proc/%d/cmdline" % pid, "rb") as handle:
                program = os.path.basename(handle.read().split(b"\0")[0])
            if program not in names:
                continue
            with open(path, "rb") as handle:
                if (MARK + "=1").encode() not in handle.read().split(b"\0"):
                    continue
            os.kill(pid, signal.SIGTERM)
            ended.append(pid)
        except (OSError, ValueError):
            continue
    return ended


def session_server():
    """The running PCoIP session's server process (pid, start time), or None.
    A new one appears with every PCoIP session."""
    newest = None
    for path in glob.glob("/proc/[0-9]*/comm"):
        try:
            with open(path) as handle:
                if handle.read().strip() != "pcoip-server":
                    continue
            pid = int(path.split("/")[2])
            with open("/proc/%d/stat" % pid) as handle:
                started = int(handle.read().rsplit(")", 1)[1].split()[19])
        except (OSError, ValueError, IndexError):
            continue
        if newest is None or started > newest[1]:
            newest = (pid, started)
    return newest


class PwRecorder:
    """pcoip-virtual-in, read as the recording grows. Rotates files with an
    overlap so nothing is missed (the overlap's frames come twice and the
    assembler drops the repeats)."""
    def __init__(self, workdir, target="pcoip-virtual-in"):
        self.workdir, self.target = workdir, target
        self.current = self._start()
        self.next = None

    def _start(self):
        os.makedirs(self.workdir, mode=0o700, exist_ok=True)   # deleted under a live agent: recreate
        path = os.path.join(self.workdir, "rx-%s.wav" % uuid.uuid4().hex[:8])
        process = subprocess.Popen(["pw-record", "--target", self.target, "--rate", str(RATE),
                                    "--channels", "1", "--format", "s16", path],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=_child_env())
        return {"process": process, "path": path, "pos": None, "started": time.monotonic()}

    @staticmethod
    def _data_start(handle):
        head = handle.read(4096)
        if head[:4] != b"RIFF" or head[8:12] != b"WAVE":
            return None
        at = 12
        while at + 8 <= len(head):
            size = struct.unpack_from("<I", head, at + 4)[0]
            if head[at:at + 4] == b"data":
                return at + 8
            at += 8 + size + (size & 1)
        return None

    def _read(self, rec):
        try:
            with open(rec["path"], "rb") as handle:
                if rec["pos"] is None:
                    rec["pos"] = self._data_start(handle)
                    if rec["pos"] is None:
                        return b""
                handle.seek(rec["pos"])
                data = handle.read()
        except OSError:
            return b""
        data = data[:len(data) // 2 * 2]
        rec["pos"] += len(data)
        return data

    def read(self):
        data = self._read(self.current)
        if self.next is None and (self.current["pos"] or 0) > ROTATE_BYTES:
            self.next = self._start()
        if self.next is not None:
            if self.next["process"].poll() is not None:
                self._stop(self.next)
                self.next = None
            else:
                fresh = self._read(self.next)
                if time.monotonic() - self.next["started"] >= OVERLAP_SECONDS and self.next["pos"] is not None:
                    self._stop(self.current)
                    self.current, self.next = self.next, None
                    data += fresh
        return data

    def alive(self):
        return self.current["process"].poll() is None

    def size(self):
        """Bytes in this recorder's files now."""
        total = 0
        for rec in (self.current, self.next):
            if rec is not None:
                try:
                    total += os.path.getsize(rec["path"])
                except OSError:
                    pass
        return total

    @staticmethod
    def _stop(rec):
        process = rec["process"]
        if process.poll() is None:
            process.send_signal(signal.SIGINT)
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill(); process.wait()
        try:
            os.remove(rec["path"])
        except OSError:
            pass

    def stop(self):
        for rec in (self.current, self.next):
            if rec is not None:
                self._stop(rec)


class PwPlayer:
    """Plays interleaved stereo i16 PCM into pcoip-virtual-out at unity."""
    def __init__(self, workdir, target="pcoip-virtual-out"):
        self.workdir, self.target = workdir, target
        self.volume_checked = 0.0
        self.volume_fixes = 0

    def play(self, pcm):
        import wave
        self.keep_unity()
        os.makedirs(self.workdir, mode=0o700, exist_ok=True)
        path = os.path.join(self.workdir, "tx-%s.wav" % uuid.uuid4().hex[:8])
        with wave.open(path, "wb") as out:
            out.setnchannels(2); out.setsampwidth(2); out.setframerate(RATE)
            out.writeframes(struct.pack("<%dh" % len(pcm), *pcm))
        try:
            subprocess.run(["pw-play", "--target", self.target, "--volume", "1.0", path],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=_child_env(),
                           timeout=30 + len(pcm) / 2 / RATE)
        finally:
            os.remove(path)

    def keep_unity(self):
        """The speaker's volume is applied to the samples the PCoIP agent encodes,
        so it must be 1.0 on both channels (the user chose to keep it there)."""
        if time.monotonic() - self.volume_checked < VOLUME_CHECK_SECONDS:
            return
        self.volume_checked = time.monotonic()
        try:
            dump = json.loads(subprocess.run(["pw-dump"], capture_output=True, text=True, timeout=10).stdout or "[]")
        except Exception:
            return
        for item in dump:
            info = item.get("info") or {}
            if (info.get("props") or {}).get("node.name") != self.target:
                continue
            params = (info.get("params") or {}).get("Props") or [{}]
            volumes = next((p for p in params if "channelVolumes" in p), params[0]).get("channelVolumes")
            if volumes and any(abs(v - 1.0) > 1e-6 for v in volumes):
                command = (["wpctl", "set-volume", str(item.get("id")), "1.0"] if shutil.which("wpctl") else
                           ["pw-cli", "set-param", str(item.get("id")), "Props", "{ channelVolumes: [ 1.0, 1.0 ] }"])
                subprocess.run(command, capture_output=True, timeout=10)
                self.volume_fixes += 1


def node_id(name):
    """PipeWire's id of the node called `name` (None if absent or unknown)."""
    try:
        dump = json.loads(subprocess.run(["pw-dump"], capture_output=True, text=True, timeout=10).stdout or "[]")
    except Exception:
        return None
    for item in dump:
        if ((item.get("info") or {}).get("props") or {}).get("node.name") == name:
            return item.get("id")
    return None


def pw_supports_raw():
    try:
        usage = subprocess.run([PW_PLAY, "--help"], capture_output=True, text=True, timeout=10)
        return "--raw" in usage.stdout + usage.stderr
    except Exception:
        return False


class StreamRecorder:
    """pcoip-virtual-in as a live stream, read as it arrives (no growing WAV):
    `pw-record --raw … -` to a pipe, where pw-cat has a raw mode (newer
    PipeWire; the workstation's 1.0.1 has none, so it uses PwRecorder).
    pw-record is restarted when it ends, or when nothing arrived for
    STALL_SECONDS and the PCoIP mic node was re-created (a PCoIP reconnect)."""
    waits = True

    def __init__(self, workdir, target="pcoip-virtual-in"):
        self.workdir, self.target = workdir, target
        self.chunks = queue.Queue()
        self.stopped = threading.Event()
        self.restarts = 0
        self.process = None
        self._start()
        self.thread = threading.Thread(target=self._run, daemon=True, name="pcoip-mcp-record")
        self.thread.start()

    def _start(self):
        self.node = node_id(self.target)
        self.process = subprocess.Popen([PW_RECORD, "--target", self.target, "--rate", str(RATE), "--channels", "1",
                                         "--format", "s16", "--raw", "-"],
                                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=_child_env())
        self.fd = self.process.stdout.fileno()
        self.last_data = self.checked = time.monotonic()

    def _close(self):
        process, self.process = self.process, None
        if process is None:
            return
        if process.poll() is None:
            process.send_signal(signal.SIGINT)
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill(); process.wait()
        process.stdout.close()

    def _restart(self):
        self._close()
        self.restarts += 1
        if not self.stopped.wait(1.0):
            self._start()

    def _run(self):
        while not self.stopped.is_set():
            try:
                if self.process is None:
                    self._restart()
                    continue
                ready, _, _ = select.select([self.fd], [], [], 0.2)
                data = os.read(self.fd, 1 << 16) if ready else b""
                now = time.monotonic()
                if data:
                    self.last_data = now
                    self.chunks.put(data)
                elif ready or self.process.poll() is not None:
                    self._restart()
                elif now - self.last_data > STALL_SECONDS and now - self.checked > STALL_SECONDS:
                    self.checked = now
                    if node_id(self.target) != self.node:
                        self._restart()
            except Exception:
                self._restart()

    def read(self):
        """Little-endian mono s16 received so far (waits up to 20 ms)."""
        try:
            parts = [self.chunks.get(timeout=0.02)]
        except queue.Empty:
            return b""
        while True:
            try:
                parts.append(self.chunks.get_nowait())
            except queue.Empty:
                return b"".join(parts)

    def alive(self):
        return self.process is not None and self.process.poll() is None

    def stop(self):
        self.stopped.set()
        self.thread.join(timeout=3)
        self._close()


class StreamPlayer(PwPlayer):
    """One `pw-play --raw -` for the agent's whole life, fed through its
    stdin with silence between messages, so no message pays for a player
    start-up or silence margins (raw mode only, as StreamRecorder). The pipe
    is kept about STREAM_AHEAD_SECONDS full (FIONREAD where it works on the
    write end - Linux - else by the clock), which is the added latency.
    Restarted if pw-play ends or the PCoIP speaker node is re-created
    (checked only while idle, never inside a message)."""
    streaming = True

    def __init__(self, workdir, target="pcoip-virtual-out"):
        super().__init__(workdir, target)
        self.pending = collections.deque()      # [bytes, offset, done event]
        self.lock = threading.Lock()
        self.stopped = threading.Event()
        self.restarts = self.underruns = 0
        self.process = None
        self._start()
        self.thread = threading.Thread(target=self._run, daemon=True, name="pcoip-mcp-play")
        self.thread.start()

    def _start(self):
        self.node = node_id(self.target)
        self.process = subprocess.Popen([PW_PLAY, "--target", self.target, "--volume", "1.0", "--rate", str(RATE),
                                         "--channels", "2", "--format", "s16", "--raw", "-"],
                                        stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                        env=_child_env())
        self.fd = self.process.stdin.fileno()
        self.idle_checked = time.monotonic()
        # Does FIONREAD tell what is unread on this end? (Linux: either end of
        # a pipe; macOS: 0 on a pipe's write end.) Else pace by the clock.
        ahead = int(STREAM_AHEAD_SECONDS * RATE) * 4
        self._write_all(bytes(ahead))
        self.written, self.clock = ahead, time.monotonic()
        self.fionread = bool(self._queued())

    def _write_all(self, data):
        view = memoryview(data)
        total = 0
        while total < len(view):
            n = os.write(self.fd, view[total:])
            if n <= 0:
                raise BrokenPipeError("pw-play pipe closed")
            total += n
        return total

    def _close(self):
        process, self.process = self.process, None
        if process is None:
            return
        try:
            process.stdin.close()
        except OSError:
            pass
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill(); process.wait()

    def _queued(self):
        """Bytes waiting in the pipe (None if the system cannot tell)."""
        try:
            import fcntl, termios
            value = array.array("i", [0])
            fcntl.ioctl(self.fd, termios.FIONREAD, value, True)
            return value[0]
        except Exception:
            return None

    def _run(self):
        ahead = int(STREAM_AHEAD_SECONDS * RATE) * 4
        chunk = RATE // 100 * 4                    # 10 ms
        while not self.stopped.is_set():
            try:
                if self.process is None or self.process.poll() is not None:
                    raise BrokenPipeError("pw-play ended")
                queued = self._queued() if self.fionread else None
                if queued is None:                     # pace by the clock instead
                    queued = max(0, self.written - int((time.monotonic() - self.clock) * RATE) * 4)
                room = ahead - queued
                if room < chunk // 2:
                    time.sleep(0.004)
                    continue
                with self.lock:
                    item = self.pending[0] if self.pending else None
                if item is None:
                    if queued == 0:
                        self.underruns += 1
                    if time.monotonic() - self.idle_checked > STALL_SECONDS:
                        self.idle_checked = time.monotonic()
                        if node_id(self.target) != self.node:
                            raise BrokenPipeError("speaker node re-created")
                    data = bytes(min(room, chunk) // 4 * 4)
                else:
                    data = item[0][item[1]:item[1] + room // 4 * 4]
                written = self._write_all(data)
                self.written += written
                if item is not None:
                    item[1] += written
                    if item[1] >= len(item[0]):
                        with self.lock:
                            self.pending.popleft()
                        item[2].set()
            except (OSError, RuntimeError):
                # Restart; a message cut short is played again from its start
                # (the Mac drops the repeated frames by sequence and keeps the START).
                self._close()
                self.restarts += 1
                with self.lock:
                    if self.pending:
                        self.pending[0][1] = 0
                if self.stopped.wait(1.0):
                    return
                try:
                    self._start()
                except Exception:
                    pass

    def enqueue(self, pcm):
        """Queue PCM behind what is playing; returns (done event, seconds of audio queued so far)."""
        self.keep_unity()
        data = struct.pack("<%dh" % len(pcm), *pcm)
        done = threading.Event()
        with self.lock:
            self.pending.append([data, 0, done])
            queued = sum(len(item[0]) - item[1] for item in self.pending) / 4 / RATE
        return done, queued

    def wait(self, ticket):
        done, queued = ticket
        if not done.wait(30 + queued):
            raise TimeoutError("the PCoIP speaker stream did not take the response")

    def play(self, pcm):
        self.wait(self.enqueue(pcm))

    def alive(self):
        return self.process is not None and self.process.poll() is None

    def stop(self):
        self.stopped.set()
        self.thread.join(timeout=3)
        self._close()


def make_io(workdir):
    """Streaming recorder and player when pw-cat has a raw mode, else the
    per-file ones. Never opens a trial recorder: on 2026-10-12 a short-lived
    extra pw-record on pcoip-virtual-in (a streaming probe) coincided with the
    PCoIP agent passing silence instead of the Mac's microphone data. Returns
    (recorder, player, route description)."""
    if not pw_supports_raw():
        return PwRecorder(workdir), PwPlayer(workdir), "files (pw-cat has no raw mode)"
    recorder = player = None
    try:
        recorder = StreamRecorder(workdir)
        player = StreamPlayer(workdir)
        return recorder, player, "stream-raw"
    except Exception as error:
        for part in (recorder, player):
            if part is not None:
                part.stop()
        return PwRecorder(workdir), PwPlayer(workdir), "files (raw stream failed: %s)" % error


_exit_hook = globals().get("_exit_hook", [])


def _tell_artist(text):
    """Houdini's status bar (never a modal dialog: the bridge must not wait on a click)."""
    try:
        import hdefereval
        import hou
        hdefereval.executeDeferred(lambda: hou.ui.setStatusMessage(text, severity=hou.severityType.Warning))
    except Exception:
        pass


def _running():
    """Agents running in this Houdini. Kept on sys, so a reloaded module (an
    update, or a live test loading new code) still finds the old ones: two
    agents would both record and answer."""
    return sys.__dict__.setdefault("_houdini_session_tools_pcoip_agents", [])


class Agent:
    def __init__(self, token, bridge=None, job_class=None, recorder=None, player=None, workdir=None,
                 session_probe=None):
        if not token or len(token) < 16:
            raise ValueError("a bridge token of at least 16 characters is required")
        self.token = token
        self.bridge, self.job_class = bridge, job_class
        self.own_bridge = bridge is None    # Session Tools' running bridge (not a stand-in)
        if self.bridge is None:
            from houdini_session_tools import bridge as session_bridge
            self.bridge, self.job_class = session_bridge._bridge, session_bridge.Job
            if self.bridge is None:
                raise RuntimeError("The Session Tools bridge is not running here")
            # As the relay poller does: studio rules apply to these commands.
            self.bridge.operations.is_studio = True
        # Local tmpfs, never Houdini's TMPDIR (the shared /var/tmp on the workstation) nor NFS: the
        # recorder's growing WAV is the receive path (artist 2026-10-15, option A).
        if workdir is None:
            self.orphans_removed = clean_orphans()
            workdir = tempfile.mkdtemp(prefix="pcoip-agent-", dir=workdir_parent())
            with open(os.path.join(workdir, OWNER_FILE), "w") as handle:
                json.dump({"pid": os.getpid(), "started": _process_start(os.getpid())}, handle)
        self.workdir = workdir
        # session_probe() names the running PCoIP session (session_server; a
        # stand-in in checks). With it the recorder runs only while a session
        # does, and starts SESSION_SETTLE_SECONDS after a session's server
        # appears: live 2026-10-12, a recorder already running when a session's
        # server started left that session's return path dead.
        self.session_probe = session_probe
        if recorder is None and player is None:
            sweep()                       # recorders/players left by earlier agents
            recorder, player, self.route = make_io(self.workdir)
            if session_probe is None and os.path.isdir("/proc"):
                self.session_probe = session_server
        else:
            self.route = "given"
        self.session = self.session_probe() if self.session_probe else None
        self.session_restarts = 0
        self.recorder_restarts = 0
        self.mic_checked = None              # the session whose microphone pipe was checked
        self.mic_suspect = None              # (session, first seen dead) awaiting the second check
        self.needs_reconnect = None          # the session found dead (audio restarted; reconnect PCoIP)
        self.audio_resets = 0
        self.recorder = recorder or PwRecorder(self.workdir)
        self.player = player or PwPlayer(self.workdir)
        self.instance = uuid.uuid4().hex
        self.stream = StreamReader()
        self.assembler = Assembler(reorder=True)
        self.commands = queue.Queue()
        self.forwarded_commands = queue.Queue()
        self.responses = queue.Queue()
        self.sequence = secrets.randbelow(0x10000)
        self.stopped = threading.Event()
        self.counts = {"commands": 0, "responses": 0, "bad_token": 0, "undecodable": 0, "errors": 0,
                       "repeats_resent": 0, "repeats_pending": 0, "repeats_ignored": 0, "repeats_deferred": 0,
                       "replays": 0, "replayed_frames": 0, "dense_messages": 0, "sign_messages": 0,
                       "dropped": 0, "drop_requests": 0, "too_large": 0}
        # Response ids being sent -> when a silence repeat may be answered
        # again (infinity while queued or playing); ids to send once more
        # when their current playback ends (a repeat after a gap).
        self.sending = {}
        self.resend_after = set()
        # Replies the Mac gave up on ("_drop", 2026-11-05): not played, not resent. A stuck capture's reply and its
        # resends had held the one audio line for minutes, so every later command timed out too.
        self.dropped = collections.OrderedDict()
        self.binary_ids = {}                 # command id -> it arrived binary
        self.dense_ids = {}                  # command id -> its app reads the dense coding
        self.packed_ids = {}                 # command id -> its Mac reads packed replies (T51)
        self.sent_frames = collections.OrderedDict()   # sequence -> frame bytes, oldest first
        self.last_replay = (None, 0.0)
        self.sending_lock = threading.Lock()
        self.recorder_lock = threading.Lock()
        self.last_error = None
        self.started_at = time.monotonic()
        loops = (self._receive, self._execute, self._execute_forwarded, self._send) + ((self._watch_session,) if self.session_probe else ())
        self.threads = [threading.Thread(target=self._guard, args=(loop,), daemon=True, name="pcoip-mcp-" + loop.__name__)
                        for loop in loops]

    def start(self):
        for other in list(_running()):
            if other is not self:
                other.stop()
        _running().append(self)
        if not _exit_hook:                # Houdini exiting stops the agent: recorder ended, workdir removed
            atexit.register(stop)
            _exit_hook.append(True)
        for thread in self.threads:
            thread.start()
        return self.status()

    def stop(self):
        if self in _running():
            _running().remove(self)
        self.stopped.set()
        for thread in self.threads:
            if thread is not threading.current_thread():
                thread.join(timeout=5)
        if self.recorder is not None:
            self.recorder.stop()
        if hasattr(self.player, "stop"):
            self.player.stop()
        if self.route != "given":
            sweep()                       # anything of ours still running
        shutil.rmtree(self.workdir, ignore_errors=True)

    def status(self):
        return {"agent": AGENT_VERSION, "instance": self.instance, "running": not self.stopped.is_set(),
                "uptime_seconds": round(time.monotonic() - self.started_at, 1),
                "threads": [t.is_alive() for t in self.threads],
                "recording": self.recorder is not None and getattr(self.recorder, "alive", lambda: True)(),
                "session": self.session[0] if self.session else None,
                "session_restarts": self.session_restarts, "recorder_restarts": self.recorder_restarts,
                "audio_resets": self.audio_resets, "needs_reconnect": bool(self.needs_reconnect),
                "route": self.route, "record_restarts": getattr(self.recorder, "restarts", 0),
                "play_restarts": getattr(self.player, "restarts", 0),
                "play_underruns": getattr(self.player, "underruns", 0),
                "frames": self.stream.frames, "crc_failures": self.stream.crc_failures,
                "messages": self.assembler.messages, "gaps": self.assembler.gaps,
                "repeats": self.assembler.repeats, "volume_fixes": getattr(self.player, "volume_fixes", 0),
                "queued_commands": self.commands.qsize(), "queued_responses": self.responses.qsize(),
                "counts": dict(self.counts), "last_error": self.last_error}

    def _guard(self, loop):
        while not self.stopped.is_set():
            try:
                loop()
                return
            except Exception as error:  # Keep the agent up; report the last failure.
                self.counts["errors"] += 1
                self.last_error = "%s: %s: %s" % (loop.__name__, type(error).__name__, error)
                self.stopped.wait(1)

    # --- receive -----------------------------------------------------------
    def _receive(self):
        while not self.stopped.is_set():
            with self.recorder_lock:
                recorder = self.recorder
            data = recorder.read() if recorder is not None else b""
            now = time.monotonic()
            lines = []
            with self.recorder_lock:
                if self.recorder is recorder:
                    for value in self.stream.push(data):
                        lines += self.assembler.push(value, now)
                    lines += self.assembler.poll(now)
            for line in lines:
                self._handle(line)
            if not data and not getattr(recorder, "waits", False):
                self.stopped.wait(0.02)

    # --- the PCoIP session ----------------------------------------------------
    def _watch_session(self):
        """Keep the recorder to the PCoIP session: none while no session runs,
        stopped at once when a session's server changes, started again once it
        has run SESSION_SETTLE_SECONDS."""
        changed = time.monotonic()
        if self.session is None:
            self._stop_recorder()         # no session yet: start with the next one
        while not self.stopped.is_set():
            current = self.session_probe()
            if current != self.session:
                self._stop_recorder()
                self.session, changed = current, time.monotonic()
                self.needs_reconnect = None
            problem = self._recorder_problem() if current is not None and current == self.session else None
            if problem:
                # Never left dead or growing: restarted after RECORDER_RETRY_SECONDS (2026-10-19).
                self._stop_recorder()
                self.recorder_restarts += 1
                self.last_error = "recorder: %s; restarting" % problem
                changed = time.monotonic() - SESSION_SETTLE_SECONDS + RECORDER_RETRY_SECONDS
            if (current is not None and self.recorder is None
                    and time.monotonic() - changed >= SESSION_SETTLE_SECONDS):
                new_rec = StreamRecorder(self.workdir) if self.route == "stream-raw" else PwRecorder(self.workdir)
                with self.recorder_lock:
                    self.recorder = new_rec
                self.session_restarts += 1
            if (current is not None and self.recorder is not None and self.mic_checked != current
                    and self.route != "given"
                    and time.monotonic() - changed >= SESSION_SETTLE_SECONDS + MIC_PIPE_CHECK_SECONDS):
                # Dead at two checks MIC_PIPE_CHECK_SECONDS apart before anything is restarted: a false
                # positive would break a working session.
                if not pipe_dead(current[0], mic_pipe()):
                    self.mic_checked, self.mic_suspect = current, None
                elif self.mic_suspect is None or self.mic_suspect[0] != current:
                    self.mic_suspect = (current, time.monotonic())
                elif time.monotonic() - self.mic_suspect[1] >= MIC_PIPE_CHECK_SECONDS:
                    self.mic_checked, self.mic_suspect = current, None
                    self._reset_audio(current)
            self.stopped.wait(0.25)

    def _reset_audio(self, session):
        """A dead session (F93): restart the user's audio services and ask for one new PCoIP session."""
        try:
            done = subprocess.run(AUDIO_RESTART, capture_output=True, text=True, timeout=30)
            outcome = "restarted" if done.returncode == 0 else "restart failed: %s" % (done.stderr or "").strip()[-200:]
        except Exception as error:
            outcome = "restart failed: %s" % error
        self.audio_resets += 1
        self.needs_reconnect = session
        self.last_error = "microphone pipe never opened by PCoIP session %s; audio %s; reconnect PCoIP" % (
            session[0], outcome)
        _tell_artist(RECONNECT if outcome == "restarted" else self.last_error)

    def _recorder_problem(self):
        """Why the running recorder must be restarted (it exited, or its files outgrew the cap), or None."""
        lock = getattr(self, "recorder_lock", None)
        if lock is not None:
            with lock:
                recorder = self.recorder
        else:
            recorder = self.recorder
        if recorder is None:
            return None
        if isinstance(recorder, StreamRecorder):
            if not recorder.thread.is_alive():
                return "stream recorder thread exited"
            return None
        if not isinstance(recorder, PwRecorder):
            return None
        if not recorder.alive():
            code = recorder.current["process"].poll()
            try:
                free = shutil.disk_usage(self.workdir).free >> 20
            except OSError:
                free = None
            return "pw-record exited (code %s; %s MB free in %s)" % (code, free, self.workdir)
        if recorder.size() > MAX_RECORDING_BYTES:
            return "recording passed %d MB (its reader stalled)" % (MAX_RECORDING_BYTES >> 20)
        return None

    def _stop_recorder(self):
        with self.recorder_lock:
            recorder, self.recorder = self.recorder, None
            self.stream = StreamReader()      # a partial frame cannot continue
        if recorder is not None:
            recorder.stop()
        sweep(names=(b"pw-record",))

    def _handle(self, line):
        if line.startswith(b"!resend "):
            self._replay(line)
            return
        binary = isinstance(line, Binary)
        try:
            command = decode_message(line)
            if not isinstance(command, dict):
                raise ValueError("not an object")
        except Exception:
            self.counts["undecodable"] += 1
            return
        if not secrets.compare_digest(str(command.get("token", "")), self.token):
            self.counts["bad_token"] += 1
            return
        self.counts["commands"] += 1
        method, request_id = command.get("method"), str(command.get("id") or uuid.uuid4().hex)
        self._stamp("arrived_at", request_id)         # phase timings: the first arrival counts
        # Answer the way the command came (a Mac that sends binary reads it).
        with self.sending_lock:
            self.binary_ids[request_id] = binary
            self.dense_ids[request_id] = "dense" in (command.get("accept") or [])
            self.packed_ids[request_id] = binary and "packed" in (command.get("accept") or [])
            for kept in (self.binary_ids, self.dense_ids, self.packed_ids):
                while len(kept) > 1000:
                    kept.pop(next(iter(kept)))
        params = command.get("params") or {}
        if method == "_drop":                  # no reply: the Mac is no longer waiting for these ids
            self._drop([str(i) for i in params.get("ids") or []])
            return
        if method == "bridge_ping":
            self._respond(request_id, {"ok": True, "result": self.status()})
        elif method == "request_status":
            try:
                result = self.bridge.request_status(**params)
                self._respond(request_id, {"ok": True, "result": result})
            except Exception as error:
                self._respond(request_id, self._error(error, method))
        elif (off_thread := __import__('houdini_session_tools.extensions', fromlist=['off_thread_handler']).off_thread_handler(method)) is not None:
            # Answered directly on this thread so it works while Houdini is busy.
            try:
                self._respond(request_id, {"ok": True, "result": off_thread(**params)})
            except Exception as error:
                self._respond(request_id, self._error(error, method))
        elif method in CLIPS:
            self._respond(request_id, {"ok": False, "error": {"type": "PermissionError", "message": CLIP_REFUSAL}})
        elif method in CAPTURES and not self.packed_ids.get(request_id):
            self._respond(request_id, {"ok": False, "error": {"type": "PermissionError", "message":
                "Studio screenshots need a Mac that reads packed replies (Session Tools T51 or later)"}})
        elif self._repeat(request_id, command.get("retry")):
            return
        else:
            # Registered on arrival, so request_status knows it while it waits.
            job = self.job_class({"id": request_id, "method": method, "params": params})
            job.deadline = time.monotonic() + JOB_WAIT_SECONDS
            job.route = "pcoip"               # T52: studio screenshots are allowed on this route
            if self.packed_ids.get(request_id):
                job.reply = "packed"          # nothing leaves the session: no relay caps (T51)
            if hasattr(self.bridge, "remember"):
                self.bridge.remember(job)
            if self._forwarder_for(method) is not None:
                self.forwarded_commands.put(job)
            else:
                self.commands.put(job)

    def _replay(self, line):
        """The Mac's app lost frames: "!resend FIRST END" (END exclusive, or
        "-" for everything sent since). Replays the frames kept, with their
        sequences, so the app fills the hole without asking for the whole
        message again. No token needed: it only repeats what was played."""
        try:
            parts = line.decode("ascii").split()
            first = int(parts[1]) & 0xffff
            end = None if parts[2] == "-" else int(parts[2]) & 0xffff
        except (ValueError, IndexError, UnicodeDecodeError):
            self.counts["undecodable"] += 1
            return
        now = time.monotonic()
        if self.last_replay[0] == (first, end) and now - self.last_replay[1] < 0.3:
            return                              # the same request twice in a row
        self.last_replay = ((first, end), now)
        with self.sending_lock:
            end = self.sequence if end is None else end
            count = (end - first) & 0xffff
            frames = [self.sent_frames[(first + n) & 0xffff] for n in range(min(count, SENT_FRAMES))
                      if (first + n) & 0xffff in self.sent_frames]
        self.counts["replays"] += 1
        self.counts["replayed_frames"] += len(frames)
        if frames:
            self.responses.put({"_frames": frames})

    def _drop(self, ids):
        with self.sending_lock:
            for request_id in ids:
                self.dropped[request_id] = time.monotonic()
                self.resend_after.discard(request_id)
                self.sending.pop(request_id, None)
            while len(self.dropped) > 1000:
                self.dropped.popitem(last=False)
            dropped_ids = set(self.dropped)
        kept = []
        while True:                              # replies queued but not yet playing
            try:
                value = self.responses.get_nowait()
            except queue.Empty:
                break
            if value.get("id") in dropped_ids and "_frames" not in value:
                self.counts["dropped"] = self.counts.get("dropped", 0) + 1
            else:
                kept.append(value)
        for value in kept:
            self.responses.put(value)
        self.counts["drop_requests"] = self.counts.get("drop_requests", 0) + 1

    def _repeat(self, request_id, retry=None):
        """A command id seen before (by this agent or an earlier one in this
        Houdini) is never run again; returns True when it was a repeat."""
        with self.sending_lock:
            if request_id in self.dropped:
                self.counts["repeats_ignored"] += 1
                return True
            until = self.sending.get(request_id)
            if until == float("inf") and retry == "gap":
                self.resend_after.add(request_id)    # the gap may have hit it: again afterwards
                self.counts["repeats_deferred"] += 1
                return True
            if until is not None and (until == float("inf") or (retry != "gap" and time.monotonic() < until)):
                self.counts["repeats_ignored"] += 1  # its response is on its way
                return True
        try:
            known = self.bridge.request_status(request_id=request_id)
        except Exception:
            known = None
        if not isinstance(known, dict) or known.get("status", "unknown") == "unknown":
            return False
        if "response" in known:
            self.counts["repeats_resent"] += 1
            self._respond(request_id, known["response"], resent=True)
        else:
            self.counts["repeats_pending"] += 1
            self.responses.put({"id": request_id, "instance": self.instance, "agent": AGENT_VERSION, "caps": CAPS,
                                "pending": {"status": known.get("status"), "age_seconds": known.get("age_seconds")}})
        return True

    # --- execute -----------------------------------------------------------
    def _execute(self):
        while not self.stopped.is_set():
            try:
                job = self.commands.get(timeout=0.2)
            except queue.Empty:
                continue
            command = job.request
            try:
                self.bridge.jobs.put_nowait(job)
                while not job.done.wait(0.2):
                    if self.stopped.is_set() or not self._bridge_current():
                        job.cancelled = True
                        if job.status != "running" or not self._bridge_current():
                            raise ConnectionError("Session Tools stopped before the command finished; "
                                                  "inspect the scene before retrying")
                response = job.response
            except Exception as error:
                response = self._error(error, command["method"])
            self._respond(command["id"], response)

    def _forwarder_for(self, method):
        if not isinstance(method, str):
            return None
        from . import extensions
        for prefix, dispatcher in extensions.agent_forwarders().items():
            if method.startswith(prefix):
                return dispatcher
        return None

    def _execute_forwarded(self):
        """Forward extension-registered non-UI-thread commands (e.g. external DCC bridges)."""
        while not self.stopped.is_set():
            try:
                job = self.forwarded_commands.get(timeout=0.2)
            except queue.Empty:
                continue
            command = job.request
            try:
                dispatcher = self._forwarder_for(command.get("method"))
                if job.cancelled or time.monotonic() > job.deadline:
                    response = {"ok": False, "error": {"type": "TimeoutError",
                                "message": "Forwarded request expired before execution; nothing ran"}}
                    job.finish(response, "expired")
                elif dispatcher is None:
                    response = {"ok": False, "error": {"type": "ValueError",
                                "message": f"No forwarder registered for {command.get('method')!r}"}}
                    job.finish(response)
                else:
                    job.status = "running"
                    root = getattr(self.bridge, "root", None)
                    response = dispatcher(
                        root,
                        command["method"],
                        command.get("params") or {},
                        request_id=command["id"],
                        reply_mode=getattr(job, "reply", "limited"),
                        route=getattr(job, "route", None),
                    )
                    job.finish(response)
            except Exception as error:
                response = self._error(error, command["method"])
                job.finish(response)
            self._respond(command["id"], response)

    def _bridge_current(self):
        if not self.own_bridge:
            return True   # a stand-in bridge (offline tests)
        try:
            from houdini_session_tools import bridge as session_bridge
        except ImportError:
            return True   # the offline self-test's stand-in bridge
        return session_bridge._bridge is self.bridge

    @staticmethod
    def _error(error, method):
        try:
            from houdini_session_tools.errors import error_details
            return {"ok": False, "error": error_details(error, method)}
        except ImportError:
            return {"ok": False, "error": {"type": type(error).__name__, "message": str(error), "method": method}}

    # --- send --------------------------------------------------------------
    def _respond(self, request_id, response, resent=False):
        with self.sending_lock:
            if request_id in self.dropped:          # finished after the Mac gave up: nothing to play
                self.counts["dropped"] = self.counts.get("dropped", 0) + 1
                return
            self.sending[request_id] = float("inf")
        self._stamp("ready_at", request_id, again=True)
        value = {"id": request_id, "instance": self.instance, "agent": AGENT_VERSION, "caps": CAPS,
                 "response": response}
        if resent:
            value["resent"] = True
        self.responses.put(value)

    def _stamp(self, store, request_id, again=False):
        """Note when a command arrived / its reply was ready (bounded; agents built without __init__ in checks)."""
        lock = self.__dict__.get("sending_lock")
        if lock is not None:
            lock.acquire()
        try:
            kept = self.__dict__.setdefault(store, collections.OrderedDict())
            if again or request_id not in kept:
                kept[request_id] = time.monotonic()
                kept.move_to_end(request_id)
            while len(kept) > 1000:
                kept.popitem(last=False)
        finally:
            if lock is not None:
                lock.release()

    def _timing(self, value, now):
        """Phase timings carried with a reply (2026-11-05): arrival → reply ready (the main-thread wait and the
        execution are inside it, as queue_seconds and execution_seconds) and how long the ready reply waited for
        the speaker behind other replies. The Mac takes these off its roundtrip to get the link's own time."""
        lock = self.__dict__.get("sending_lock")
        if lock is not None:
            lock.acquire()
        try:
            arrived = self.__dict__.get("arrived_at", {}).get(value["id"])
            ready = self.__dict__.get("ready_at", {}).get(value["id"])
        finally:
            if lock is not None:
                lock.release()
        if arrived is None or ready is None:
            return
        value["timing"] = {"agent_seconds": round(now - arrived, 4), "speaker_wait_seconds": round(now - ready, 4)}

    def _frames_for(self, value):
        """One message's frames in the form its command came (binary or a
        line) and its coding (dense or sign bits), kept for "!resend"."""
        with self.sending_lock:
            binary = self.binary_ids.get(value["id"], False)
            dense = self.dense_ids.get(value["id"], False)
            packed = binary and self.packed_ids.get(value["id"], False)
        message = self._encode(value, binary, packed)
        if len(message) > MAX_REPLY:
            self.counts["too_large"] = self.counts.get("too_large", 0) + 1
            size = len(message)
            value = dict(value, response={"ok": False, "error": {"type": "ValueError", "message": (
                "The reply is %.1f MB on the air; the PCoIP link carries at most %.1f MB per reply (about %d s "
                "of audio). Return less, or fetch it in slices." % (size / 1e6, MAX_REPLY / 1e6, MAX_REPLY // 23000))}})
            message = self._encode(value, binary, packed)
        start_seq = self.sequence
        if binary:
            frames, next_seq = message_frames(message, start_seq, CHUNK, binary=True)
        else:
            frames, next_seq = message_frames(message + b"\n", start_seq, CHUNK)
        with self.sending_lock:
            for n, data in enumerate(frames):
                self.sent_frames[(start_seq + n) & 0xffff] = data
                self.sent_frames.move_to_end((start_seq + n) & 0xffff)
            while len(self.sent_frames) > SENT_FRAMES:
                self.sent_frames.popitem(last=False)
            self.sequence = next_seq
        return dense, frames

    @staticmethod
    def _encode(value, binary, packed):
        """Packed (T51) for Macs that read it; else zlib JSON with arrays as lists."""
        if packed:
            return packed_codec.encode(value)
        if packed_codec.contains_packed(value):
            value = packed_codec.to_plain(value)
        return encode_binary(value) if binary else encode_message(value)

    def _is_dropped(self, request_id):
        with self.sending_lock:
            return request_id in self.dropped

    def _send(self):
        while not self.stopped.is_set():
            try:
                batch = [self.responses.get(timeout=0.2)]
            except queue.Empty:
                continue
            while True:   # everything ready goes in one pass
                try:
                    batch.append(self.responses.get_nowait())
                except queue.Empty:
                    break
            # Replays and pending notes go ahead of queued full responses (FIFO within each tier).
            batch.sort(key=lambda v: 0 if ("_frames" in v or "pending" in v) else 1)
            sent_count = 0
            try:
                taken = time.monotonic()
                streaming = getattr(self.player, "streaming", False)
                for value in batch:
                    req_id = None if "_frames" in value else value.get("id")
                    if req_id is not None and self._is_dropped(req_id):
                        self.counts["dropped"] = self.counts.get("dropped", 0) + 1
                        continue
                    if "response" in value and "_frames" not in value:
                        self._timing(value, taken)
                    if "_frames" in value:          # a replay: the frames as first sent
                        dense, frame_list = True, value["_frames"]
                    else:
                        dense, frame_list = self._frames_for(value)
                    aborted = False
                    if streaming:
                        # Encoded and queued a piece at a time (at most 2 pieces in flight so
                        # encoding overlaps airtime, while "_drop" aborts within ~1 piece).
                        prev = None
                        for at in range(0, len(frame_list), PIECE_FRAMES):
                            if req_id is not None and self._is_dropped(req_id):
                                aborted = True
                                break
                            piece = frame_list[at:at + PIECE_FRAMES]
                            ticket = self.player.enqueue(pcm_for_frames(piece, lead=0, preamble=STREAM_PREAMBLE_FRAMES,
                                                                        dense=dense)[0])
                            if prev is not None:
                                self.player.wait(prev)
                            prev = ticket
                        if prev is not None:
                            self.player.wait(prev)
                    else:
                        chunk_frames = PIECE_FRAMES * 2
                        for at in range(0, len(frame_list), chunk_frames):
                            if req_id is not None and self._is_dropped(req_id):
                                aborted = True
                                break
                            piece = frame_list[at:at + chunk_frames]
                            self.player.play(pcm_for_frames(piece, dense=dense)[0])
                    if aborted:
                        self.counts["dropped"] = self.counts.get("dropped", 0) + 1
                        continue
                    self.counts["dense_messages" if dense else "sign_messages"] += 1
                    if "_frames" not in value:
                        sent_count += 1
            finally:
                now = time.monotonic()
                again = []
                with self.sending_lock:
                    for value in batch:
                        if "response" in value and "_frames" not in value:
                            req_id = value["id"]
                            if req_id in self.dropped:
                                self.sending.pop(req_id, None)
                                self.resend_after.discard(req_id)
                                continue
                            self.sending[req_id] = now + RESEND_HOLD_SECONDS
                            if req_id in self.resend_after:
                                self.resend_after.discard(req_id)
                                again.append(value)
                    for key in [k for k, until in self.sending.items() if until < now - 60]:
                        del self.sending[key]
                for value in again:
                    self.counts["repeats_resent"] += 1
                    self._respond(value["id"], value["response"], resent=True)
            self.counts["responses"] += sent_count


AGENT = None


def load_token():
    from .relay import config_path
    path = config_path('pcoip')
    try:
        token = json.loads(path.read_text())['token']
    except (OSError, ValueError, KeyError):
        raise RuntimeError('The PCoIP relay is not set up on this machine (%s). Run scripts/pcoip_bootstrap.py '
                           'on the Mac once, with the relay connected.' % path) from None
    if not isinstance(token, str) or len(token) < 16:
        raise RuntimeError('The PCoIP relay token in %s is invalid' % path)
    return token


def save_token(token):
    from .relay import config_path
    if not isinstance(token, str) or len(token) < 16:
        raise ValueError('a bridge token of at least 16 characters is required')
    path = config_path('pcoip')
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = "%s.tmp.%d.%d" % (path, os.getpid(), threading.get_ident())
    descriptor = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(descriptor, 'w') as stream:
            json.dump({'token': token}, stream)
        os.replace(tmp, str(path))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return str(path)


def start(root=None, token=None):
    """Start (or restart) the agent in this Houdini, and the bridge it feeds if it is
    not running (the relay is not needed); returns its status."""
    global AGENT
    from . import bridge
    token = token or load_token()
    stop()
    if bridge._bridge is None:
        if root is None:
            raise RuntimeError('The Session Tools bridge is not running and no checkout root was given')
        bridge.start(root)
    AGENT = Agent(token)
    return AGENT.start()


def stop():
    """Stop this module's agent and any other left running in this Houdini."""
    global AGENT
    stopped = bool(_running()) or AGENT is not None
    for agent in list(_running()) + ([AGENT] if AGENT is not None else []):
        agent.stop()
    AGENT = None
    return stopped


def status():
    return AGENT.status() if AGENT is not None else {"running": False}


# --- offline self-test -------------------------------------------------------
def selftest():
    """The whole loop without Houdini or PipeWire: the Mac's return-path frames
    (as rust/src/audio.rs l16::Sender makes them, with a startup burst of
    repeats and reordering) -> agent -> a stand-in Session Tools bridge ->
    response PCM -> the encoder model -> ADPCM packets cut at an arbitrary
    offset -> the Mac's reader and message assembler."""
    import random
    from .pcoip_protocol import Reader, packetize, pcm_for_frames as _pcm

    class Job:
        def __init__(self, request):
            self.request, self.id = request, request["id"]
            self.done, self.cancelled, self.status, self.response = threading.Event(), False, "queued", None
            self.deadline = time.monotonic() + 90

    class FakeBridge:
        def __init__(self):
            self.jobs, self.results = queue.Queue(), {}
            threading.Thread(target=self.run, daemon=True).start()

        def remember(self, job):
            self.results[job.id] = job

        def request_status(self, request_id):
            job = self.results.get(request_id)
            return {"request_id": request_id, "status": job.status if job else "unknown"}

        def run(self):
            while True:
                job = self.jobs.get()
                job.status = "running"
                method, params = job.request["method"], job.request["params"]
                result = {"echo": params, "method": method, "big": "%x" % random.getrandbits(4 * 6000)}
                job.response = {"ok": True, "result": result, "timings": {"execution_seconds": 0.001}}
                job.status = "complete"; job.done.set()

    class FakeRecorder:
        def __init__(self):
            self.chunks = queue.Queue()

        def read(self):
            try:
                return self.chunks.get(timeout=0.01)
            except queue.Empty:
                return b""

        def stop(self):
            pass

    class FakePlayer:
        """The agent's PCM through the encoder model to ADPCM codes, read by
        the Mac's reader (frames) and assembled (in order, like Messages)."""
        def __init__(self):
            self.lines, self.reader, self.assembler, self.offset = [], Reader(), Assembler(), 0
            self.dense = DenseReader()      # the app reads both codings

        def play(self, pcm):
            from .pcoip_protocol import Encoder
            left, right = Encoder(), Encoder()
            lc = [left.encode(s) for s in pcm[0::2]]
            rc = [right.encode(s) for s in pcm[1::2]]
            assert not left.clamped and not right.clamped
            self.offset = (self.offset + 98) % 240     # even: the agent's packets hold whole code pairs
            for packet in packetize(lc, rc, offset=self.offset or 2):
                for value in self.reader.push(packet) + self.dense.push(packet):
                    self.lines += self.assembler.push(value)

    token = secrets.token_urlsafe(24)
    recorder, player = FakeRecorder(), FakePlayer()
    agent = Agent(token, bridge=FakeBridge(), job_class=Job, recorder=recorder, player=player,
                  workdir=tempfile.mkdtemp(prefix="pcoip-mcp-test-"))
    agent.start()

    sequence = 54321

    def mac_send(command, shuffle=False, binary=False):
        nonlocal sequence
        if binary:
            frames, sequence = message_frames(encode_binary(command), sequence, 950, binary=True)
        else:
            frames, sequence = message_frames(encode_message(command) + b"\n", sequence, 950)
        packets = [f + bytes(960 - len(f)) for f in frames]
        if shuffle and len(packets) > 3:   # the measured startup burst
            packets = [packets[0], packets[0], packets[2], packets[1], packets[1]] + packets[2:]
        for packet in packets:
            recorder.chunks.put(packet)

    pad = "%x" % random.getrandbits(4 * 9000)
    mac_send({"token": token, "id": "r1", "method": "get_context", "params": {"pad": pad}}, shuffle=True)
    mac_send({"token": "wrong-token-xxxxxxxxxxxx", "id": "r2", "method": "edit", "params": {}})
    mac_send({"token": token, "id": "r3", "method": "capture_houdini", "params": {}})
    mac_send({"token": token, "id": "r4", "method": "bridge_ping", "params": {}}, binary=True)
    mac_send({"token": token, "id": "r5", "method": "request_status", "params": {"request_id": "r1"}})
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline and len(player.lines) < 4:
        time.sleep(0.05)
    # "!resend FIRST -": everything sent so far is played again, same sequences.
    sent = len(agent.sent_frames)
    first_sent = next(iter(agent.sent_frames))
    replay_line = b"!resend %d -\n" % first_sent
    frames, sequence = message_frames(replay_line, sequence, 950)
    for f in frames:
        recorder.chunks.put(f + bytes(960 - len(f)))
    while time.monotonic() < deadline and agent.counts["replayed_frames"] < sent:
        time.sleep(0.05)
    while time.monotonic() < deadline and len(player.lines) < 8:
        time.sleep(0.05)
    assert agent.counts["replays"] == 1 and agent.counts["replayed_frames"] == sent, agent.counts
    assert sorted(player.lines[4:]) == sorted(player.lines[:4]), "the replay carries the same messages"
    agent.stop()
    got = {value["id"]: value["response"] for value in map(decode_message, player.lines)}
    assert set(got) == {"r1", "r3", "r4", "r5"}, (sorted(got), agent.status())
    assert got["r1"]["ok"] and got["r1"]["result"]["echo"] == {"pad": pad}
    assert got["r3"]["error"]["type"] == "PermissionError"
    assert got["r4"]["result"]["agent"] == AGENT_VERSION
    kinds = {decode_message(line)["id"]: isinstance(line, Binary) for line in player.lines}
    assert kinds == {"r1": False, "r3": False, "r4": True, "r5": False}, kinds   # answered as asked
    assert got["r5"]["result"]["status"] in ("complete", "running", "queued")
    status = agent.status()
    assert status["counts"]["bad_token"] == 1 and status["repeats"] >= 2, status
    print("ok: 5 commands (one with a startup burst of repeats/reordering, one with a wrong token),")
    print("    a \"!resend\" replay of all %d frames sent," % sent)
    print("    4 responses through the encoder model and the Mac reader; status:",
          {k: status[k] for k in ("frames", "messages", "gaps", "repeats", "counts")})


if __name__ == "__main__":
    import sys
    if sys.argv[1:] == ["--selftest"]:
        selftest()
    else:
        print(__doc__)
