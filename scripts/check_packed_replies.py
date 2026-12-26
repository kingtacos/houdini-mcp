"""Offline check of packed PCoIP replies (T51): whole results and binary arrays over PCoIP,
relay caps unchanged, the agent's packed encoding, size ceiling and piecewise streaming,
and the Mac's decoding and result files. No Houdini or PipeWire.

    python3 scripts/check_packed_replies.py
"""
import array
import math
import queue
import secrets
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from houdini_session_tools import packed as codec                      # noqa: E402
from houdini_session_tools.operations import Operations, plain         # noqa: E402
from houdini_session_tools.pcoip_protocol import (Assembler, DenseReader, Encoder, Reader, decode_message,  # noqa: E402
                                                  encode_binary, encode_message, message_frames, packetize)
from houdini_session_tools import pcoip_agent, pcoip                     # noqa: E402

# --- Houdini side: the caps follow the route ---------------------------------------
outline = array.array("f", [500 * math.sin(k / 300.0) for k in range(6000)])
value = {"pts": outline, "rows": list(range(2000)), "blob": b"\x00\x01"}
limited, whole = plain(value), plain(value, packed=True)
assert len(limited["pts"]) == 500 and len(limited["rows"]) == 500 and isinstance(limited["blob"], list)
assert isinstance(whole["pts"], codec.Packed) and whole["pts"].shape == (6000,) and len(whole["rows"]) == 2000
assert whole["blob"].dtype == "|u1" and plain(whole, packed=True)["pts"] is whole["pts"]
deep = node = {}
for _ in range(30):
    node["x"] = {}; node = node["x"]
assert "x" in str(plain(deep)) and plain(deep, packed=True) == deep        # relay stops at 12 levels
print("plain: relay keeps 500 items/12 levels; packed keeps everything, arrays and bytes as Packed")

ops = Operations(SimpleNamespace(), tempfile.mkdtemp())
code = "import array\nprint('y' * 30000)\nresult = {'pts': array.array('f', range(6000)), 'text': 'z' * 60000}"
ops.reply_mode = "limited"
small = ops.execute_python(code, read_only=True, preserve_context=False)["result"]
assert small["result"]["truncated"] and len(small["output"]) == 12000
ops.reply_mode = "packed"
big = ops.execute_python(code, read_only=True, preserve_context=False)["result"]
assert big["result"]["pts"].shape == (6000,) and len(big["result"]["text"]) == 60000 and len(big["output"]) == 30001
print("execute_python: relay truncates (50k result, 12k output); packed returns all of it")

from houdini_session_tools.bridge import Bridge, Job                     # noqa: E402
seen = []
bridge = Bridge.__new__(Bridge)
bridge.operations = SimpleNamespace(reply_mode="limited", hou=SimpleNamespace(hipFile=SimpleNamespace(basename=lambda: "x.hip")),
                                    dispatch=lambda method, params: seen.append(bridge.operations.reply_mode) or {})
for reply in ("packed", "limited"):
    job = Job({"id": reply, "method": "get_context", "params": {}})
    job.reply = reply
    bridge.execute_job(job)
assert seen == ["packed", "limited"] and bridge.operations.reply_mode == "limited"
print("bridge: each job runs in its own reply mode and the mode is reset afterwards")

# --- the agent: packed replies to packed commands, lists to the rest, a ceiling --------
class Stand:
    def __init__(self, request):
        self.request, self.id = request, request["id"]
        self.done, self.cancelled, self.status, self.response = threading.Event(), False, "queued", None
        self.deadline, self.reply = time.monotonic() + 90, "limited"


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
            size = job.request["params"].get("size", 0)
            data = secrets.token_bytes(size) if size else outline
            result = plain({"reply": job.reply, "pts": data}, packed=job.reply == "packed")
            job.response = {"ok": True, "result": result}
            job.status = "complete"; job.done.set()


class StreamPlayer:
    """Continuous encoder model across pieces (as the real pw-play stream is): pieces
    must each end at rest for the Mac's reader to get every frame."""
    streaming = True

    def __init__(self):
        self.left, self.right, self.lines, self.pieces = Encoder(), Encoder(), [], 0
        self.reader, self.dense, self.assembler = Reader(), DenseReader(), Assembler()

    def enqueue(self, pcm):
        self.pieces += 1
        lc = [self.left.encode(s) for s in pcm[0::2]]
        rc = [self.right.encode(s) for s in pcm[1::2]]
        for packet in packetize(lc, rc, offset=2):
            for frame in self.reader.push(packet) + self.dense.push(packet):
                self.lines += self.assembler.push(frame)
        return None, 0

    def wait(self, ticket):
        pass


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


token = secrets.token_urlsafe(24)
recorder, player = Recorder(), StreamPlayer()
agent = pcoip_agent.Agent(token, bridge=FakeBridge(), job_class=Stand, recorder=recorder, player=player,
                          workdir=tempfile.mkdtemp(prefix="packed-check-"))
agent.start()
sequence = 100


def mac_send(command, binary=True):
    global sequence
    message = encode_binary(command) if binary else encode_message(command) + b"\n"
    frames, sequence = message_frames(message, sequence, 950, binary=binary)
    for f in frames:
        recorder.chunks.put(f + bytes(960 - len(f)))


mac_send({"token": token, "id": "p", "method": "execute_python", "params": {}, "accept": ["dense", "packed"]})
mac_send({"token": token, "id": "j", "method": "execute_python", "params": {}, "accept": ["dense"]})
mac_send({"token": token, "id": "l", "method": "execute_python", "params": {}, "accept": ["packed"]}, binary=False)
mac_send({"token": token, "id": "m", "method": "execute_python", "params": {"size": 40000},
          "accept": ["dense", "packed"]})
mac_send({"token": token, "id": "x", "method": "execute_python", "params": {"size": 4 << 20},
          "accept": ["dense", "packed"]})
deadline = time.monotonic() + 120
while time.monotonic() < deadline and len(player.lines) < 5:
    time.sleep(0.05)
agent.stop()
got = {v["id"]: v["response"] for v in map(decode_message, player.lines)}
assert set(got) == {"p", "j", "l", "m", "x"}, sorted(got)
assert got["m"]["result"]["pts"].nbytes == 40000
assert got["p"]["result"]["reply"] == "packed" and got["p"]["result"]["pts"] == codec.Packed.from_value(outline)
assert got["j"]["result"]["reply"] == "limited" and len(got["j"]["result"]["pts"]) == 500
assert got["l"]["result"]["reply"] == "limited"            # a line command never gets packed
assert not got["x"]["ok"] and "at most" in got["x"]["error"]["message"], got["x"]
assert player.pieces >= 7 and agent.counts.get("too_large") == 1, (player.pieces, agent.counts)
print("agent: packed only for binary commands that accept it; a %.1f MB reply refused with advice;"
      % ((4 << 20) / 1e6), "replies streamed in %d pieces through one continuous encoder" % player.pieces)

# --- airtime: what packing saves for an outline ---------------------------------------
pts = codec.Packed.from_value(array.array("f", [v for k in range(3000) for v in
                                                (900 * math.cos(k / 477.0) + 3 * math.sin(k), 900 * math.sin(k / 477.0))]))
reply = {"id": "a", "response": {"ok": True, "result": {"output": "", "result": {"outline": pts}}}}
old = len(encode_binary(codec.to_plain(reply))); new = len(codec.encode(reply))
print("airtime for a 3000-point outline: zlib JSON %d bytes (%.1f s), packed %d bytes (%.1f s)"
      % (old, old / 23000, new, new / 23000))

# --- the Mac: asks for packed, result files ---------------------------------------------
pcoip._agent = lambda: {"caps": ["binary"]}
pcoip.token = lambda: token
assert decode_message(pcoip._command("i", "get_context", {}, accept=["dense"])[1:-1])["accept"] == ["dense", "packed"]
from houdini_session_tools import result_files                         # noqa: E402
with tempfile.TemporaryDirectory() as root:
    out = result_files.deliver({"result": {"output": "", "result": got["p"]["result"]}}, root=root)
    assert out["result"]["arrays"][0]["shape"] == [6000] and Path(out["result"]["result_file"]).exists()
print("mac: commands accept packed; arrays land in .npy files beside result.json")
print("ok")
