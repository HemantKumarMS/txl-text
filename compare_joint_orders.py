"""Compare fixed and adaptive IPv4 dictionary orders at complete-archive size."""

import argparse
import hashlib
import json
import sys
import zlib
from pathlib import Path

from txl_text import CODECS, COLUMN_COUNTS, HEADER, MAGIC, TRANSFORMS, pack_header_variants, unpack_bytes


ORDERS = ("adaptive", "encounter", "numeric-gaps", "transition-gaps")


def measure(path: Path) -> dict:
    data = path.read_bytes()
    rows = data.split(b"\n")
    partitions = [pack_header_variants(rows, count, ipv4=True, joint=True, compare_orders=True)
                  for count in COLUMN_COUNTS]
    transform_id = next(i for i, transform in enumerate(TRANSFORMS)
                        if transform.name == "header-columns-joint")
    checksum = zlib.crc32(data)
    results = {}
    for order, partitions_for_order in zip(ORDERS, zip(*partitions)):
        payload = min(partitions_for_order, key=len)
        sizes = {}
        for codec_id, codec in enumerate(CODECS):
            archive = HEADER.pack(MAGIC, codec_id, transform_id, len(data), checksum) + codec.compress(payload)
            if unpack_bytes(archive) != data:
                raise ValueError(f"{path}: round trip failed for {order}/{codec.name}")
            sizes[codec.name] = len(archive)
        results[order] = {"header_columns": payload[0], "archive_bytes": sizes, "best_bytes": min(sizes.values())}
    print(f"{path.name}: " + ", ".join(f"{order}: {result['best_bytes']:,} B"
                                       for order, result in results.items()), flush=True)
    return {"name": path.name, "input_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
            "orders": results}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="+", type=Path)
    parser.add_argument("--json", type=Path, required=True)
    args = parser.parse_args()
    report = {"python": sys.version.split()[0], "files": [measure(path) for path in args.files]}
    with args.json.open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
