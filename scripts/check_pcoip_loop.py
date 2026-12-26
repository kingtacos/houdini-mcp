"""Offline end-to-end check of the PCoIP studio transport (2026-10-12).

pcoip.call -> (stand-in for the Rust PCoIP app: its rx/tx files, then its
socket with the `!caps dense` greeting; one frame per 960-byte L16 packet) ->
pcoip_agent.Agent with a stand-in bridge -> response PCM -> encoder model ->
agent packets with state headers -> the app's sign and dense readers and a
mirror of its frame recovery -> pcoip.call's result. Checks: binary messages,
dense coding, a lost command / response / frame (re-ask by id, `!gap`,
"!resend" replays) each answered with the command run once, pending notes,
and client.call_connection with the switch on pcoip. No Houdini, PipeWire or app.

    python3 scripts/check_pcoip_loop.py
"""
import os
import queue
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["RUST_PCOIP_SUPPORT"] = tempfile.mkdtemp(prefix="pcoip-support-")

import houdini_session_tools.pcoip_agent as agent_module  # noqa: E402
import houdini_session_tools.pcoip as mac  # noqa: E402
import houdini_session_tools.relay as relay_module  # noqa: E402
from houdini_session_tools.pcoip_protocol import (Assembler, DenseReader, Encoder, Reader, message_frames,  # noqa: E402
                                                  packetize)


def isolate():
    """Every file this check touches in a fresh temporary folder (never .runtime)."""
    directory = tempfile.mkdtemp(prefix="pcoip-check-")
    os.environ["RUST_PCOIP_SUPPORT"] = directory
    for name in ("TX", "RX", "SOCKET"):
        setattr(mac, name, os.path.join(directory, os.path.basename(getattr(mac, name))))
    mac.AGENT = os.path.join(directory, "pcoip_agent.json")
    mac.TRANSPORT = os.path.join(directory, "studio_transport")
    relay_module.config_path = lambda role: __import__("pathlib").Path(directory) / (role + ".json")


isolate()


class Job:
    def __init__(self, request):
        self.request, self.id = request, request["id"]
        self.done, self.cancelled, self.status, self.response = threading.Event(), False, "queued", None
        self.deadline = time.monotonic() + 90


class Bridge:
    def __init__(self):
        self.jobs, self.results = queue.Queue(), {}
        self.runs = {}
        threading.Thread(target=self.run, daemon=True).start()

    def remember(self, job):
        self.results[job.id] = job

    def request_status(self, request_id):
        job = self.results.get(request_id)
        value = {"request_id": request_id, "status": job.status if job else "unknown"}
        if job is not None and job.done.is_set():
            value["response"] = job.response
        return value

    def run(self):
        while True:
            job = self.jobs.get()
            job.status = "running"
            method, params = job.request["method"], job.request["params"]
            self.runs[job.id] = self.runs.get(job.id, 0) + 1
            if method == "slow" or "sleep" in params:
                time.sleep(params.get("seconds", params.get("sleep", 4)))
            if method == "fail":
                job.response = {"ok": False, "error": {"type": "ValueError", "message": "asked to fail"}}
            else:
                job.response = {"ok": True, "result": {"method": method, "params": params,
                                                       "scene_nodes": ["/obj/node%d" % n for n in range(500)]},
                                "timings": {"execution_seconds": 0.002}, "scene": "test.hip"}
            job.status = "complete"
            job.done.set()


class Recovering:
    """Mirror of rust/src/audio.rs Messages with frame recovery on: frames
    after a hole are held and the hole asked for ("!resend FIRST END"); a
    stalled tail is asked for open-ended ("!resend FIRST -"); unanswered
    holes are asked again after 1 s and given up after 3.5 s (a gap, which
    the in-order assembler inside sees and counts)."""
    STALL, RETRY, GIVE_UP = 0.3, 1.0, 3.5

    def __init__(self, request):
        self.inner, self.request = Assembler(), request
        self.expected, self.held = None, {}
        self.hole_since = self.last_request = self.last_frame = None
        self.requests = self.recovered = 0

    @property
    def gaps(self):
        return self.inner.gaps

    def push(self, value, now):
        self.last_frame = now
        if self.expected is not None:
            ahead = (value[0] - self.expected) & 0xffff
            if ahead >= 0x10000 - 1024:
                return []                        # just behind: already taken
            if ahead > 1024:                     # far ahead or behind: the sender restarted
                self.held.clear(); self.hole_since = self.last_request = None
                self.inner._discard(); self.inner.gaps += 1
                self.expected = value[0]
                return self._accept(value)
            self.held[value[0]] = value
            return self._drain(now)
        return self._accept(value)

    def _accept(self, value):
        self.expected = (value[0] + 1) & 0xffff
        return self.inner.push(value)

    def _first_held(self):
        return min(self.held, key=lambda s: (s - self.expected) & 0xffff)

    def _ask(self, now, end):
        self.last_request = now
        self.requests += 1
        self.request(b"!resend %d %s" % (self.expected, b"-" if end is None else b"%d" % end))

    def _drain(self, now):
        out, filled = [], False
        while self.expected in self.held:
            filled |= self.hole_since is not None
            out += self._accept(self.held.pop(self.expected))
        self.recovered += filled
        if not self.held:
            self.hole_since = self.last_request = None
        elif self.hole_since is None:
            self.hole_since = now
            self._ask(now, self._first_held())
        return out

    def poll(self, now):
        stalled = (not self.held and self.inner.accepting and self.last_frame is not None
                   and now - self.last_frame >= self.STALL)
        if not self.held and not stalled:
            self.hole_since = None
            return []
        if self.hole_since is None:
            self.hole_since = now
        if now - self.hole_since >= self.GIVE_UP:
            self.hole_since = self.last_request = None
            if not self.held:
                self.inner._discard(); self.inner.gaps += 1
                return []
            self.expected = self._first_held()   # the inner assembler sees the jump: a gap
            return self._drain(now)
        if self.last_request is None or now - self.last_request >= self.RETRY:
            self._ask(now, self._first_held() if self.held else None)
        return []


class App:
    """Stand-in for the Rust app's two file ends."""
    def __init__(self, recorder, use_socket=False):
        self.recorder, self.pos, self.partial = recorder, 0, b""
        self.lock, self.clients = threading.Lock(), []
        self.binary_commands = 0
        self.return_state = None           # "!return ..." in the greeting, as the app (None: say nothing)
        if use_socket:
            threading.Thread(target=self.serve, daemon=True).start()
            while not os.path.exists(mac.SOCKET):
                time.sleep(0.01)
        self.sequence = 4242
        self.reader, self.messages = Reader(), Assembler()
        self.dense = DenseReader()         # as the app: both codings read side by side
        self.offset = 0
        self.drop_command = False          # lose every frame of the next command
        self.drop_packet = None            # lose this ADPCM packet of the next playback
        self.drop_frame = None             # lose this frame (index, -1 = last) of the next playback
        self.rx_lock = threading.Lock()
        self.gaps_reported = 0
        threading.Thread(target=self.tx_loop, daemon=True).start()

    def tx_loop(self):
        while True:
            try:
                with open(mac.TX, "rb") as handle:
                    handle.seek(self.pos)
                    data = handle.read()
                self.pos += len(data)
                self.partial += data
                *lines, self.partial = self.partial.split(b"\n")
                for line in lines:
                    self.ingest(line)
            except FileNotFoundError:
                pass
            time.sleep(0.02)

    def ingest(self, line):
        with self.lock:
            if self.drop_command:
                self.drop_command = False
                self.sequence = (self.sequence + 3) & 0xffff
                return
            if line.startswith(b"*"):          # as the app: binary on the air
                import base64
                self.binary_commands += 1
                frames, self.sequence = message_frames(base64.b64decode(line[1:]), self.sequence, 950, binary=True)
            else:
                frames, self.sequence = message_frames(line + b"\n", self.sequence, 950)
            for frame in frames:
                self.recorder.chunks.put(frame + bytes(960 - len(frame)))

    def serve(self):
        """As rust/src/mcp_socket.rs: lines in from any client, every incoming
        line out to all."""
        import socket as socket_module
        server = socket_module.socket(socket_module.AF_UNIX, socket_module.SOCK_STREAM)
        server.bind(mac.SOCKET)
        server.listen()

        def client_loop(connection):
            partial = b""
            while True:
                data = connection.recv(1 << 16)
                if not data:
                    return
                *lines, partial = (partial + data).split(b"\n")
                for line in lines:
                    if line:
                        self.ingest(line)

        while True:
            connection, _ = server.accept()
            greeting = b"!caps dense\n"     # as rust/src/live_desktop.rs
            if self.return_state:
                greeting += b"!return " + self.return_state.encode() + b"\n"
            connection.sendall(greeting)
            self.clients.append(connection)
            threading.Thread(target=client_loop, args=(connection,), daemon=True).start()

    def play(self, pcm):
        from houdini_session_tools.pcoip_protocol import agent_packets
        self.offset = (self.offset + 62) % 240     # even, as the agent's packets
        packets = agent_packets(pcm, offset=self.offset)
        lines = []
        drop, self.drop_packet = self.drop_packet, None
        drop_frame, self.drop_frame = self.drop_frame, None
        values = []
        for index, packet in enumerate(packets):
            if index == drop:
                self.reader.bits.clear()   # as adpcm::Reader::lost
                self.dense.bits = []
                continue
            values += self.reader.push(packet[10:]) + self.dense.push(packet[10:], header=packet[:10])
        if drop_frame is not None and values:
            del values[drop_frame]
        with self.rx_lock:
            for value in values:
                lines += self.messages.push(value, time.monotonic()) if isinstance(self.messages, Recovering) \
                    else self.messages.push(value)
        self.deliver(lines)

    def recover(self):
        """Frame recovery on (as the app while the return path is up)."""
        with self.rx_lock:
            self.messages, self.gaps_reported = Recovering(lambda line: self.ingest(line)), 0
        threading.Thread(target=self._poll_loop, daemon=True).start()

    def _poll_loop(self):
        while True:
            with self.rx_lock:
                lines = self.messages.poll(time.monotonic())
            self.deliver(lines)
            time.sleep(0.02)

    def deliver(self, lines):
        with self.rx_lock:
            if self.messages.gaps > self.gaps_reported:   # as live_desktop.rs
                self.gaps_reported = self.messages.gaps
                lines = lines + [b"!gap"]
        if not lines:
            return
        with open(mac.RX, "ab") as handle:
            for line in lines:
                handle.write(line + b"\n")
        for connection in list(self.clients):
            try:
                connection.sendall(b"".join(line + b"\n" for line in lines))
            except OSError:
                self.clients.remove(connection)


def main(use_socket=False):
    print("--- over the %s ---" % ("app's socket" if use_socket else "rx/tx files"))
    class Recorder:
        def __init__(self):
            self.chunks = queue.Queue()

        def read(self):
            try:
                return self.chunks.get(timeout=0.01)
            except queue.Empty:
                return b""

        def stop(self):
            pass

    rec = Recorder()
    app = App(rec, use_socket)
    bridge = Bridge()
    agent = agent_module.Agent(mac.token(), bridge=bridge, job_class=Job, recorder=rec, player=app,
                               workdir=tempfile.mkdtemp(prefix="pcoip-mcp-loop-"))
    agent.start()
    try:
        started = time.monotonic()
        pong = mac.ping()
        print("ping: agent %s, %.2f s" % (pong["agent"], time.monotonic() - started))
        assert "binary" in mac._agent().get("caps", []), mac._agent()
        started = time.monotonic()
        result = mac.call("get_context", detail="x" * 5000)
        assert result["method"] == "get_context" and result["params"] == {"detail": "x" * 5000}
        assert len(result["scene_nodes"]) == 500
        print("get_context: %d nodes back, %.2f s, binary on the air (%d binary commands so far)" % (
            len(result["scene_nodes"]), time.monotonic() - started, app.binary_commands))
        assert app.binary_commands >= 1
        try:
            mac.call("fail")
            raise AssertionError("expected a BridgeError")
        except RuntimeError as error:
            assert getattr(error, "details", {}).get("type") == "ValueError", error
            print("fail: raised", type(error).__name__, error.details.get("message"))
        # T52: studio screenshots run over PCoIP (packed replies); studio clips stay refused.
        mac.call("capture_houdini")
        try:
            mac.call("capture_playblast_chunk")
            raise AssertionError("expected a refusal")
        except RuntimeError as error:
            assert error.details["type"] == "PermissionError"
        rid, offset = mac.submit("slow_edit", {"n": 1})
        time.sleep(0.3)                     # separate connections: let it arrive first
        status = mac.request_status(rid)
        assert status["status"] in ("queued", "running", "complete"), status
        print("request_status:", status["status"])
        # Recovery by request id. An agent from before recovery is never asked twice.
        os.remove(mac.AGENT)
        app.drop_command = True
        stats = {}
        assert mac.exchange("edit_old_agent", {}, 4, stats=stats) is None and stats["resent"] == 0, stats
        assert stats["request_id"] not in bridge.runs
        print("older agent: a lost edit is not asked again (timeout, request_status advice)")
        mac.ping()                          # learns the agent version again
        app.drop_command = True
        stats, started = {}, time.monotonic()
        value = mac.exchange("lost_command", {}, 30, stats=stats)
        assert value and value["response"]["ok"] and bridge.runs[stats["request_id"]] == 1, stats
        assert stats["resent"] >= 1
        assert stats["link"] == ("socket" if use_socket else "files"), stats
        print("command lost on the way: answered after %d re-ask(s), %.2f s, ran once"
              % (stats["resent"], time.monotonic() - started))
        app.drop_packet = 40               # mid-message: the response spans ~100 packets
        stats, started = {}, time.monotonic()
        value = mac.exchange("lost_response", {"detail": os.urandom(2000).hex()}, 60, stats=stats)
        assert value and value["response"]["ok"] and value.get("resent"), (sorted(value or {}), stats)
        assert bridge.runs[stats["request_id"]] == 1
        assert time.monotonic() - started < mac.RETRY_SECONDS[0], "the !gap line should beat the retry timer"
        print("response lost on the way: resent from the agent's record after %d re-ask(s), %.2f s, ran once"
              % (stats["resent"], time.monotonic() - started))
        # Frame recovery (the app asks the agent to replay missing frames):
        # a hole mid-response and a lost tail are filled without the Mac
        # re-asking and without a gap.
        app.recover()
        for where, index in (("mid-response", 3), ("tail", -1)):
            app.drop_frame = index
            replays = agent.counts["replays"]
            stats, started = {}, time.monotonic()
            value = mac.exchange("frame_" + where, {"detail": os.urandom(3000).hex()}, 30, stats=stats)
            took = time.monotonic() - started
            assert value and value["response"]["ok"] and not value.get("resent"), (
                sorted(value or {}), stats, agent.counts, app.dense.frames, app.dense.crc_failures,
                app.messages.requests, app.messages.recovered)
            assert stats["resent"] == 0 and agent.counts["replays"] > replays and app.messages.gaps == 0, (
                stats, agent.counts, app.messages.gaps)
            print("frame lost (%s): replayed by the agent on the app's request, %.2f s, no re-ask, no gap"
                  % (where, took))
        stats, started = {}, time.monotonic()
        value = mac.exchange("slow", {"seconds": 4}, 30, stats=stats)
        assert value and value["response"]["ok"] and bridge.runs[stats["request_id"]] == 1, (
            value, stats, bridge.runs.get(stats["request_id"]))
        assert stats.get("pending"), stats
        print("slow command: pending note %s, answered in %.2f s after %d re-ask(s), ran once"
              % (stats["pending"]["status"], time.monotonic() - started, stats["resent"]))
        if use_socket:
            # Session Tools' own client with the switch on pcoip.
            from houdini_session_tools import client
            mac.set_transport("pcoip")
            value = client.call_connection("studio", "get_context")
            assert value["method"] == "get_context" and value["target"]["connection"] == "studio"
            print("through Session Tools' client (studio transport pcoip): ok (target %s)" % value["target"])
            mac.set_transport("relay")
        counts = agent.counts
        if use_socket:
            assert counts["dense_messages"] > 0, counts
        else:
            assert counts["dense_messages"] == counts["replays"], counts   # files: sign bits (replays dense)
        print("codings: %d dense runs, %d sign-bit runs" % (counts["dense_messages"], counts["sign_messages"]))
        print("ok: the Mac client, the agent and both directions' framing work end to end;",
              {k: agent.status()[k] for k in ("frames", "messages", "gaps", "repeats", "counts")})
    finally:
        agent.stop()


if __name__ == "__main__":
    main()
    isolate()
    main(use_socket=True)
