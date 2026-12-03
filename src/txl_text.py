"""Pack, unpack, and benchmark byte-exact TXL archives."""

import argparse
import bz2
import hashlib
import io
import json
import lzma
import random
import re
import struct
import sys
import time
import zipfile
import zlib
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from functools import partial
from ipaddress import AddressValueError, IPv4Address
from pathlib import Path
from typing import Callable


__version__ = "0.2.0"
HEADER = struct.Struct("<4sBBQI")
MAGIC = b"TXL1"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
PNG_ARCHIVE_MAGIC = b"TXP1"
PNG_INSTALL = 'install PNG support with python -m pip install "txl-text[png]" (or ".[png]" from source)'
BIT_WIDTHS = (1,) * 8
OCTAL_WIDTHS = (2, 3, 3)
HEX_WIDTHS = (4, 4)
DIGIT_FIELDS = re.compile(rb"[0-9]{1,18}")
HEADER_FIELDS = re.compile(rb"[ \t]+")
IPV4_FIELDS = re.compile(rb"(?<![0-9.])(?:[0-9]{1,3}\.){3}[0-9]{1,3}(?![0-9.])")
CLOCK_FIELDS = re.compile(rb"(?m)^(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9] (?=\n|\Z)")
COLUMN_COUNTS = (2, 4, 6, 9)
IPV4_COLUMN_MODE = 11  # Column references occupy modes 2 through 10.
JOINT_COLUMN_MODE = 12
CLOCK_COLUMN_MODE = 13
DAY_SECONDS = 86_400
COLUMN_FILTERS = [{"id": lzma.FILTER_LZMA2, "preset": 9 | lzma.PRESET_EXTREME,
                   "dict_size": 16 * 1024 * 1024}]


def split_case(data: bytes) -> bytes:
    mask = bytearray()
    bit = flags = 0
    for byte in data:
        if 65 <= byte <= 90 or 97 <= byte <= 122:
            flags |= (65 <= byte <= 90) << bit
            bit += 1
            if bit == 8:
                mask.append(flags)
                bit = flags = 0
    if bit:
        mask.append(flags)
    return data.lower() + mask


def join_case(data: bytes, size: int) -> bytes:
    text = bytearray(data[:size])
    mask = memoryview(data)[size:]
    if len(text) != size:
        raise ValueError("truncated case text")
    bit = 0
    for i, byte in enumerate(text):
        if 97 <= byte <= 122:
            if bit // 8 >= len(mask):
                raise ValueError("truncated case mask")
            if mask[bit // 8] & (1 << (bit % 8)):
                text[i] -= 32
            bit += 1
    if len(mask) != (bit + 7) // 8:
        raise ValueError("wrong case mask length")
    return bytes(text)


def split_planes(data: bytes | bytearray, widths: tuple[int, ...]) -> bytes:
    result = bytearray()
    shift = 8
    for width in widths:
        shift -= width
        mask = (1 << width) - 1
        pending = bits = 0
        for byte in data:
            pending = (pending << width) | ((byte >> shift) & mask)
            bits += width
            if bits >= 8:
                bits -= 8
                result.append(pending >> bits)
                pending &= (1 << bits) - 1
        if bits:
            result.append(pending << (8 - bits))
    return bytes(result)


def join_planes(data: bytes, size: int, widths: tuple[int, ...]) -> bytes:
    if len(data) != sum((size * width + 7) // 8 for width in widths):
        raise ValueError("wrong packed plane length")
    result = bytearray(size)
    offset, shift = 0, 8
    for width in widths:
        shift -= width
        pending = bits = 0
        mask = (1 << width) - 1
        for i in range(size):
            if bits < width:
                pending = (pending << 8) | data[offset]
                offset += 1
                bits += 8
            bits -= width
            result[i] |= ((pending >> bits) & mask) << shift
            pending &= (1 << bits) - 1
    return bytes(result)


def append_uint(out: bytearray, value: int) -> None:
    while value >= 128:
        out.append((value & 127) | 128)
        value >>= 7
    out.append(value)


def read_uint(data: bytes, offset: int) -> tuple[int, int]:
    value = 0
    for shift in range(0, 64, 7):
        if offset >= len(data):
            break
        byte = data[offset]
        offset += 1
        value |= (byte & 127) << shift
        if byte < 128:
            return value, offset
    raise ValueError("invalid row integer")


def split_rows(data: bytes, prefix: int = 0, hex_planes: bool = False) -> bytes:
    rows = data.split(b"\n")
    lengths, residual = bytearray(), bytearray()
    append_uint(lengths, len(rows))
    history = {}
    for row in rows:
        append_uint(lengths, len(row))
        key, tail = row[:prefix], row[prefix:]
        previous = history.get(key, b"")
        residual.extend(key)
        residual.extend((byte - old) & 255 for byte, old in zip(tail, previous))
        residual.extend(tail[len(previous):])
        history[key] = tail
    # Keep row lengths separate so repeated lengths and pixel residuals do not interrupt each other.
    return bytes(lengths) + (split_planes(residual, HEX_WIDTHS) if hex_planes else residual)


def join_rows(data: bytes, size: int, prefix: int = 0, hex_planes: bool = False) -> bytes:
    count, offset = read_uint(data, 0)
    if not 1 <= count <= min(size + 1, len(data) - offset):
        raise ValueError("invalid row count")
    lengths = []
    for _ in range(count):
        length, offset = read_uint(data, offset)
        lengths.append(length)
    residual_size = size - (count - 1)
    if sum(lengths) != residual_size:
        raise ValueError("row lengths do not match original size")
    residual = data[offset:]
    if hex_planes:
        residual = join_planes(residual, residual_size, HEX_WIDTHS)
    if len(residual) != residual_size:
        raise ValueError("wrong row residual length")

    rows, history = [], {}
    offset = 0
    for length in lengths:
        key_end = offset + min(prefix, length)
        end = offset + length
        key, tail = residual[offset:key_end], residual[key_end:end]
        previous = history.get(key, b"")
        restored = bytes((delta + old) & 255 for delta, old in zip(tail, previous))
        restored += tail[len(previous):]
        rows.append(key + restored)
        history[key] = restored
        offset = end
    return b"\n".join(rows)


def split_templates(data: bytes, predict: bool = True) -> bytes:
    templates = {}
    field_sets, order = [], bytearray()
    rows = data.split(b"\n")
    for row in rows:
        key = tuple(DIGIT_FIELDS.split(row))
        if key not in templates:
            templates[key] = len(field_sets)
            field_sets.append([[] for _ in key[1:]])
        index = templates[key]
        append_uint(order, index)
        for column, token in zip(field_sets[index], DIGIT_FIELDS.findall(row)):
            column.append((len(token), int(token)))

    out = bytearray()
    append_uint(out, len(rows))
    append_uint(out, len(templates))
    for key in templates:
        append_uint(out, len(key))
        for literal in key:
            append_uint(out, len(literal))
            out.extend(literal)
    out.extend(order)
    # Predict numbers down aligned columns; record digit widths to preserve leading zeros.
    for fields in field_sets:
        for column in fields:
            out.extend(width for width, _ in column)
            previous = 0
            for _, value in column:
                delta = value - previous
                append_uint(out, 2 * delta if delta >= 0 else -2 * delta - 1)
                if predict:
                    previous = value
    return bytes(out)


def join_templates(data: bytes, size: int, predict: bool = True) -> bytes:
    row_count, offset = read_uint(data, 0)
    template_count, offset = read_uint(data, offset)
    if not 1 <= template_count <= row_count <= min(size + 1, len(data) - offset):
        raise ValueError("invalid template or row count")
    templates = []
    for _ in range(template_count):
        literal_count, offset = read_uint(data, offset)
        if not 1 <= literal_count <= len(data) - offset:
            raise ValueError("invalid template literal count")
        literals = []
        for _ in range(literal_count):
            length, offset = read_uint(data, offset)
            if length > len(data) - offset:
                raise ValueError("truncated template literal")
            literals.append(data[offset:offset + length])
            offset += length
        templates.append(literals)

    groups = [[] for _ in templates]
    for row_index in range(row_count):
        index, offset = read_uint(data, offset)
        if index >= template_count:
            raise ValueError("invalid template ID")
        groups[index].append(row_index)

    rows = [b""] * row_count
    remaining = size - row_count + 1
    for literals, indices in zip(templates, groups):
        remaining -= sum(map(len, literals)) * len(indices)
        if not indices or remaining < 0:
            raise ValueError("invalid template expansion")
        group = [bytearray(literals[0]) for _ in indices]
        for literal in literals[1:]:
            end = offset + len(indices)
            widths = memoryview(data)[offset:end]
            if len(widths) != len(indices):
                raise ValueError("truncated template digit widths")
            offset, previous = end, 0
            for row, width in zip(group, widths):
                encoded, offset = read_uint(data, offset)
                value = previous + ((encoded >> 1) ^ -(encoded & 1))
                remaining -= width
                if not 1 <= width <= 18 or not 0 <= value < 10 ** width or remaining < 0:
                    raise ValueError("invalid template number")
                row.extend(str(value).zfill(width).encode("ascii"))
                row.extend(literal)
                if predict:
                    previous = value
        for index, row in zip(indices, group):
            rows[index] = row
    if offset != len(data) or remaining:
        raise ValueError("wrong template payload size")
    return b"\n".join(rows)


def split_ipv4_tokens(data: bytes) -> tuple[bytes, list[bytes]] | None:
    if b"\0" in data:
        return None
    skeleton, addresses = bytearray(), []
    offset = 0
    for match in IPV4_FIELDS.finditer(data):
        try:
            address = IPv4Address(match[0].decode("ascii")).packed
        except AddressValueError:
            continue
        skeleton.extend(data[offset:match.start()])
        skeleton.append(0)
        addresses.append(address)
        offset = match.end()
    if not addresses:
        return None
    skeleton.extend(data[offset:])
    return bytes(skeleton), addresses


def split_ipv4_dictionary(data: bytes) -> bytes | None:
    tokens = split_ipv4_tokens(data)
    if tokens is None:
        return None
    return pack_ipv4_dictionary(*tokens)


def pack_ipv4_dictionary(skeleton: bytes, addresses: list[bytes]) -> bytes:
    dictionary, ids = {}, bytearray()
    for address in addresses:
        append_uint(ids, dictionary.setdefault(address, len(dictionary)))

    payload = bytearray()
    for value in (len(dictionary), len(skeleton), len(ids)):
        append_uint(payload, value)
    payload.extend(b"".join(dictionary))
    payload.extend(ids)
    payload.extend(skeleton)
    return bytes(payload)


def join_ipv4_dictionary(data: bytes, size: int) -> bytes:
    count, offset = read_uint(data, 0)
    skeleton_size, offset = read_uint(data, offset)
    ids_size, offset = read_uint(data, offset)
    dictionary_end = offset + 4 * count
    ids_end = dictionary_end + ids_size
    if not 1 <= count <= ids_size <= size or skeleton_size > size or ids_end + skeleton_size != len(data):
        raise ValueError("invalid IPv4 dictionary lengths")

    dictionary = [data[i:i + 4] for i in range(offset, dictionary_end, 4)]
    return restore_ipv4(data[ids_end:], data[dictionary_end:ids_end], dictionary, size)


def restore_ipv4(skeleton: bytes, ids: bytes, addresses: list[bytes], size: int) -> bytes:
    dictionary = [str(IPv4Address(address)).encode("ascii") for address in addresses]
    literals = skeleton.split(b"\0")
    restored = bytearray(literals[0])
    cursor = 0
    for literal in literals[1:]:
        index, cursor = read_uint(ids, cursor)
        if index >= len(dictionary):
            raise ValueError("invalid IPv4 dictionary reference")
        if len(restored) + len(dictionary[index]) + len(literal) > size:
            raise ValueError("wrong IPv4 dictionary payload size")
        restored.extend(dictionary[index])
        restored.extend(literal)
    if cursor != len(ids) or len(restored) != size:
        raise ValueError("wrong IPv4 dictionary payload size")
    return bytes(restored)


def transition_order(addresses: list[bytes], numeric: list[bytes]) -> list[bytes]:
    successors: dict[bytes, Counter[bytes]] = defaultdict(Counter)
    previous = addresses[0]
    for current in addresses[1:]:
        if current != previous:
            successors[previous][current] += 1
        previous = current

    order, seen = [], set()
    for start in numeric:
        current = start
        while current not in seen:
            order.append(current)
            seen.add(current)
            current = next((address for address, _ in successors[current].most_common()
                            if address not in seen), current)
    return order


def ipv4_joint_payloads(skeleton: bytes, addresses: list[bytes]):
    predicted = split_templates(skeleton)
    encounter = list(dict.fromkeys(addresses))
    numeric = sorted(encounter)
    for mode, order in enumerate((encounter, numeric, transition_order(addresses, numeric))):
        indexes = {address: i for i, address in enumerate(order)}
        ids = bytearray()
        for address in addresses:
            append_uint(ids, indexes[address])

        payload = bytearray([mode])
        for value in (len(order), len(skeleton), len(ids)):
            append_uint(payload, value)
        if mode == 0:
            payload.extend(b"".join(order))
        else:
            payload.extend(order[0])
            previous = int.from_bytes(order[0], "big")
            for address in order[1:]:
                value = int.from_bytes(address, "big")
                delta = value - previous
                encoded = delta if mode == 1 else (2 * delta if delta >= 0 else -2 * delta - 1)
                append_uint(payload, encoded)
                previous = value
        payload.extend(ids)
        payload.extend(predicted)
        yield payload


def join_ipv4_joint(data: bytes, size: int) -> bytes:
    if not data or data[0] > 2:
        raise ValueError("invalid joint IPv4 dictionary mode")
    mode = data[0]
    count, offset = read_uint(data, 1)
    skeleton_size, offset = read_uint(data, offset)
    ids_size, offset = read_uint(data, offset)
    dictionary_limit = len(data) - ids_size
    if (not 1 <= count <= min(ids_size, skeleton_size) or max(ids_size, skeleton_size) > size
            or offset + 4 + (count - 1) * (4 if mode == 0 else 1) > dictionary_limit):
        raise ValueError("invalid joint IPv4 lengths")

    if mode == 0:
        end = offset + 4 * count
        dictionary = [data[i:i + 4] for i in range(offset, end, 4)]
        offset = end
    else:
        dictionary = [data[offset:offset + 4]]
        previous = int.from_bytes(dictionary[0], "big")
        offset += 4
        for _ in range(count - 1):
            delta, offset = read_uint(data, offset)
            previous += delta if mode == 1 else (delta >> 1) ^ -(delta & 1)
            if offset > dictionary_limit or not 0 <= previous < 1 << 32:
                raise ValueError("invalid joint IPv4 address")
            dictionary.append(previous.to_bytes(4, "big"))

    end = offset + ids_size
    skeleton = join_templates(data[end:], skeleton_size)
    return restore_ipv4(skeleton, data[offset:end], dictionary, size)


def compress_column(column: bytes | bytearray) -> bytes:
    return lzma.compress(column, format=lzma.FORMAT_RAW, filters=COLUMN_FILTERS)


def pack_clock_lane(lane: bytes) -> bytes | None:
    if not CLOCK_FIELDS.search(lane):
        return None
    flags, deltas, literals = bytearray(), bytearray(), bytearray()
    previous = 0
    for row in lane.split(b"\n"):
        if CLOCK_FIELDS.fullmatch(row):
            seconds = int(row[:2]) * 3600 + int(row[3:5]) * 60 + int(row[6:8])
            delta = (seconds - previous + DAY_SECONDS // 2) % DAY_SECONDS - DAY_SECONDS // 2
            flags.append(0)
            append_uint(deltas, 2 * delta if delta >= 0 else -2 * delta - 1)
            previous = seconds
        else:
            flags.append(1)
            append_uint(literals, len(row))
            literals.extend(row)

    streams = [compress_column(stream) for stream in (flags, deltas, literals)]
    result = bytearray()
    for stream in streams:
        append_uint(result, len(stream))
        result.extend(stream)
    return bytes(result)


def unpack_clock_lane(payload: bytes, size: int) -> bytes:
    streams, offset = [], 0
    for _ in range(3):
        length, offset = read_uint(payload, offset)
        end = offset + length
        if end > len(payload):
            raise ValueError("truncated clock lane")
        streams.append(lzma.decompress(payload[offset:end], format=lzma.FORMAT_RAW, filters=COLUMN_FILTERS))
        offset = end
    flags, deltas, literals = streams
    if offset != len(payload) or not 1 <= len(flags) <= size + 1:
        raise ValueError("invalid clock lane")
    rows = []
    d = e = seconds = 0
    remaining = size - len(flags) + 1
    for flag in flags:
        if flag == 0:
            value, d = read_uint(deltas, d)
            if value >= DAY_SECONDS:
                raise ValueError("invalid clock delta")
            seconds = (seconds + ((value >> 1) ^ -(value & 1))) % DAY_SECONDS
            hours, rest = divmod(seconds, 3600)
            minutes, sec = divmod(rest, 60)
            row = f"{hours:02d}:{minutes:02d}:{sec:02d} ".encode("ascii")
        elif flag == 1:
            length, e = read_uint(literals, e)
            if e + length > len(literals) or length > remaining:
                raise ValueError("truncated clock literal")
            row = literals[e:e + length]
            e += length
        else:
            raise ValueError("invalid clock row flag")
        remaining -= len(row)
        if remaining < 0:
            raise ValueError("invalid clock expansion")
        rows.append(row)
    if d != len(deltas) or e != len(literals) or remaining:
        raise ValueError("wrong clock payload size")
    return b"\n".join(rows)


def header_lanes(rows: list[bytes], columns: int):
    lanes: list[list[bytes]] = [[] for _ in range(columns + 1)]
    for row in rows:
        pos = filled = 0
        for boundary in HEADER_FIELDS.finditer(row):
            end = boundary.end()
            lanes[filled].append(row[pos:end])
            pos = end
            filled += 1
            if filled == columns:
                break
        for lane in lanes[filled:columns]:
            lane.append(b"")
        lanes[-1].append(row[pos:])

    return (b"\n".join(parts) for parts in lanes)


def header_column_candidates(lane: bytes, ipv4: bool, joint: bool, clock: bool):
    raw = compress_column(lane)
    delta = compress_column(split_templates(lane))
    legacy = (1, delta) if len(delta) < len(raw) else (0, raw)
    if clock and (packed := pack_clock_lane(lane)) is not None and len(packed) < len(legacy[1]):
        legacy = CLOCK_COLUMN_MODE, packed
    alternatives = ()
    tokens = split_ipv4_tokens(lane) if ipv4 or joint else None
    if tokens is None:
        return legacy, alternatives
    if ipv4:
        packed = compress_column(pack_ipv4_dictionary(*tokens))
        if len(packed) < len(legacy[1]):
            legacy = IPV4_COLUMN_MODE, packed
    if joint:
        alternatives = tuple((JOINT_COLUMN_MODE, compress_column(payload))
                             for payload in ipv4_joint_payloads(*tokens))
    return legacy, alternatives


def append_header_lane(out: bytearray, mode: int, size: int, payload: bytes) -> None:
    out.append(mode)
    append_uint(out, size)
    append_uint(out, len(payload))
    out.extend(payload)


def pack_header_variants(rows: list[bytes], columns: int, ipv4: bool, joint: bool,
                         compare_orders: bool = False, clock: bool = False) -> list[bytes]:
    # Ablations share lane encodes; the ordinary path only builds the adaptive archive.
    results = [bytearray([columns]) for _ in range(4 if compare_orders else 1)]
    seen = {}
    for index, lane in enumerate(header_lanes(rows, columns)):
        if lane in seen:
            for result in results:
                append_uint(result, 2 + seen[lane])
            continue
        seen[lane] = index
        legacy, alternatives = header_column_candidates(lane, ipv4 and index == columns, joint, clock)
        adaptive = min((legacy, *alternatives), key=lambda candidate: len(candidate[1]))
        choices = [adaptive]
        if compare_orders:
            choices.extend((legacy if len(legacy[1]) <= len(candidate[1]) else candidate)
                           for candidate in (alternatives or (legacy,) * 3))
        for result, (mode, payload) in zip(results, choices):
            append_header_lane(result, mode, len(lane), payload)
    return [bytes(result) for result in results]


def pack_header_columns(rows: list[bytes], columns: int, ipv4: bool = False, joint: bool = False,
                        clock: bool = False) -> bytes:
    return pack_header_variants(rows, columns, ipv4, joint, clock=clock)[0]


def split_header_columns(data: bytes, ipv4: bool = False, joint: bool = False, clock: bool = False) -> bytes:
    rows = data.split(b"\n")
    return min((pack_header_columns(rows, count, ipv4, joint, clock) for count in COLUMN_COUNTS), key=len)


def decode_column(payload: bytes, size: int, mode: int) -> bytes:
    try:
        if mode == CLOCK_COLUMN_MODE:
            lane = unpack_clock_lane(payload, size)
        else:
            lane = lzma.decompress(payload, format=lzma.FORMAT_RAW, filters=COLUMN_FILTERS)
    except lzma.LZMAError as exc:
        raise ValueError("invalid header column stream") from exc
    if mode == 1:
        lane = join_templates(lane, size)
    elif mode == IPV4_COLUMN_MODE:
        lane = join_ipv4_dictionary(lane, size)
    elif mode == JOINT_COLUMN_MODE:
        lane = join_ipv4_joint(lane, size)
    if len(lane) != size:
        raise ValueError("wrong header column size")
    return lane


def decode_header_columns(
    data: bytes, size: int, ipv4: bool = False, joint: bool = False, clock: bool = False,
    extra_modes: dict[int, Callable[[bytes], bytes]] | None = None,
) -> list[list[bytes]]:
    if not data or data[0] not in COLUMN_COUNTS:
        raise ValueError("invalid header column count")
    columns, offset = [], 1
    for column in range(data[0] + 1):
        mode, offset = read_uint(data, offset)
        uses_ipv4 = ipv4 and column == data[0] and mode == IPV4_COLUMN_MODE
        uses_joint = joint and mode == JOINT_COLUMN_MODE
        uses_clock = clock and mode == CLOCK_COLUMN_MODE
        extra = extra_modes.get(mode) if extra_modes else None
        if mode >= 2 and not (uses_ipv4 or uses_joint or uses_clock or extra):
            if mode - 2 >= len(columns):
                raise ValueError("invalid header column reference")
            columns.append(columns[mode - 2])
            continue
        lane_size, offset = read_uint(data, offset)
        length, offset = read_uint(data, offset)
        end = offset + length
        if lane_size > size or end > len(data):
            raise ValueError("truncated header column")
        if extra is None:
            lane = decode_column(data[offset:end], lane_size, mode)
        else:
            lane = extra(data[offset:end])
            if len(lane) != lane_size:
                raise ValueError("wrong header column size")
        columns.append(lane.split(b"\n"))
        offset = end
    if offset != len(data) or any(len(lane) != len(columns[0]) for lane in columns):
        raise ValueError("mismatched header columns")
    return columns


def join_header_columns(data: bytes, size: int, ipv4: bool = False, joint: bool = False,
                        clock: bool = False) -> bytes:
    columns = decode_header_columns(data, size, ipv4, joint, clock)
    return b"\n".join(b"".join(row) for row in zip(*columns))


def deflate(data: bytes) -> bytes:
    encoder = zlib.compressobj(level=9, wbits=-15)
    return encoder.compress(data) + encoder.flush()


@dataclass(frozen=True)
class Codec:
    name: str
    compress: Callable[[bytes], bytes]
    decompress: Callable[[bytes], bytes]


@dataclass(frozen=True)
class Transform:
    name: str
    forward: Callable[[bytes], bytes]
    inverse: Callable[[bytes, int], bytes]
    opt_in: bool = False


# Tuple positions are format IDs. Append new entries without reordering existing entries.
CODECS = (
    Codec("deflate", deflate, partial(zlib.decompress, wbits=-15)),
    Codec("bzip2", partial(bz2.compress, compresslevel=9), bz2.decompress),
    Codec("lzma2", partial(lzma.compress, preset=9 | lzma.PRESET_EXTREME), lzma.decompress),
)
TRANSFORMS = (
    Transform("raw", bytes, lambda data, size: data),
    Transform("case-mask", split_case, join_case),
    Transform("bit-planes", partial(split_planes, widths=BIT_WIDTHS),
              partial(join_planes, widths=BIT_WIDTHS)),
    Transform("octal-planes", partial(split_planes, widths=OCTAL_WIDTHS),
              partial(join_planes, widths=OCTAL_WIDTHS)),
    Transform("hex-planes", partial(split_planes, widths=HEX_WIDTHS),
              partial(join_planes, widths=HEX_WIDTHS)),
    Transform("line-up", split_rows, join_rows),
    Transform("prefix-up", partial(split_rows, prefix=4), partial(join_rows, prefix=4)),
    Transform("prefix-up+hex", partial(split_rows, prefix=4, hex_planes=True),
              partial(join_rows, prefix=4, hex_planes=True)),
    Transform("template-delta", split_templates, join_templates),
    Transform("template-columns", partial(split_templates, predict=False),
              partial(join_templates, predict=False)),
    Transform("header-columns", split_header_columns, join_header_columns, opt_in=True),
    Transform("header-columns-ipv4", partial(split_header_columns, ipv4=True),
              partial(join_header_columns, ipv4=True), opt_in=True),
    Transform("header-columns-joint", partial(split_header_columns, ipv4=True, joint=True),
              partial(join_header_columns, ipv4=True, joint=True), opt_in=True),
    Transform("header-columns-typed", partial(split_header_columns, ipv4=True, joint=True, clock=True),
              partial(join_header_columns, ipv4=True, joint=True, clock=True), opt_in=True),
)


def png_backend():
    try:
        if __package__:
            from . import txl_png
        else:
            import txl_png
    except ModuleNotFoundError as exc:
        if exc.name not in ("PIL", "numpy"):
            raise
        raise ValueError(PNG_INSTALL) from exc
    return txl_png


def unpack_bytes(archive: bytes) -> bytes:
    if archive.startswith(PNG_ARCHIVE_MAGIC):
        return png_backend().unpack_image(archive)
    if len(archive) < HEADER.size:
        raise ValueError("truncated archive")
    magic, codec, transform, size, checksum = HEADER.unpack_from(archive)
    if magic != MAGIC or codec >= len(CODECS) or transform >= len(TRANSFORMS):
        raise ValueError("not a supported TXL archive")
    try:
        payload = CODECS[codec].decompress(archive[HEADER.size:])
    except (EOFError, OSError, lzma.LZMAError, zlib.error) as exc:
        raise ValueError("invalid codec stream") from exc
    data = TRANSFORMS[transform].inverse(payload, size)
    if len(data) != size or zlib.crc32(data) != checksum:
        raise ValueError("archive integrity check failed")
    return data


@dataclass(frozen=True)
class Trial:
    codec: str
    transform: str
    archive_bytes: int
    encode_s: float
    decode_s: float


def trials(data: bytes, codecs=None, transforms=None, *, include_fallbacks=True):
    if transforms and include_fallbacks:
        transforms = set(transforms)
        family = ("header-columns", "header-columns-ipv4", "header-columns-joint", "header-columns-typed")
        for index in range(len(family) - 1, 0, -1):
            if family[index] in transforms:
                transforms.update(family[:index])
                break
    checksum = zlib.crc32(data)
    for transform_id, transform in enumerate(TRANSFORMS):
        if transforms and transform.name not in transforms and transform_id != 0:
            continue
        if transform.opt_in and not transforms:
            continue
        started = time.perf_counter()
        payload = transform.forward(data)
        transform_s = time.perf_counter() - started
        for codec_id, codec in enumerate(CODECS):
            if codecs and codec.name not in codecs:
                continue
            started = time.perf_counter()
            archive = HEADER.pack(MAGIC, codec_id, transform_id, len(data), checksum)
            archive += codec.compress(payload)
            encode_s = transform_s + (time.perf_counter() - started)
            started = time.perf_counter()
            restored = unpack_bytes(archive)
            decode_s = time.perf_counter() - started
            if restored != data:
                raise ValueError(f"round trip failed: {codec.name}/{transform.name}")
            yield Trial(codec.name, transform.name, len(archive), encode_s, decode_s), archive


def native_zip_size(name: str, data: bytes) -> int:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(zipfile.ZipInfo(name), data, zipfile.ZIP_DEFLATED, compresslevel=9)
    with zipfile.ZipFile(buffer) as archive:
        if archive.read(name) != data:
            raise ValueError("ZIP round trip failed")
    return buffer.getbuffer().nbytes


def demo_inputs():
    rng = random.Random(205)
    subjects = ("garden", "engine", "painter", "window", "signal", "letter", "market", "reader")
    verbs = ("revealed", "reflected", "followed", "recorded", "changed", "remembered")
    sentences = []
    for i in range(1800):
        sentence = (f"the {rng.choice(subjects)} {rng.choice(verbs)} the "
                    f"{rng.choice(subjects)} before the {rng.choice(subjects)} arrived.")
        casing = rng.randrange(20)
        if casing == 0:
            sentence = sentence.upper()
        elif casing < 4:
            sentence = sentence.title()
        elif i % 9 == 0:
            sentence = sentence.capitalize()
        sentences.append(sentence + ("\n" if i % 9 == 8 else " "))
    yield "demo-prose.txt", "".join(sentences).encode("ascii")

    fixed = []
    interleaved = []
    for i in range(2200):
        clock = f"18:{(i // 60) % 60:02}:{i % 60:02}"
        host, ms = rng.randrange(12), rng.randrange(8, 190)
        fixed.append(f"{clock} host={host:02} seq={i:06} elapsed={ms:03}ms status=200\r\n")
        kind = rng.randrange(4)
        if kind == 0:
            interleaved.append(f"INFO {clock} host={host:02} request={i:06} elapsed={ms:03}ms")
        elif kind == 1:
            interleaved.append(f"WARN host {host:02} retried request {i:06} ({ms}ms)")
        elif kind == 2:
            interleaved.append(f"ERRO {clock} request {i:06} failed: code={500 + host}")
        else:
            interleaved.append(f"DEBG queue {host:02} scanned {ms} items for {i:06}")
    yield "demo-fixed.log", "".join(fixed).encode("ascii")
    yield "demo-interleaved.log", "\n".join(interleaved).encode("ascii")
    yield "demo-noise.bin", rng.randbytes(65536)


def benchmark(name: str, data: bytes, codecs, transforms, show_all: bool, *, include_fallbacks=True) -> dict:
    print(f"\n{name}: {len(data):,} original bytes", flush=True)
    results = [trial for trial, _ in trials(data, codecs, transforms, include_fallbacks=include_fallbacks)]
    native = {}
    for codec in CODECS:
        rows = [trial for trial in results if trial.codec == codec.name]
        if not rows:
            continue
        raw, *variants = rows
        native[codec.name] = (native_zip_size(name, data) if codec.name == "deflate"
                              else raw.archive_bytes - HEADER.size)
        showing = variants
        if variants and not show_all:
            showing = [min(variants, key=lambda row: row.archive_bytes)]
        print(f"  {codec.name:7} native {native[codec.name]:>10,} B | framed raw {raw.archive_bytes:>10,} B")
        for row in showing:
            gain = raw.archive_bytes - row.archive_bytes
            print(f"    {row.transform:15} {row.archive_bytes:>10,} B | {gain:>+10,} B saved vs framed raw")
    best = min(results, key=lambda row: row.archive_bytes)
    native_best = min(native, key=native.get)
    gain = native[native_best] - best.archive_bytes
    print(f"  Best lab: {best.codec}/{best.transform} ({best.archive_bytes:,} B); "
          f"{gain:+,} B saved vs best native {native_best} ({native[native_best]:,} B)")
    return {
        "name": name, "input_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
        "native_bytes": native, "trials": [asdict(row) for row in results],
    }


def add_filters(parser: argparse.ArgumentParser, *, best: bool = False) -> None:
    parser.add_argument("--codec", action="append", choices=[c.name for c in CODECS],
                        help="limit to this codec; repeat to select more")
    group = parser.add_mutually_exclusive_group() if best else parser
    group.add_argument("--transform", action="append", choices=[t.name for t in TRANSFORMS],
                       help="limit to this transform plus raw; repeat to select more")
    if best:
        group.add_argument("--best", action="store_true",
                           help="try additional size-first candidates for text or PNG")


def detect_format(data: bytes) -> str:
    if data.startswith(PNG_SIGNATURE):
        return "png"
    sample = data[:8192]
    if sample.startswith((b"%PDF-", b"GIF87a", b"GIF89a")):
        return "raw"
    text = sample.decode("utf-8", errors="replace")
    irregular = sum(c == "\ufffd" or (not c.isprintable() and c not in "\t\r\n") for c in text)
    return "text" if text and irregular * 20 <= len(text) else "raw"


def pack_file_bytes(data: bytes, args) -> tuple[str, bytes]:
    kind = args.format if args.format != "auto" else detect_format(data)
    if args.transform:
        transforms = args.transform
    elif kind == "text":
        transforms = ("template-delta", "header-columns-typed") if args.best else None
    else:
        transforms = ("raw",)
    trial, raw = min(trials(data, args.codec, transforms), key=lambda item: item[0].archive_bytes)
    if kind == "png" and not args.transform and not args.codec:
        try:
            backend = png_backend()
        except ValueError as exc:
            if args.format == "png":
                raise
            print(f"note: {exc}; using generic compression", file=sys.stderr)
        else:
            winner = backend.pack_image(data, best=args.best, max_bytes=len(raw))
            if winner is not None:
                method, archive = winner
                return f"png/{method}", archive
    return f"{trial.codec}/{trial.transform}", raw


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="txl", description=__doc__)
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)
    bench = sub.add_parser("bench", help="compare transforms on sample files")
    bench.add_argument("files", type=Path, nargs="*")
    bench.add_argument("--demo", action="store_true", help="include built-in samples (default without files)")
    bench.add_argument("--all", action="store_true", help="print all trials instead of one transform per codec")
    bench.add_argument("--json", type=Path, help="write all measurements to a new JSON file")
    bench.add_argument("--no-transform-fallbacks", action="store_true",
                       help="measure only named transforms and raw, without their older variants")
    add_filters(bench)
    pack = sub.add_parser("pack", help="try candidates and write the smallest verified TXL archive")
    pack.add_argument("input", type=Path)
    pack.add_argument("output", type=Path)
    pack.add_argument("--format", choices=("auto", "text", "png", "raw"), default="auto",
                      help="select input model (default: detect from file contents)")
    add_filters(pack, best=True)
    unpack = sub.add_parser("unpack", help="restore the original bytes from a TXL archive")
    unpack.add_argument("input", type=Path)
    unpack.add_argument("output", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "bench":
            reports = []
            measure = partial(benchmark, codecs=args.codec, transforms=args.transform, show_all=args.all,
                              include_fallbacks=not args.no_transform_fallbacks)
            if args.demo or not args.files:
                for name, data in demo_inputs():
                    reports.append(measure(name, data))
            for path in args.files:
                reports.append(measure(path.name, path.read_bytes()))
            if args.json:
                with args.json.open("x", encoding="utf-8") as output:
                    json.dump({"python": sys.version.split()[0], "files": reports}, output, indent=2)
                    output.write("\n")
        elif args.command == "pack":
            data = args.input.read_bytes()
            if args.format == "png" and not data.startswith(PNG_SIGNATURE):
                raise ValueError("--format png requires a PNG file")
            if (args.format in ("png", "raw") and args.transform) or (args.format == "png" and args.codec):
                raise ValueError("use --format text with --transform or --format raw with --codec")
            method, archive = pack_file_bytes(data, args)
            with args.output.open("xb") as output:
                output.write(archive)
            print(f"{method}: {len(archive):,} verified archive bytes")
        else:
            data = unpack_bytes(args.input.read_bytes())
            with args.output.open("xb") as output:
                output.write(data)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
