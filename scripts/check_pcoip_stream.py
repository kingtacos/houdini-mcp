"""Offline check of the studio agent's streaming audio (pcoip_agent
StreamRecorder/StreamPlayer/make_io), 2026-10-12.

Stand-ins for pw-record, pw-play and pw-dump (put first on PATH): raw through
stdin/stdout when FAKE_PW_RAW=1 makes `--help` list `--raw`; without it (as
pw-cat 1.0.1) the agent must go straight to WAV files with one pw-record and
no trial recorder. pw-record streams the "Mac's" L16 frames (from a file
the test appends to) with silence between; pw-play consumes in real time and
appends what it receives to a "speaker" file, which goes through the encoder
model, the Mac's ADPCM reader and assembler. Checks: route chosen, responses
decoded, the forward latency added by the stream (from the agent's response
to its last frame leaving the player), pw-record restarted after it dies and
pw-play after the speaker node is re-created (a PCoIP reconnect).

    python3 scripts/check_pcoip_stream.py
"""
import os
import queue
import secrets
import shutil
import stat
import struct
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAKE = r'''#!/usr/bin/env python3
import json, os, struct, sys, time
name = os.path.basename(sys.argv[0])
args = sys.argv[1:]
work = os.environ["FAKE_PW_DIR"]
raw = os.environ.get("FAKE_PW_RAW") == "1"
if name == "pw-dump":
    with open(os.path.join(work, "nodes")) as handle:
        ids = json.load(handle)
    print(json.dumps([{"id": ids[n], "info": {"props": {"node.name": n}, "params": {}}} for n in ids]))
    sys.exit(0)
if "--help" in args:
    print("usage ... --target --rate --channels --format --volume" + (" --raw" if raw else ""))
    sys.exit(0)
path = args[-1]
with open(os.path.join(work, "starts.log"), "a") as handle:
    handle.write(name + " " + " ".join(args) + "\n")
with open(os.path.join(work, name + ".pid"), "w") as handle:
    handle.write(str(os.getpid()))
if name == "pw-record":
    out = sys.stdout.buffer if path == "-" else open(path, "wb", buffering=0)
    if path != "-":
        out.write(struct.pack(">4sIIIII", b".snd", 24, 0xFFFFFFFF, 3, 48000, 1))
    source, pos = os.path.join(work, "mic.raw"), 0
    while True:
        try:
            with open(source, "rb") as handle:
                handle.seek(pos); data = handle.read(960 * 4)
        except FileNotFoundError:
            data = b""
        pos += len(data)
        if not data:
            data = bytes(960)          # 10 ms of silence
        if path != "-":                # little-endian in the test's file -> AU big-endian
            data = b"".join(data[i + 1:i + 2] + data[i:i + 1] for i in range(0, len(data), 2))
        out.write(data); out.flush()
        time.sleep(0.01)
if name == "pw-play":
    source = sys.stdin.buffer if path == "-" else open(path, "rb", buffering=0)
    if path != "-":
        header = source.read(24)
        assert header[:4] == b".snd" and struct.unpack(">I", header[16:20])[0] == 48000, header
    speaker = open(os.path.join(work, "speaker.raw"), "ab", buffering=0)
    started, frames = time.monotonic(), 0
    while True:
        data = source.read(1920)       # 10 ms of stereo s16
        if not data:
            break
        if path != "-":
            data = b"".join(data[i + 1:i + 2] + data[i:i + 1] for i in range(0, len(data) // 2 * 2, 2))
        speaker.write(data)
        frames += len(data) // 4
        delay = started + frames / 48000 - time.monotonic()   # real-time consumption
        if delay > 0:
            time.sleep(delay)
'''


class Job:
    def __init__(self, request):
        self.request, self.id = request, request["id"]
        self.done, self.cancelled, self.status, self.response = threading.Event(), False, "queued", None
        self.deadline = time.monotonic() + 90


class Bridge:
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
            job.response = {"ok": True, "result": {"echo": job.request["params"]}}
            job.answered_at = time.monotonic()
            job.status = "complete"
            job.done.set()


class Mac:
    """Writes the Mac's return-path frames for pw-record and reads the
    speaker file as the Mac would (encoder model -> ADPCM reader -> assembler)."""
    def __init__(self, work):
        from houdini_session_tools.pcoip_protocol import Assembler, Encoder, Reader
        self.work, self.sequence = work, 777
        self.left, self.right, self.reader, self.messages = Encoder(), Encoder(), Reader(), Assembler()
        self.pos, self.lines = 0, []

    def send(self, value):
        from houdini_session_tools.pcoip_protocol import encode_message, message_frames
        frames, self.sequence = message_frames(encode_message(value) + b"\n", self.sequence, 950)
        with open(os.path.join(self.work, "mic.raw"), "ab") as handle:
            for frame in frames:
                handle.write(frame + bytes(960 - len(frame)))

    def poll(self):
        from houdini_session_tools.pcoip_protocol import decode_message, packetize
        try:
            with open(os.path.join(self.work, "speaker.raw"), "rb") as handle:
                handle.seek(self.pos); data = handle.read()
        except FileNotFoundError:
            return
        data = data[:len(data) // 4 * 4]
        self.pos += len(data)
        samples = struct.unpack("<%dh" % (len(data) // 2), data)
        lc = [self.left.encode(v) for v in samples[0::2]]
        rc = [self.right.encode(v) for v in samples[1::2]]
        for packet in packetize(lc, rc):
            for value in self.reader.push(packet):
                for line in self.messages.push(value):
                    self.lines.append((time.monotonic(), decode_message(line)))

    def wait(self, request_id, timeout=10):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.poll()
            for at, value in self.lines:
                if value.get("id") == request_id:
                    return at, value
            time.sleep(0.01)
        raise AssertionError("no response to %s" % request_id)


def run(raw):
    work = tempfile.mkdtemp(prefix="pcoip-stream-test-")
    bin_dir = os.path.join(work, "bin")
    os.mkdir(bin_dir)
    for name in ("pw-record", "pw-play", "pw-dump"):
        path = os.path.join(bin_dir, name)
        with open(path, "w") as handle:
            handle.write(FAKE.replace("#!/usr/bin/env python3", "#!" + sys.executable + " -I"))
        os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)
    with open(os.path.join(work, "nodes"), "w") as handle:
        handle.write('{"pcoip-virtual-in": 40, "pcoip-virtual-out": 41}')
    os.environ.update(FAKE_PW_DIR=work, FAKE_PW_RAW="1" if raw else "0",
                      PATH=bin_dir + os.pathsep + os.environ["PATH"])
    import houdini_session_tools.pcoip_agent as agent_module
    agent_module.STALL_SECONDS = 1.0
    agent_module.PwPlayer.keep_unity = lambda self: None
    token = secrets.token_urlsafe(24)
    bridge = Bridge()
    os.makedirs(os.path.join(work, "agent"))
    agent_module.SESSION_SETTLE_SECONDS = 1.0
    session = [(1, 100)]                   # the running PCoIP session (stand-in for session_server)
    agent = agent_module.Agent(token, bridge=bridge, job_class=Job, workdir=os.path.join(work, "agent"),
                               session_probe=lambda: session[0])
    try:
        agent.start()
        time.sleep(0.5)    # the stand-ins log their start once running
        records = [line for line in open(os.path.join(work, "starts.log")).read().splitlines()
                   if line.startswith("pw-record")]
        if not raw:
            # No raw mode: WAV files at once, one recorder, no trial recorder or FIFO.
            assert agent.route.startswith("files"), agent.route
            assert len(records) == 1 and records[0].endswith(".wav"), records
            print("no raw mode: %s, one pw-record (%s), no trial recorder" % (agent.route, records[0].split()[-1][-12:]))
            return
        assert agent.route == "stream-raw", agent.route
        assert len(records) == 1 and records[0].endswith("--raw -"), records
        mac = Mac(work)
        latencies = []
        for n in range(3):
            request_id = "q%d" % n
            sent = time.monotonic()
            mac.send({"token": token, "id": request_id, "method": "get_context", "params": {"n": n}})
            at, value = mac.wait(request_id)
            assert value["response"]["result"]["echo"] == {"n": n}, value
            latencies.append((at - bridge.results[request_id].answered_at, at - sent))
        print("%s: 3 commands answered; response -> decoded on the Mac %s ms (whole round trip %s ms)" % (
            agent.route, [round(a * 1000) for a, _ in latencies], [round(b * 1000) for _, b in latencies]))
        # pw-record dies: restarted, the next command still gets through.
        with open(os.path.join(work, "pw-record.pid")) as handle:
            os.kill(int(handle.read()), 9)
        time.sleep(1.5)
        mac.send({"token": token, "id": "after-record-crash", "method": "get_context", "params": {}})
        mac.wait("after-record-crash")
        # The speaker node is re-created (PCoIP reconnect): pw-play restarted while idle.
        with open(os.path.join(work, "nodes"), "w") as handle:
            handle.write('{"pcoip-virtual-in": 40, "pcoip-virtual-out": 52}')
        deadline = time.monotonic() + 5
        while agent.player.restarts == 0 and time.monotonic() < deadline:
            time.sleep(0.05)
        mac.send({"token": token, "id": "after-reconnect", "method": "get_context", "params": {}})
        mac.wait("after-reconnect")
        status = agent.status()
        assert status["record_restarts"] >= 1 and status["play_restarts"] >= 1, status
        print("%s: pw-record restarted after a crash (%d), pw-play after the speaker node changed (%d); "
              "both answered" % (agent.route, status["record_restarts"], status["play_restarts"]))
        # The PCoIP session ends: no recorder until a new session has run SESSION_SETTLE_SECONDS.
        records = lambda: sum(1 for line in open(os.path.join(work, "starts.log")) if line.startswith("pw-record"))
        session[0] = None
        time.sleep(0.8)
        assert agent.recorder is None and not agent.status()["recording"], agent.status()
        before = records()
        time.sleep(1.5)
        assert records() == before, "no recorder while no session runs"
        session[0] = (2, 200)
        time.sleep(0.5)
        assert agent.recorder is None, "not before the session has settled"
        time.sleep(1.2)
        assert agent.recorder is not None and records() == before + 1, (agent.status(), records())
        mac.send({"token": token, "id": "after-new-session", "method": "get_context", "params": {}})
        mac.wait("after-new-session")
        print("%s: session ended -> recorder stopped; new session -> recorder started after %.1f s; answered "
              "(session_restarts %d)" % (agent.route, agent_module.SESSION_SETTLE_SECONDS,
                                        agent.status()["session_restarts"]))
    finally:
        agent.stop()
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    run(raw=False)
    run(raw=True)
    print("ok")
