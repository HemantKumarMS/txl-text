"""Screen a reversible integer Haar wavelet against clock deltas on matched lanes."""

import argparse
import hashlib
import json
import lzma
import re
import struct
import zlib
from pathlib import Path

from txl_text import COLUMN_FILTERS, append_uint, compress_column, header_lanes, read_uint


LANES = {"Linux.log": (2, 0), "Proxifier.log": (1, 1), "Zookeeper.log": (1, 2)}
CLOCKS = tuple(re.compile(rb"([01][0-9]|2[0-3]):([0-5][0-9]):([0-5][0-9])" + suffix)
               for suffix in (rb" ", rb"\] ", rb",([0-9]{3}) "))
CLOCK_SEARCHES = tuple(re.compile(rb"^" + pattern.pattern + rb"$", re.MULTILINE) for pattern in CLOCKS)
MAGIC = b"TCW1"
HEADER = struct.Struct("<4sBBQI")
METHODS = ("delta", "haar-clock", "haar-delta")


def haar(values: list[int]) -> list[int]:
    bands = []
    while len(values) > 1:
        detail = [right - left for left, right in zip(values[::2], values[1::2])]
        coarse = [left + change // 2 for left, change in zip(values[::2], detail)]
        if len(values) % 2:
            coarse.append(values[-1])
        values = coarse
        bands.append(detail)
    return values + [coefficient for band in reversed(bands) for coefficient in band]


def unhaar(values: list[int]) -> list[int]:
    lengths, length = [], len(values)
    while length > 1:
        lengths.append(length)
        length = (length + 1) // 2
    result, offset = values[:length], length
    for length in reversed(lengths):
        finer = []
        for i in range(length // 2):
            change = values[offset + i]
            left = result[i] - change // 2
            finer.extend((left, left + change))
        if length % 2:
            finer.append(result[-1])
        result = finer
        offset += length // 2
    return result


def clock_parts(lane: bytes, style: int):
    flags, literals, unwrapped, deltas = bytearray(), bytearray(), [], []
    period = 86_400_000 if style == 2 else 86_400
    time = 0
    for row in lane.split(b"\n"):
        match = CLOCKS[style].fullmatch(row)
        flags.append(match is None)
        if match is None:
            append_uint(literals, len(row))
            literals.extend(row)
        else:
            h, m, s = map(int, match.groups()[:3])
            value = h * 3600 + m * 60 + s
            if style == 2:
                value = value * 1000 + int(match[4])
            change = (value - time + period // 2) % period - period // 2
            time += change
            unwrapped.append(time)
            deltas.append(change)
    return flags, literals, unwrapped, deltas


def pack(flags: bytes, literals: bytes, coefficients: list[int], lane: bytes, style: int, method: int) -> bytes:
    integers = bytearray()
    for value in coefficients:
        append_uint(integers, 2 * value if value >= 0 else -2 * value - 1)
    out = bytearray(HEADER.pack(MAGIC, style, method, len(lane), zlib.crc32(lane)))
    for stream in (flags, literals, integers):
        payload = compress_column(stream)
        append_uint(out, len(payload))
        out.extend(payload)
    return bytes(out)


def unpack(blob: bytes) -> bytes:
    magic, style, method, size, checksum = HEADER.unpack_from(blob)
    if magic != MAGIC or style >= len(CLOCKS) or method >= len(METHODS):
        raise ValueError("invalid wavelet clock header")
    streams = []
    offset = HEADER.size
    for _ in range(3):
        width, offset = read_uint(blob, offset)
        end = offset + width
        if end > len(blob):
            raise ValueError("truncated wavelet clock stream")
        streams.append(lzma.decompress(blob[offset:end], format=lzma.FORMAT_RAW, filters=COLUMN_FILTERS))
        offset = end
    if offset != len(blob):
        raise ValueError("trailing wavelet clock data")
    flags, literals, integers = streams
    if any(flag > 1 for flag in flags) or not 1 <= len(flags) <= size + 1:
        raise ValueError("invalid wavelet clock event flags")
    values, offset = [], 0
    for _ in range(flags.count(0)):
        code, offset = read_uint(integers, offset)
        values.append((code >> 1) ^ -(code & 1))
    if offset != len(integers):
        raise ValueError("trailing wavelet clock integers")
    values = iter(unhaar(values) if method else values)
    rows = []
    position = time = 0
    for flag in flags:
        if flag:
            length, position = read_uint(literals, position)
            end = position + length
            if end > len(literals):
                raise ValueError("truncated wavelet clock literal")
            rows.append(literals[position:end])
            position = end
        else:
            value = next(values)
            time = value if method == 1 else time + value
            seconds, fraction = divmod(time, 1000) if style == 2 else (time, 0)
            hours, rem = divmod(seconds % 86_400, 3600)
            minutes, sec = divmod(rem, 60)
            suffix = (b" ", b"] ", f",{fraction:03d} ".encode())[style]
            rows.append(f"{hours:02d}:{minutes:02d}:{sec:02d}".encode() + suffix)
    lane = b"\n".join(rows)
    if position != len(literals) or len(lane) != size or zlib.crc32(lane) != checksum:
        raise ValueError("wavelet clock lane failed integrity check")
    return lane


def extended_clock(lane: bytes) -> bytes | None:
    alternatives = []
    for style in (1, 2):
        if not CLOCK_SEARCHES[style].search(lane):
            continue
        flags, literals, _, deltas = clock_parts(lane, style)
        if len(deltas) >= 16:
            alternatives.append(pack(flags, literals, deltas, lane, style, 0))
    return min(alternatives, key=len, default=None)


def measure(path: Path) -> dict:
    data = path.read_bytes()
    column, style = LANES[path.name]
    lane = list(header_lanes(data.split(b"\n"), 4))[column]
    flags, literals, clocks, deltas = clock_parts(lane, style)
    counts = {}
    for method, (name, values) in enumerate(zip(METHODS, (deltas, haar(clocks), haar(deltas)), strict=True)):
        archive = pack(flags, literals, values, lane, style, method)
        if unpack(archive) != lane:
            raise ValueError(f"{path}: {name} did not restore the clock lane")
        counts[name] = len(archive)
    print(f"{path.name}: " + ", ".join(f"{key}={value:,}" for key, value in counts.items()), flush=True)
    return {
        "name": path.name, "input_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
        "clock_lane": column, "lane_bytes": len(lane), "matching_rows": len(clocks), "lane_archives": counts,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="+", type=Path)
    parser.add_argument("--json", type=Path, required=True)
    args = parser.parse_args()
    results = {
        "method": "Clock lanes only, not complete log archives. Identical framing, flags, literals and LZMA2 settings.",
        "files": [measure(path) for path in args.files],
    }
    with args.json.open("x", encoding="utf-8") as output:
        json.dump(results, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
