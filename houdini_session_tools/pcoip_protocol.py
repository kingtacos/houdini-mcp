"""PCoIP studio transport: the wire protocol (both ends), 2026-10-12.

Session Tools' studio commands can travel over a Rust PCoIP session's audio
channels instead of the relay (see pcoip.py, pcoip_agent.py). This module is the
protocol both ends share, standard library only:

- forward (workstation -> Mac): the agent's ADPCM 48 kHz stereo codes carry the
  data - one sign bit per code, or ~2 bits per code in the dense coding - as one
  continuous stream of frames: sync 1A CF FC 1D, length (LE u16; bit 15 START,
  bit 14 BINARY), sequence (LE u16), scrambled payload, CRC-16. pcm_for_frames
  makes the PCM the PCoIP agent's encoder (modelled; matched code for code live)
  turns into exactly those codes. The Mac end is the Rust PCoIP app
  (rust/src/audio.rs mcp_bridge in the pcoip project), mirrored by Reader and
  DenseReader here for checks.
- return (Mac -> workstation): L16 mono on the microphone channel, one frame per
  10 ms packet; StreamReader + Assembler(reorder=True) read it.
- messages: binary (u32 length + zlib JSON, or a packed reply: packed.py, T51) or
  lines (base64 zlib JSON).

The playback needs a bit-exact path: pcoip-virtual-out at volume 1.0, nothing
else mixing. History and measurements: the pcoip project's
work/local-macos/audio/README.md.

    python3 -I -m houdini_session_tools.pcoip_protocol --selftest
"""
import argparse, math, os, random, struct, wave

# --- framing: must match rust/src/audio.rs mcp_bridge::adpcm (both directions) ---
SYNC = bytes.fromhex("1acffc1d")
MAX_PAYLOAD = 1024
FRAME_OVERHEAD = 10         # sync + length/START (u16) + sequence (u16) + CRC-16
START = 0x8000              # length-field flag: the frame begins a message
BINARY = 0x4000             # with START: the message is binary (u32 LE length + zlib bytes), not a base64 line
RATE = 48000
LEAD_FRAMES = 4800          # 100 ms of silence before and after the data
PREAMBLE_FRAMES = 2400      # 50 ms of carrier (free bits) fading in before the sync
CARRIER_HZ = 50.0           # slow enough for the +/-4 per-sample acceleration
CARRIER_LEVEL = 8000        # peak, about -12 dBFS
MASK = 0xFFFFFFFF


def _crc_table():
    table = []
    for high in range(256):
        crc = high << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xffff if crc & 0x8000 else (crc << 1) & 0xffff
        table.append(crc)
    return table


_CRC = _crc_table()


def crc16(data):            # CRC-16/CCITT-FALSE (poly 0x1021, init 0xffff)
    crc = 0xffff
    for byte in data:
        crc = ((crc << 8) & 0xffff) ^ _CRC[(crc >> 8) ^ byte]
    return crc


def _keystream(n):
    state, out = 0x9E3779B9, bytearray()
    for _ in range(n):
        state = (state * 1664525 + 1013904223) & MASK
        out.append(state >> 24)
    return bytes(out)


_KEYSTREAM = _keystream(MAX_PAYLOAD)


def scramble(data):
    """XOR with the per-frame keystream (an LCG's top byte); its own inverse."""
    n = len(data)
    return (int.from_bytes(data, "big") ^ int.from_bytes(_KEYSTREAM[:n], "big")).to_bytes(n, "big") if n else b""


def frame(payload, sequence=0, start=True, binary=False):
    if len(payload) > MAX_PAYLOAD:
        raise ValueError("payload too long for one frame")
    flags = (START | (BINARY if binary else 0)) if start else 0
    body = struct.pack("<HH", len(payload) | flags, sequence & 0xffff) + scramble(payload)
    return SYNC + body + struct.pack("<H", crc16(body))


def message_frames(message, sequence=0, chunk=MAX_PAYLOAD, binary=False):
    """One message's frames (the first marked START) and the next sequence.
    A binary message (zlib bytes, see encode_binary) is sent as its u32 LE
    length and the bytes, its first frame also marked BINARY; a line message
    is sent as is (it ends with its newline)."""
    if binary:
        message = struct.pack("<I", len(message)) + message
    out = []
    for n, at in enumerate(range(0, max(len(message), 1), chunk)):
        out.append(frame(message[at:at + chunk], sequence, n == 0, binary))
        sequence = (sequence + 1) & 0xffff
    return out, sequence


def frames(data):
    return message_frames(data)[0]


def parse(data):
    """The frame at the start of `data` (which begins with the sync word):
    ((sequence, start, payload), length), 'bad' for a bad length or CRC, or
    'more' when more bytes are needed. `start` is 0, 1 (START) or 2 (START
    of a binary message)."""
    if len(data) < 8:
        return "more"
    flags, sequence = struct.unpack_from("<HH", data, 4)
    length = flags & ~(START | BINARY) & 0xffff
    if length > MAX_PAYLOAD:
        return "bad"
    total = FRAME_OVERHEAD + length
    if len(data) < total:
        return "more"
    body = data[4:total - 2]
    if crc16(body) != struct.unpack_from("<H", data, total - 2)[0]:
        return "bad"
    start = (2 if flags & BINARY else 1) if flags & START else 0
    return (sequence, start, scramble(body[4:])), total


def bits_of(data):
    return [(byte >> (7 - bit)) & 1 for byte in data for bit in range(8)]


def bytes_of(bits):
    return bytes(sum(b << (7 - i) for i, b in enumerate(bits[j:j + 8])) for j in range(0, len(bits) - 7, 8))


# --- IMA ADPCM, 2nd-order predictor: the decoder is AdpcmState in audio.rs ---
STEPS = [7,8,9,10,11,12,13,14,16,17,19,21,23,25,28,31,34,37,41,45,50,55,60,66,73,80,88,97,107,118,
         130,143,157,173,190,209,230,253,279,307,337,371,408,449,494,544,598,658,724,796,876,963,1060,
         1166,1282,1411,1552,1707,1878,2066,2272,2499,2749,3024,3327,3660,4026,4428,4871,5358,5894,6484,
         7132,7845,8630,9493,10442,11487,12635,13899,15289,16818,18500,20350,22385,24623,27086,29794,32767]
INDEX = [-1,-1,-1,-1,2,4,6,8]
# Step index 0: the move each code makes (vpdiff), for the codes that keep it at 0.
MOVES = {0: 0, 1: 1, 2: 3, 3: 4, 9: -1, 10: -3, 11: -4}
BIT_CODES = {0: (0, 1, 2, 3), 1: (9, 10, 11)}


# --- dense coding (step 4, 2026-10-12; rust/src/audio.rs adpcm::dense) ---
# About 2 data bits per code instead of 1: from the decoded position x and
# slope v alone, both ends compute a target slope (a +-8000 triangle wave) and
# the codes the data picks from (4 near the target -> 2 bits, else the 2
# largest moves toward it -> 1 bit). Prototype and measurements:
# work/local-macos/audio/dense-coding.
DENSE_AMP, DENSE_SLOPE, DENSE_BAND = 8000, 40, 6
DENSE_ORDER = (11, 10, 9, 0, 1, 2, 3)      # codes in move order (-4 -3 -1 0 +1 +3 +4)


def dense_target(x, v):
    if x > DENSE_AMP:
        return -DENSE_SLOPE
    if x < -DENSE_AMP:
        return DENSE_SLOPE
    return DENSE_SLOPE if v >= 0 else -DENSE_SLOPE


def dense_choices(x, v):
    """The codes the data picks from in state (x, v), in move order."""
    gap = dense_target(x, v) - v
    if abs(gap) > DENSE_BAND:
        return [c for c in DENSE_ORDER if MOVES[c] * gap > 0 and abs(MOVES[c]) >= 3]
    desired = max(-4, min(4, gap))
    near = sorted(DENSE_ORDER, key=lambda c: (abs(MOVES[c] - desired), MOVES[c]))[:4]
    return sorted(near, key=lambda c: MOVES[c])


class DenseReader:
    """The Mac's dense reader (mirrors adpcm::Reader::dense): ADPCM code
    bytes (left half, right half) in, frames out. The state comes from each
    packet's header when given (`headers`), else it is followed from rest."""
    def __init__(self):
        self.bits = []; self.frames = self.crc_failures = 0
        self.state = [(0, 0), (0, 0)]

    def push(self, code_bytes, header=None):
        if header is not None:
            # The header is the right channel's state, then the left's; codes are left, then right.
            self.state = [(q, p - q) for p, q in (struct.unpack_from("<hh", header, 5),
                                                   struct.unpack_from("<hh", header, 0))]
        half = len(code_bytes) // 2
        nib = lambda b, i: (b[i // 2] >> 4) if i % 2 == 0 else (b[i // 2] & 0xf)
        out = []
        for i in range(half * 2):
            for side in (0, 1):
                code = nib(code_bytes[half * side:half * (side + 1)], i)
                x, v = self.state[side]
                options = dense_choices(x, v)
                if code in options:
                    symbol, width = options.index(code), (2 if len(options) == 4 else 1)
                    self.bits += [(symbol >> b) & 1 for b in range(width - 1, -1, -1)]
                else:                      # not dense data: take what is complete, then cut
                    self._extract(out); self.bits = []
                slope = v + MOVES.get(code, 0)
                self.state[side] = (x + slope, slope)
        self._extract(out)
        return out

    def _extract(self, out):
        sync = bits_of(SYNC)
        while True:
            at = next((i for i in range(len(self.bits) - 31) if self.bits[i:i + 32] == sync), None)
            if at is None:
                self.bits = self.bits[-31:]; return
            self.bits = self.bits[at:]
            parsed = parse(bytes_of(self.bits[:len(self.bits) // 8 * 8]))
            if parsed == "more":
                return
            if parsed == "bad":
                self.crc_failures += 1
                self.bits = self.bits[1:]; continue
            value, total = parsed
            self.frames += 1
            out.append(value)
            self.bits = self.bits[8 * total:]


def clamp16(v):
    return -32768 if v < -32768 else 32767 if v > 32767 else v


class Encoder:
    """The agent's encoder as modelled: one channel, continuous state."""
    def __init__(self):
        self.predicted = self.previous = self.index = 0
        self.clamped = 0

    def encode(self, s):
        step = STEPS[self.index]; diff = s - self.predicted; code = 8 if diff < 0 else 0
        if diff < 0: diff = -diff
        vpdiff = step >> 3
        if diff >= step:      code |= 4; diff -= step;      vpdiff += step
        if diff >= step >> 1: code |= 2; diff -= step >> 1; vpdiff += step >> 1
        if diff >= step >> 2: code |= 1;                    vpdiff += step >> 2
        raw = self.predicted - vpdiff if code & 8 else self.predicted + vpdiff
        sample = clamp16(raw); self.clamped += raw != sample
        self.index = min(88, max(0, self.index + INDEX[code & 7]))
        self.predicted = clamp16(2 * sample - self.previous); self.previous = sample
        return code

    def at_rest(self):
        return (self.predicted, self.previous, self.index) == (0, 0, 0)

    def finish(self):
        """The next input sample on a shortest path to rest, once close
        (None while too far)."""
        x, v = self.previous, self.predicted - self.previous   # x[k-1], x[k-1] - x[k-2]
        if abs(x) > FINISH or abs(v) > 12:
            return None
        path = _finish_paths().get((x, v))
        return None if path is None else x + v + path

    def choose(self, codes, target, target_velocity, tau=32.0):
        """The input sample (and its code) among `codes` that best follows target."""
        best = None
        for code in codes:
            n = self.predicted + MOVES[code]
            error = (n - self.previous - target_velocity) + (n - target) / tau
            if best is None or abs(error) < best[0]:
                best = (abs(error), n, code)
        return best[1], best[2]


FINISH = 96
_PATHS = {}


def _finish_paths():
    """For each small (position, velocity), the first move of a shortest path
    to (0, 0) (breadth-first search backwards from rest)."""
    if not _PATHS:
        from collections import deque
        _PATHS[(0, 0)] = 0
        queue = deque([(0, 0)])
        while queue:
            x1, v1 = queue.popleft()
            for d in MOVES.values():
                v0 = v1 - d; x0 = x1 - v1            # (x0, v0) --d--> (x1, v1)
                if abs(x0) <= 4 * FINISH and abs(v0) <= 48 and (x0, v0) not in _PATHS:
                    _PATHS[(x0, v0)] = d
                    queue.append((x0, v0))
    return _PATHS


def carrier(k, level):
    w = 2 * math.pi * CARRIER_HZ / RATE
    return level * math.sin(w * k), level * w * math.cos(w * k)


def stereo_pcm(data, level=CARRIER_LEVEL, sequence=0):
    """Interleaved i16 stereo for one message `data` (see pcm_for_frames)."""
    return pcm_for_frames(message_frames(data, sequence)[0], level)


STREAM_PREAMBLE_FRAMES = 480   # 10 ms: a continuous player needs no start-up margin


def pcm_for_frames(frame_list, level=CARRIER_LEVEL, lead=LEAD_FRAMES, preamble=PREAMBLE_FRAMES, dense=False):
    """Interleaved i16 stereo carrying `frame_list` (frame bytes, in order),
    simulated through the encoder model. Returns (samples, left codes, right
    codes) - the codes the agent should emit. Starts and ends at rest (state
    0,0,0) with `lead` frames of silence on each side: one pw-play per message
    needs the 100 ms margins; a continuous stream (silence in between anyway)
    uses lead=0 and a short preamble."""
    left, right = Encoder(), Encoder()
    out, lcodes, rcodes = [], [], []

    def emit(ls, rs):
        out.append(ls); out.append(rs)
        lcodes.append(left.encode(ls)); rcodes.append(right.encode(rs))

    for _ in range(lead):
        emit(0, 0)
    every = (0, 1, 2, 3, 9, 10, 11)
    # Preamble: the carrier fades in on free codes (read as junk before the sync).
    for k in range(preamble):
        target, velocity = carrier(k, level * k / preamble)
        emit(left.choose(every, target, velocity)[0], right.choose(every, target, velocity)[0])
    bits = [bit for f in frame_list for bit in bits_of(f)]
    k = preamble
    if dense:
        # Per stereo frame: the left code's symbol, then the right's, each
        # among its state's dense_choices (2 or 1 bits); the last symbol is
        # zero padded.
        at = 0
        while at < len(bits):
            pair = []
            for channel in (left, right):
                x, v = channel.previous, channel.predicted - channel.previous
                options = dense_choices(x, v)
                width = 2 if len(options) == 4 else 1
                chunk = (bits[at:at + width] + [0, 0])[:width]
                at += width
                code = options[int("".join(map(str, chunk)), 2)]
                pair.append((channel.predicted + MOVES[code], code))
            emit(pair[0][0], pair[1][0])
            if (lcodes[-1], rcodes[-1]) != (pair[0][1], pair[1][1]):
                raise RuntimeError("encoder model disagrees with the chosen dense code")
        bits = []
    for i in range(0, len(bits), 2):
        target, velocity = carrier(k, level)
        k += 1
        ls, lc = left.choose(BIT_CODES[bits[i]], target, velocity)
        rs, rc = right.choose(BIT_CODES[bits[i + 1]], target, velocity)
        emit(ls, rs)
        if (lcodes[-1], rcodes[-1]) != (lc, rc):
            raise RuntimeError("encoder model disagrees with the chosen code")
    # Back to rest: free codes (any sign) steered to 0, then silence.
    for _ in range(48000):
        if left.at_rest() and right.at_rest():
            break
        def toward_rest(channel):
            if channel.at_rest():
                return 0
            exact = channel.finish()
            return exact if exact is not None else channel.choose(every, 0, 0, tau=16.0)[0]
        emit(toward_rest(left), toward_rest(right))
    else:
        raise RuntimeError("signal did not return to rest")
    for _ in range(lead):
        emit(0, 0)
    if left.clamped or right.clamped:
        raise RuntimeError("signal clamped")
    return out, lcodes, rcodes


def packetize(lcodes, rcodes, per_packet=240, offset=0):
    """The agent's packets (code bytes only): left codes then right, high
    nibble first, `per_packet` frames each, the first one `offset` short."""
    out, start = [], 0
    sizes = ([offset] if offset else [])
    while start + sum(sizes) < len(lcodes):
        sizes.append(per_packet)
    for size in sizes:
        l, r = lcodes[start:start + size], rcodes[start:start + size]
        start += size
        if len(l) % 2:
            l, r = l + [0], r + [0]
        pack = lambda cs: bytes((cs[i] << 4) | cs[i + 1] for i in range(0, len(cs), 2))
        out.append(pack(l) + pack(r))
    return out


class Reader:
    """The Mac's reader (mirrors adpcm::Reader in audio.rs): ADPCM code bytes
    in, (sequence, start, payload) frames out."""
    def __init__(self):
        self.bits = []; self.frames = self.crc_failures = 0

    def push(self, code_bytes):
        half = len(code_bytes) // 2
        nib = lambda b, i: (b[i // 2] >> 4) if i % 2 == 0 else (b[i // 2] & 0xf)
        for i in range(half * 2):
            self.bits.append(nib(code_bytes[:half], i) >> 3)
            self.bits.append(nib(code_bytes[half:], i) >> 3)
        out = []
        sync = bits_of(SYNC)
        while True:
            at = next((i for i in range(len(self.bits) - 31) if self.bits[i:i + 32] == sync), None)
            if at is None:
                self.bits = self.bits[-31:]; return out
            self.bits = self.bits[at:]
            parsed = parse(bytes_of(self.bits[:len(self.bits) // 8 * 8]))
            if parsed == "more":
                return out
            if parsed == "bad":
                self.crc_failures += 1
                self.bits = self.bits[1:]; continue
            value, total = parsed
            self.frames += 1
            out.append(value)
            self.bits = self.bits[8 * total:]


class StreamReader:
    """Frames from a byte stream (the return path: the recorded L16 samples'
    bytes, each 10 ms packet one frame padded with zeros)."""
    def __init__(self):
        self.buffer = b""; self.frames = self.crc_failures = 0

    def push(self, data):
        self.buffer += data
        out = []
        while True:
            at = self.buffer.find(SYNC)
            if at < 0:
                self.buffer = self.buffer[-3:]; return out
            self.buffer = self.buffer[at:]
            parsed = parse(self.buffer)
            if parsed == "more":
                return out
            if parsed == "bad":
                self.crc_failures += 1
                self.buffer = self.buffer[1:]; continue
            value, total = parsed
            self.frames += 1
            out.append(value)
            self.buffer = self.buffer[total:]


class Binary(bytes):
    """An assembled message that arrived binary, as the same base64 line a
    line message is (so decode_message reads both); its type says how it came,
    so the answer can go back the same way."""


class Assembler:
    """Messages (lines, newline stripped; binary ones as Binary base64 lines)
    from frames. In order: a sequence gap
    drops the partial message and frames until the next START. With
    `reorder` (the return path, whose packets can repeat or arrive out of
    order at stream start), frames up to `window` ahead wait for the missing
    ones for `hold` seconds, and repeats are dropped; a sender that restarted
    (frames only behind for `restart` seconds) is followed."""
    CAP = 4 << 20

    def __init__(self, reorder=False, window=64, hold=0.5, restart=2.0):
        self.reorder, self.window, self.hold, self.restart = reorder, window, hold, restart
        self.expected = None; self.accepting = False; self.buffer = b""; self.binary = False
        self.held = {}; self.held_since = None; self.last_accept = 0.0
        self.messages = self.gaps = self.repeats = self.discarded = 0

    def push(self, frame_value, now=0.0):
        sequence, start, payload = frame_value
        out = []
        if not self.reorder or self.expected is None:
            if self.expected is not None and sequence != self.expected:
                self.gaps += 1; self._discard()
            self._accept(sequence, start, payload, out, now)
            return out
        ahead = (sequence - self.expected) & 0xffff
        if ahead == 0:
            self._accept(sequence, start, payload, out, now)
        elif ahead <= self.window:
            self.held[sequence] = (start, payload)
            if self.held_since is None:
                self.held_since = now
        elif ahead >= 0x10000 - 128 and now - self.last_accept < self.restart:
            self.repeats += 1                       # already delivered
        else:                                       # the sender restarted
            self.gaps += 1; self._discard(); self.held.clear(); self.held_since = None
            self._accept(sequence, start, payload, out, now)
        self._drain(out, now)
        return out

    def poll(self, now):
        """Give up on missing frames held too long (call periodically)."""
        out = []
        self._drain(out, now)
        return out

    def _drain(self, out, now):
        advanced = False
        while self.held:
            if self.expected in self.held:
                start, payload = self.held.pop(self.expected)
                self._accept(self.expected, start, payload, out, now)
                advanced = True
                continue
            if advanced:
                self.held_since = now
                advanced = False
            if len(self.held) < self.window and now - self.held_since < self.hold:
                return
            # Skip the missing frames: a gap.
            self.gaps += 1; self._discard()
            self.expected = min(self.held, key=lambda s: (s - self.expected) & 0xffff)
            advanced = True
        self.held_since = None

    def _accept(self, sequence, start, payload, out, now):
        self.expected = (sequence + 1) & 0xffff
        self.last_accept = now
        if start:
            self._discard(); self.accepting = True; self.binary = start == 2
        if not self.accepting:
            self.discarded += len(payload); return
        self.buffer += payload
        if self.binary:
            if len(self.buffer) >= 4:
                length = struct.unpack_from("<I", self.buffer)[0]
                if length > self.CAP:
                    self._discard(); return
                if len(self.buffer) >= 4 + length:
                    import base64
                    self.messages += 1
                    out.append(Binary(base64.b64encode(self.buffer[4:4 + length])))
                    self.buffer = b""; self.accepting = False   # one message per START
            if self.held and self.held_since is None:
                self.held_since = now
            return
        while b"\n" in self.buffer:
            line, self.buffer = self.buffer.split(b"\n", 1)
            if line:
                self.messages += 1; out.append(line)
        if len(self.buffer) > self.CAP:
            self._discard()
        if self.held and self.held_since is None:
            self.held_since = now

    def _discard(self):
        self.discarded += len(self.buffer); self.buffer = b""; self.accepting = False


def encode_message(value):
    """A bridge message line: base64 of zlib-compressed JSON (no newline)."""
    import base64, json, zlib
    return base64.b64encode(zlib.compress(json.dumps(value, separators=(",", ":"), default=str).encode(), 6))


def encode_binary(value):
    """A binary bridge message: zlib-compressed JSON (sent with
    message_frames(..., binary=True))."""
    import json, zlib
    return zlib.compress(json.dumps(value, separators=(",", ":"), default=str).encode(), 6)


MAX_DECOMPRESSED = 64 << 20


def decode_message(line):
    """A message line (base64): zlib JSON, or a packed reply (T51, packed.py)."""
    import base64, json, zlib
    data = base64.b64decode(line, validate=True)
    if data[:4] == b"STP1":
        from .packed import decode
        return decode(data)
    decomp = zlib.decompressobj()
    raw = decomp.decompress(data, MAX_DECOMPRESSED + 1)
    if decomp.unconsumed_tail or len(raw) > MAX_DECOMPRESSED:
        raise ValueError("compressed message exceeds %d bytes" % MAX_DECOMPRESSED)
    raw += decomp.flush()
    if len(raw) > MAX_DECOMPRESSED:
        raise ValueError("compressed message exceeds %d bytes" % MAX_DECOMPRESSED)
    return json.loads(raw)


def write_wav(path, interleaved):
    with wave.open(path, "wb") as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(RATE)
        w.writeframes(struct.pack("<%dh" % len(interleaved), *interleaved))


KNOWN_FRAME = "1acffc1d028034122a803e14"   # frame(b"hi", 0x1234, START); the Rust test checks the same


def fixture_message():
    return b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n'


def selftest():
    # Framing known answer (the Rust test checks the same bytes).
    f = frame(b"hi", 0x1234, True)
    print("frame(hi, 0x1234, START) =", f.hex())
    assert f.hex() == KNOWN_FRAME, f.hex()
    assert scramble(scramble(b"abc")) == b"abc"
    assert parse(f) == ((0x1234, True, b"hi"), len(f))
    rng = random.Random(7)
    cases = [("json", fixture_message()),
             ("random5k", bytes(rng.getrandbits(8) for _ in range(5000))),
             ("zeros3k", bytes(3000)), ("ones3k", b"\xff" * 3000)]
    for label, data in cases:
        pcm, lc, rc = stereo_pcm(data, sequence=65530)
        peak = max(abs(s) for s in pcm)
        for offset in (0, 1, 117, 239):
            reader, got = Reader(), b""
            for packet in packetize(lc, rc, offset=offset):
                for sequence, start, payload in reader.push(packet):
                    got += payload
            assert got == data, "%s offset %d: %d of %d bytes" % (label, offset, len(got), len(data))
            assert reader.crc_failures == 0
        print("%-9s %5d bytes -> %6d frames (%.3f s)  peak=%d  ok at packet offsets 0/1/117/239"
              % (label, len(data), len(pcm) // 2, len(pcm) / 2 / RATE, peak))

    # Messages: compressed JSON lines through the Assembler, in order and with a gap.
    value = {"id": "a1", "method": "get_context", "params": {"x": "y" * 3000}}
    line = encode_message(value) + b"\n"
    assert decode_message(line.strip()) == value
    frame_list, _ = message_frames(line, 7, chunk=100)
    assembler = Assembler()
    got = [m for f in frame_list for m in assembler.push(parse(f)[0])]
    assert [decode_message(m) for m in got] == [value]
    # Lose a frame of the first of two messages: only the second arrives.
    first, after = message_frames(encode_message({"n": 1}) + b"\n", 0, chunk=8)
    second, _ = message_frames(encode_message({"n": 2}) + b"\n", after, chunk=8)
    assembler, got = Assembler(), []
    for f in first[:2] + first[3:] + second:
        got += assembler.push(parse(f)[0])
    assert [decode_message(m) for m in got] == [{"n": 2}] and assembler.gaps == 1

    # Return path: one packet per frame, padded to 960 bytes, as the recorded
    # byte stream sees it - with a startup burst of repeats and reordering.
    pad = "%x" % rng.getrandbits(4 * 12000)     # incompressible: several frames
    stream_frames, _ = message_frames(encode_message({"n": 3, "pad": pad}) + b"\n", 65533, chunk=950)
    packets = [f + bytes(960 - len(f)) for f in stream_frames]
    assert len(packets) > 5
    order = [0, 1, 1, 3, 2, 2, 0] + list(range(4, len(packets)))
    reader, assembler, got = StreamReader(), Assembler(reorder=True), []
    for i, index in enumerate(order):
        for value in reader.push(bytes(37) if i == 0 else b""):
            pass
        for value in reader.push(packets[index]):
            got += assembler.push(value, now=i * 0.01)
    got += assembler.poll(10.0)
    assert [decode_message(m)["n"] for m in got] == [3], got
    print("return path: %d frames, %d repeats dropped, %d gaps" % (reader.frames, assembler.repeats, assembler.gaps))
    # A missing frame is given up after `hold`: that message is dropped, the next arrives.
    lost, nxt = message_frames(encode_message({"n": 4}) + b"\n", 9, chunk=6)
    kept, _ = message_frames(encode_message({"n": 5}) + b"\n", nxt, chunk=6)
    assembler, got = Assembler(reorder=True), []
    for i, f in enumerate(lost[:1] + lost[2:] + kept):
        got += assembler.push(parse(f)[0], now=0.0)
    got += assembler.poll(1.0)
    assert [decode_message(m)["n"] for m in got] == [5], got
    print("ok: the modelled encoder reproduces the codes in one continuous stream,")
    print("    the reader recovers the frames wherever the packets are cut, and the")
    print("    assembler drops repeats, reorders, and drops only messages with lost frames.")


def fixture():
    """Two agent packets for fixture_message() (code bytes, hex), cut so the
    frame straddles them, for the Rust interop test."""
    _, lc, rc = stereo_pcm(fixture_message())
    start = LEAD_FRAMES + PREAMBLE_FRAMES - 60   # the sync starts 60 frames into packet 0
    packets = packetize(lc[start:start + 480], rc[start:start + 480])
    for packet in packets:
        print(packet.hex())


def agent_packets(pcm, per_packet=240, offset=0):
    """Payloads as the agent sends them for interleaved stereo `pcm` (through
    the encoder model): each a 10-byte state header (right channel, then left:
    predicted, previous LE, step index) and the codes (left half, right half);
    the first
    packet `offset` frames long when given (even), a short last one zero padded."""
    left, right = Encoder(), Encoder()
    out = []
    pack = lambda cs: bytes((cs[i] << 4) | cs[i + 1] for i in range(0, len(cs), 2))
    frames, start = len(pcm) // 2, 0
    sizes = [offset] if offset else []
    while start + sum(sizes) < frames:
        sizes.append(per_packet)
    for size in sizes:
        header = b"".join(struct.pack("<hhB", e.predicted, e.previous, e.index) for e in (right, left))
        chunk = pcm[2 * start:2 * (start + size)]
        chunk += [0] * (2 * size - len(chunk))
        start += size
        lc = [left.encode(v) for v in chunk[0::2]]
        rc = [right.encode(v) for v in chunk[1::2]]
        out.append(header + pack(lc) + pack(rc))
    return out


def dense_fixture():
    """Agent payloads (hex, header included) carrying fixture_message() in the
    dense coding from a mid-swing state, for the Rust interop test."""
    frames_ = message_frames(fixture_message(), 0x2a)[0]
    pcm, _, _ = pcm_for_frames(frames_, lead=0, preamble=STREAM_PREAMBLE_FRAMES, dense=True)
    for packet in agent_packets(pcm + [0, 0] * 240, per_packet=240):
        print(packet.hex())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--fixture", action="store_true")
    ap.add_argument("--dense-fixture", action="store_true")
    ap.add_argument("--message")
    ap.add_argument("--wav")
    ap.add_argument("--level", type=int, default=CARRIER_LEVEL)
    args = ap.parse_args()
    if args.selftest:
        selftest(); return
    if args.fixture:
        fixture(); return
    if args.dense_fixture:
        dense_fixture(); return
    if args.message is None:
        ap.error("give --selftest, --fixture or --message")
    data = (args.message + "\n").encode("utf-8")   # newline: MCP stdio framing
    pcm, _, _ = stereo_pcm(data, args.level)
    if args.wav:
        write_wav(args.wav, pcm)
    print("%d bytes -> %d frames -> %d stereo frames (%.3f s)%s"
          % (len(data), len(frames(data)), len(pcm) // 2, len(pcm) / 2 / RATE,
             (" -> " + args.wav) if args.wav else " (use --wav to write)"))


if __name__ == "__main__":
    main()
