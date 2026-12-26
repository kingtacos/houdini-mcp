"""Experimental Houdini 21 asset-format probe; never replaces the source.

This checks technical file compatibility, not entitlement to commercial use.
Only the tested NC packet and index layouts are supported. Embedded fallback
libraries are handled; external libraries are not. Commercial-session validation
is still required.
"""

import argparse
import gzip
import re
import struct
import subprocess
import tempfile
from pathlib import Path

from . import private_temp


PACKET_HEADER = re.compile(rb"HouNC\x1a[0-9a-f]{28}")


def read_index(data):
    """Read the length-delimited index of an embedded asset library."""
    if data[:4] != b"INDX" or len(data) < 16:
        raise ValueError("Unsupported asset-library index")
    count = struct.unpack_from(">I", data, 12)[0]
    if not 0 < count <= 4096:
        raise ValueError("Unsupported asset-library section count")
    cursor, entries = 16, []
    for _ in range(count):
        length = struct.unpack_from(">I", data, cursor)[0]
        cursor += 4
        if not 0 < length <= 4096:
            raise ValueError("Unsupported asset-library section name")
        name = data[cursor:cursor + length].rstrip(b"\0")
        cursor += length
        offset, size, timestamp = struct.unpack_from(">III", data, cursor)
        entries.append((name, offset, size, cursor))
        cursor += 12
    extent = cursor + max(offset + size for _, offset, size, _ in entries)
    if extent > len(data):
        raise ValueError("Truncated embedded asset library")
    return cursor, extent, entries


def rebuild_library(data):
    base, extent, entries = read_index(data)
    header, body = bytearray(data[:base]), bytearray()
    for name, offset, size, field_position in entries:
        section = data[base + offset:base + offset + size]
        if section.startswith(b"INDX"):
            section = rebuild_library(section)
        elif name == b"Contents" and section.startswith(b"HouNC\x1a"):
            section = rebuild_archive(section)
        elif name == b"Contents.gz":
            section = rebuild_contents(section) or section
        struct.pack_into(">II", header, field_position, len(body), len(section))
        body.extend(section)
    return bytes(header + body)


def rebuild_archive(data):
    """Retain record payloads, respecting nested libraries' binary lengths."""
    cursor, records = 0, []
    while cursor < len(data):
        match = PACKET_HEADER.match(data, cursor)
        if match is None:
            raise ValueError("Unsupported NC packet layout")
        name_end = data.find(b"\0", match.end(), match.end() + 1025)
        name = data[match.end():name_end]
        if name_end < 0 or not re.fullmatch(rb"[A-Za-z0-9_./:$! -]{1,1024}", name):
            raise ValueError("Ambiguous packet boundary or unsupported record name")
        payload_start = name_end + 1
        if name == b"NON_COMMERCIAL_FILE!!!":
            name, payload, cursor = b"TRAILER!!!", b"", payload_start
        elif data[payload_start:payload_start + 4] == b"INDX":
            _, length, _ = read_index(data[payload_start:])
            payload = rebuild_library(data[payload_start:payload_start + length])
            cursor = payload_start + length
        else:
            following = PACKET_HEADER.search(data, payload_start)
            if following is None:
                raise ValueError("Missing archive terminator")
            payload, cursor = data[payload_start:following.start()], following.start()
        records.append((name, payload))
    if not records or records[-1] != (b"TRAILER!!!", b""):
        raise ValueError("Unsupported archive terminator")

    archive = bytearray()
    for inode, (name, payload) in enumerate(records, 1):
        fields = [(1, 6), (inode, 6), (0o666, 6), (0, 6), (0, 6),
                  (1, 6), (0, 6), (0, 11), (len(name) + 1, 6), (len(payload), 11)]
        header = "070707" + "".join(format(value, "o").zfill(width)
                                    for value, width in fields)
        if len(header) != 76:
            raise ValueError("Record exceeds the supported archive size")
        archive.extend(header.encode("ascii") + name + b"\0" + payload)
    return bytes(archive)


def rebuild_contents(contents):
    data = gzip.decompress(contents)
    if b"HouNC\x1a" not in data[:10]:
        return None
    if len(data) < 4 or struct.unpack("<I", data[:4])[0] != len(data) - 4:
        raise ValueError("Unsupported embedded archive length")
    archive = rebuild_archive(data[4:])
    return gzip.compress(struct.pack("<I", len(archive)) + archive, mtime=0)


def convert(source, destination, hotl):
    source, destination = source.resolve(), destination.resolve()
    if destination.exists() or source == destination:
        raise ValueError("Destination must be a new file")
    if destination.suffix != ".hda":
        raise ValueError("Destination must end in .hda")
    with tempfile.TemporaryDirectory(prefix="houdini-asset-probe-", dir=private_temp.folder()) as temporary:
        expanded = Path(temporary) / "expanded"
        subprocess.run([str(hotl), "-x", str(expanded), str(source)], check=True)
        changed = 0
        for section in expanded.rglob("Contents.gz"):
            rebuilt = rebuild_contents(section.read_bytes())
            if rebuilt is not None:
                section.write_bytes(rebuilt)
                changed += 1
        candidate = Path(temporary) / "candidate.hda"
        if changed:
            subprocess.run([str(hotl), "-c", str(expanded), str(candidate)], check=True)
        else:
            # A native copy can retain standard contents despite a .hdanc filename.
            # Accept that case only when Houdini itself reports no NC definition.
            original_metadata = subprocess.run([str(hotl), "-V", str(source)],
                                               check=True, capture_output=True, text=True)
            if "non-commercial" in (original_metadata.stdout + original_metadata.stderr).lower():
                raise ValueError("Non-commercial contents use an unsupported layout")
            candidate.write_bytes(source.read_bytes())
        metadata = subprocess.run([str(hotl), "-V", str(candidate)],
                                  check=True, capture_output=True, text=True)
        if "non-commercial" in (metadata.stdout + metadata.stderr).lower():
            raise ValueError("Candidate still contains non-commercial assets")
        destination.write_bytes(candidate.read_bytes())
    return changed


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--hotl", required=True, type=Path)
    args = parser.parse_args()
    count = convert(args.source, args.destination, args.hotl)
    print(f"Created test candidate: {args.destination} ({count} embedded archives)")
