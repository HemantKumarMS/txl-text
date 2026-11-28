"""Compare causal event prediction and implicit source routing on complete archives."""

import argparse
import hashlib
import json
import lzma
import sys
import time
import zlib
from collections import Counter
from pathlib import Path

from txl_text import (
    CODECS, COLUMN_COUNTS, COLUMN_FILTERS, DIGIT_FIELDS, HEADER, MAGIC, TRANSFORMS,
    append_header_lane, append_uint, compress_column, decode_column, decode_header_columns,
    header_column_candidates, header_lanes, join_templates, read_uint, split_templates, unpack_bytes,
)

from research.tools.compare_clock_wavelets import extended_clock, unpack as unpack_extended_clock


EXPERIMENT_MAGIC = b"TXC1"
METHODS = ("global-transition", "source-transition", "source-grouping", "extended-clock")
EXTENDED_CLOCK_MODE = 14
EXTRA_MODES = {EXTENDED_CLOCK_MODE: unpack_extended_clock}
TYPED_ID = next(i for i, transform in enumerate(TRANSFORMS) if transform.name == "header-columns-typed")


def source_keys(rows: list[bytes]) -> list[bytes]:
    return [DIGIT_FIELDS.sub(b"#", row.strip()) for row in rows]


def template_event_offset(data: bytes, row_limit: int) -> tuple[int, int, int]:
    rows, offset = read_uint(data, 0)
    templates, offset = read_uint(data, offset)
    if not 1 <= templates <= rows <= row_limit:
        raise ValueError("invalid conversation template counts")
    for _ in range(templates):
        literals, offset = read_uint(data, offset)
        if not 1 <= literals <= len(data) - offset:
            raise ValueError("invalid conversation template")
        for _ in range(literals):
            size, offset = read_uint(data, offset)
            offset += size
            if offset > len(data):
                raise ValueError("truncated conversation template")
    return rows, templates, offset


def transition_codes(values, keys, template_count: int, decode: bool = False) -> bytearray:
    result = bytearray()
    previous, successors = {}, {}
    for value, key in zip(values, keys, strict=True):
        last = previous.get(key)
        state = key, last
        prediction = successors.get(state, last)
        if decode:
            event = prediction if value == 0 else value - 1
            output = event
        else:
            event = value
            output = 0 if event == prediction else event + 1
        if event is None or not 0 <= event < template_count:
            raise ValueError("invalid conversation event")
        append_uint(result, output)
        successors[state] = event
        previous[key] = event
    return result


def read_events(data: bytes, offset: int, rows: int) -> tuple[list[int], int]:
    events = []
    for _ in range(rows):
        event, offset = read_uint(data, offset)
        events.append(event)
    return events, offset


def eligible_sources(lanes: list[bytes], events: list[int]) -> list[tuple[int, list[bytes]]]:
    ranked = []
    for index, lane in enumerate(lanes):
        keys = source_keys(lane.split(b"\n"))
        counts = Counter(keys)
        if not 2 <= len(counts) <= min(1024, len(events) // 8):
            continue
        common_rows = sum(count for count in counts.values() if count >= 4)
        if common_rows * 10 < len(events) * 9:
            continue
        # Rank sources by how often they make the preceding event a useful predictor.
        last, hits = {}, 0
        for key, event in zip(keys, events, strict=True):
            hits += last.get(key) == event
            last[key] = event
        ranked.append((-hits, len(counts), index, keys))
    return [(index, keys) for _, _, index, keys in sorted(ranked)[:2]]


def unpack_experiment(archive: bytes) -> bytes:
    magic, codec, method, size, checksum = HEADER.unpack_from(archive)
    if magic != EXPERIMENT_MAGIC or codec >= len(CODECS) or method >= len(METHODS):
        raise ValueError("invalid conversation archive")
    data = CODECS[codec].decompress(archive[HEADER.size:])
    if not data:
        raise ValueError("truncated conversation header")
    if METHODS[method] == "extended-clock":
        lanes = decode_header_columns(data, size, ipv4=True, joint=True, clock=True, extra_modes=EXTRA_MODES)
        restored = b"\n".join(b"".join(row) for row in zip(*lanes, strict=True))
        if len(restored) != size or zlib.crc32(restored) != checksum:
            raise ValueError("extended-clock archive failed integrity check")
        return restored

    key = data[0]
    header_length, offset = read_uint(data, 1)
    header_end = offset + header_length
    if not header_length or header_end > len(data):
        raise ValueError("truncated conversation headers")
    # A dummy reference lets the TXL decoder read the unchanged header lanes.
    lanes = decode_header_columns(data[offset:header_end] + b"\x02", size, joint=True,
                                  clock=True, extra_modes=EXTRA_MODES)[:-1]
    if key >= len(lanes):
        raise ValueError("invalid conversation source lane")
    lane_size, offset = read_uint(data, header_end)
    if lane_size > size or offset >= len(data):
        raise ValueError("invalid conversation message stream")
    rows = len(lanes[0])
    keys = source_keys(lanes[key]) if method else [b""] * rows
    if method == 2:
        mode = data[offset]
        if mode not in (0, 1):
            raise ValueError("invalid grouped message mode")
        grouped = decode_column(data[offset + 1:], lane_size, mode).split(b"\n")
        if len(grouped) != rows:
            raise ValueError("mismatched grouped message rows")
        message = [b""] * rows
        for row, text in zip(sorted(range(rows), key=keys.__getitem__), grouped, strict=True):
            message[row] = text
    else:
        payload = lzma.decompress(data[offset:], format=lzma.FORMAT_RAW, filters=COLUMN_FILTERS)
        count, templates, start = template_event_offset(payload, rows)
        codes, end = read_events(payload, start, count)
        plain = payload[:start] + transition_codes(codes, keys, templates, decode=True) + payload[end:]
        message = join_templates(plain, lane_size).split(b"\n")
    restored = b"\n".join(b"".join(row) for row in zip(*lanes, message, strict=True))
    if len(restored) != size or zlib.crc32(restored) != checksum:
        raise ValueError("conversation archive failed integrity check")
    return restored


def experiment_payload(prefix: bytearray, key: int, lane_size: int, message: bytes) -> bytes:
    out = bytearray([key])
    append_uint(out, len(prefix))
    out.extend(prefix)
    append_uint(out, lane_size)
    out.extend(message)
    return bytes(out)


def best_column(lane: bytes, ipv4: bool, use_extended_clocks: bool) -> tuple[int, bytes]:
    legacy, other = header_column_candidates(lane, ipv4=ipv4, joint=True, clock=True)
    preferred = min((legacy, *other), key=lambda candidate: len(candidate[1]))
    if use_extended_clocks and (clock := extended_clock(lane)) is not None and len(clock) < len(preferred[1]):
        return EXTENDED_CLOCK_MODE, clock
    return preferred


def partition(data_rows: list[bytes], count: int, use_extended_clocks: bool = False):
    lanes = list(header_lanes(data_rows, count))
    prefix = bytearray([count])
    seen = {}
    for i, lane in enumerate(lanes[:-1]):
        if lane in seen:
            append_uint(prefix, 2 + seen[lane])
        else:
            seen[lane] = i
            mode, payload = best_column(lane, False, use_extended_clocks)
            append_header_lane(prefix, mode, len(lane), payload)
    message = lanes[-1]
    baseline = prefix.copy()
    if message in seen:
        append_uint(baseline, 2 + seen[message])
    else:
        mode, payload = best_column(message, True, use_extended_clocks)
        append_header_lane(baseline, mode, len(message), payload)
    yield "extended-clock" if use_extended_clocks else "typed", bytes(baseline), None

    predicted = split_templates(message)
    rows, templates, start = template_event_offset(predicted, len(data_rows))
    events, end = read_events(predicted, start, rows)

    def recode(keys):
        codes = transition_codes(events, keys, templates)
        return compress_column(predicted[:start] + codes + predicted[end:])

    if not use_extended_clocks:
        yield METHODS[0], experiment_payload(prefix, 0, len(message), recode([b""] * rows)), None
    parts = message.split(b"\n")
    for source, keys in eligible_sources(lanes[:-1], events):
        if not use_extended_clocks:
            yield METHODS[1], experiment_payload(prefix, source, len(message), recode(keys)), source
        grouped = b"\n".join(parts[i] for i in sorted(range(rows), key=keys.__getitem__))
        raw, delta = compress_column(grouped), compress_column(split_templates(grouped))
        payload = b"\x01" + delta if len(delta) < len(raw) else b"\x00" + raw
        yield METHODS[2], experiment_payload(prefix, source, len(message), payload), source


def measure(path: Path, use_extended_clocks: bool = False) -> dict:
    data = path.read_bytes()
    rows = data.split(b"\n")
    checksum = zlib.crc32(data)
    results = {}
    started = time.perf_counter()
    candidates = {}
    # Use the same inner-size layout selection as typed TXL, before outer compression.
    for columns in COLUMN_COUNTS:
        for method, payload, source in partition(rows, columns, use_extended_clocks):
            if method not in candidates or len(payload) < len(candidates[method][0]):
                candidates[method] = payload, columns, source
    for method, (payload, columns, source) in candidates.items():
        typed = method == "typed"
        magic = MAGIC if typed else EXPERIMENT_MAGIC
        transform = TYPED_ID if typed else METHODS.index(method)
        sizes = {}
        for codec_id, codec in enumerate(CODECS):
            archive = HEADER.pack(magic, codec_id, transform, len(data), checksum) + codec.compress(payload)
            if (unpack_bytes(archive) if typed else unpack_experiment(archive)) != data:
                raise ValueError(f"{path}: round trip failed for {method}/{codec.name}")
            sizes[codec.name] = len(archive)
        results[method] = {
            "columns": columns, "source_lane": source, "bytes_by_codec": sizes, "best_bytes": min(sizes.values()),
        }
    print(f"{path.name}: " + ", ".join(f"{key}={value['best_bytes']:,}" for key, value in results.items()),
          flush=True)
    return {"name": path.name, "input_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
            "wall_s": round(time.perf_counter() - started, 3), "methods": results}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="+", type=Path)
    parser.add_argument("--json", type=Path, required=True)
    parser.add_argument("--extended-clocks", action="store_true", help="test extended clock formats, alone and grouped")
    args = parser.parse_args()
    report = {"python": sys.version.split()[0], "files": [measure(path, args.extended_clocks) for path in args.files]}
    with args.json.open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
