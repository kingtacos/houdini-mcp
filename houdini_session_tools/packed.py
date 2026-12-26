"""Packed replies for the PCoIP studio transport (T51), standard library only, both ends.

The relay crosses the internet, so its replies keep execute_python's caps (500 items per
list/dict, 50k characters). Over PCoIP nothing leaves the session, so a command that
asks for "packed" replies gets them whole, and numeric arrays travel as raw blocks instead
of JSON text:

    b"STP1" | u32 header length | zlib(JSON header) | blocks
    block = u32 raw length | u32 stored length | zlib(byte-shuffled raw bytes)

In the header each array is {"__packed__": n, "dtype": "<f4", "shape": [rows, 3]}.
Byte shuffling puts every value's first byte together, then every second byte, and so
on, which lets zlib find the repetition in float exponents and high bytes (outline
coordinates shrink to about a third). Lossless.

Packed holds an array between the ends: numpy arrays, array.array and bytes become
Packed on the studio side; the Mac gets Packed back (.tolist(), .numpy() when numpy is
installed, .save_npy(path) without it).
"""
import json
import struct
import sys
import zlib

MAGIC = b"STP1"
LEVEL = 6
_NATIVE = "<" if sys.byteorder == "little" else ">"
# array.array typecodes -> numpy dtype strings (sizes are the platform's).
_TYPECODES = {"b": "i1", "B": "u1", "h": "i2", "H": "u2", "i": "i%d", "I": "u%d", "l": "i%d", "L": "u%d",
              "q": "i8", "Q": "u8", "f": "f4", "d": "f8"}
_STRUCT = {"i1": "b", "u1": "B", "b1": "?", "i2": "h", "u2": "H", "i4": "i", "u4": "I", "i8": "q", "u8": "Q",
           "f2": "e", "f4": "f", "f8": "d"}


class Packed:
    """A numeric array as raw bytes, dtype (numpy style, e.g. '<f4') and shape."""

    __slots__ = ("data", "dtype", "shape")

    def __init__(self, data, dtype, shape):
        self.data, self.dtype, self.shape = bytes(data), str(dtype), tuple(int(n) for n in shape)
        count = 1
        for n in self.shape:
            count *= n
        if count * self.itemsize != len(self.data):
            raise ValueError("Packed: %d bytes do not hold shape %s of %s" % (len(self.data), self.shape, self.dtype))

    @property
    def itemsize(self):
        return int(self.dtype[2:])

    @property
    def nbytes(self):
        return len(self.data)

    @classmethod
    def from_value(cls, value):
        """A Packed for numpy arrays (numeric), array.array and bytes-like values, else None."""
        if isinstance(value, Packed):
            return value
        if isinstance(value, (bytes, bytearray, memoryview)):
            data = bytes(value)
            return cls(data, "|u1", (len(data),))
        try:
            import array
            if isinstance(value, array.array):
                kind = _TYPECODES[value.typecode]
                if "%d" in kind:
                    kind = kind % value.itemsize
                return cls(value.tobytes(), _NATIVE + kind, (len(value),))
        except KeyError:
            return None
        interface = getattr(value, "__array_interface__", None)
        if isinstance(interface, dict) and hasattr(value, "tobytes"):
            dtype = str(interface.get("typestr", ""))
            if len(dtype) >= 3 and dtype[1] in "biuf" and dtype[2:].isdigit():
                if dtype[0] == "|":
                    dtype = "|" + dtype[1:]
                return cls(value.tobytes(order="C"), dtype, interface.get("shape", ()))
        return None

    def tolist(self):
        code = _STRUCT[self.dtype[1:]]
        order = "<" if self.dtype[0] in "<|" else ">"
        flat = list(struct.unpack("%s%d%s" % (order, len(self.data) // self.itemsize, code), self.data))
        for size in reversed(self.shape[1:]):
            flat = [flat[i:i + size] for i in range(0, len(flat), size)]
        return flat

    def numpy(self):
        import numpy
        return numpy.frombuffer(self.data, dtype=self.dtype).reshape(self.shape)

    def save_npy(self, path):
        """Write a .npy file (format 1.0) without numpy."""
        header = "{'descr': '%s', 'fortran_order': False, 'shape': (%s), }" % (
            self.dtype, "".join("%d, " % n for n in self.shape) if len(self.shape) != 1 else "%d," % self.shape[0])
        header += " " * ((64 - (10 + len(header) + 1) % 64) % 64) + "\n"
        with open(path, "wb") as handle:
            handle.write(b"\x93NUMPY\x01\x00" + struct.pack("<H", len(header)) + header.encode("latin1"))
            handle.write(self.data)

    def summary(self):
        return {"dtype": self.dtype, "shape": list(self.shape), "bytes": len(self.data)}

    def __repr__(self):
        return "Packed(%s, shape=%s)" % (self.dtype, self.shape)

    def __eq__(self, other):
        return isinstance(other, Packed) and (self.data, self.dtype, self.shape) == (other.data, other.dtype, other.shape)


def shuffle(data, size):
    if size <= 1:
        return data
    return b"".join(data[i::size] for i in range(size))


def unshuffle(data, size):
    if size <= 1:
        return data
    count = len(data) // size
    out = bytearray(len(data))
    for i in range(size):
        out[i::size] = data[i * count:(i + 1) * count]
    return bytes(out)


def contains_packed(value, depth=0):
    if isinstance(value, Packed):
        return True
    if depth > 40:
        return False
    if isinstance(value, dict):
        return any(contains_packed(v, depth + 1) for v in value.values())
    if isinstance(value, (list, tuple)):
        return any(contains_packed(v, depth + 1) for v in value)
    return False


def to_plain(value, depth=0):
    """The same value with every Packed as a nested list (for JSON-only receivers)."""
    if isinstance(value, Packed):
        return value.tolist()
    if depth > 40:
        return value
    if isinstance(value, dict):
        return {k: to_plain(v, depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_plain(v, depth + 1) for v in value]
    return value


def encode(value, level=LEVEL):
    """A packed message: header JSON with array references, then the arrays' blocks."""
    blocks = []

    def strip(item, depth=0):
        if isinstance(item, Packed):
            blocks.append(item)
            return {"__packed__": len(blocks) - 1, "dtype": item.dtype, "shape": list(item.shape)}
        if depth > 40:
            return item
        if isinstance(item, dict):
            return {str(k): strip(v, depth + 1) for k, v in item.items()}
        if isinstance(item, (list, tuple)):
            return [strip(v, depth + 1) for v in item]
        return item

    header = zlib.compress(json.dumps(strip(value), separators=(",", ":"), default=str).encode(), level)
    out = [MAGIC, struct.pack("<I", len(header)), header]
    for block in blocks:
        stored = zlib.compress(shuffle(block.data, block.itemsize), level)
        out.append(struct.pack("<II", len(block.data), len(stored)))
        out.append(stored)
    return b"".join(out)


def is_packed(data):
    return data[:4] == MAGIC


def decode(data):
    if not is_packed(data):
        raise ValueError("not a packed message")
    (length,) = struct.unpack_from("<I", data, 4)
    at = 8 + length
    header = json.loads(zlib.decompress(data[8:at]))
    raw = []
    while at < len(data):
        size, stored = struct.unpack_from("<II", data, at)
        at += 8
        raw.append((data[at:at + stored], size))
        at += stored

    def restore(item, depth=0):
        if isinstance(item, dict):
            if set(item) == {"__packed__", "dtype", "shape"}:
                stored, size = raw[item["__packed__"]]
                block = zlib.decompress(stored)
                if len(block) != size:
                    raise ValueError("packed block %d: %d bytes, expected %d" % (item["__packed__"], len(block), size))
                return Packed(unshuffle(block, int(item["dtype"][2:])), item["dtype"], item["shape"])
            return {k: restore(v, depth + 1) for k, v in item.items()}
        if isinstance(item, list):
            return [restore(v, depth + 1) for v in item]
        return item

    return restore(header)


def selftest():
    import array, os, random, tempfile
    rng = random.Random(3)
    points = array.array("f", [rng.uniform(-900, 900) for _ in range(6000)])
    value = {"id": "x", "response": {"ok": True, "result": {
        "outline": Packed(points.tobytes(), _NATIVE + "f4", (3000, 2)), "raw": Packed.from_value(b"\x00\x01\xff"),
        "ints": Packed.from_value(array.array("i", range(1000))), "nested": [{"n": 1}, "text", None, 2.5]}}}
    data = encode(value)
    back = decode(data)
    assert back == value, "round trip"
    assert back["response"]["result"]["ints"].tolist() == list(range(1000))
    rows = back["response"]["result"]["outline"].tolist()
    assert len(rows) == 3000 and len(rows[0]) == 2 and abs(rows[5][1] - points[11]) < 1e-9
    text = json.dumps(to_plain(value)).encode()
    print("packed %d bytes; zlib JSON of the same %d bytes; raw floats %d bytes"
          % (len(data), len(zlib.compress(text, LEVEL)), len(points) * 4))
    # A smooth outline (the usual case) compresses far better shuffled.
    smooth = array.array("f", [500 * __import__("math").sin(k / 300.0) for k in range(6000)])
    shuffled = len(zlib.compress(shuffle(smooth.tobytes(), 4), LEVEL))
    plain = len(zlib.compress(smooth.tobytes(), LEVEL))
    print("smooth outline: shuffled %d bytes, unshuffled %d bytes, JSON %d bytes"
          % (shuffled, plain, len(zlib.compress(json.dumps(smooth.tolist()).encode(), LEVEL))))
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "a.npy")
        back["response"]["result"]["outline"].save_npy(path)
        blob = open(path, "rb").read()
        assert blob[:6] == b"\x93NUMPY" and (len(blob) - len(back["response"]["result"]["outline"].data)) % 64 == 0
        try:
            import numpy
            assert numpy.load(path).shape == (3000, 2)
            print("numpy reads the .npy")
        except ImportError:
            pass
    print("ok")


if __name__ == "__main__":
    selftest()
