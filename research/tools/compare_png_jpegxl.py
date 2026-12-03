"""Extend the saved exact-PNG benchmark with verified JPEG XL raster archives."""

import argparse
import hashlib
import json
import time
from pathlib import Path

from research.tools.compare_png_archives import command, development, png_archives, unpack_png
from research.tools.summarize_png_archives import REPORTS, report, summarize


DEVELOPMENT = "png-archive-replay-development.json"
HOLDOUT = "png-archive-holdout.json"


def measure(inputs, stage: str, tools: Path) -> tuple[dict, list[dict]]:
    previous = report(REPORTS / stage)
    baselines = {row["name"]: row for row in previous["files"]}
    results = []
    for name, data in inputs:
        old = baselines[name]
        if len(data) != old["input_bytes"] or hashlib.sha256(data).hexdigest() != old["sha256"]:
            raise ValueError(f"{name}: PNG differs from the baseline")
        started = time.perf_counter()
        archives, facts = png_archives(data, tools)
        legacy = {f"txl-png-{key}": len(blob) for key, blob in archives.items() if not key.startswith("raster-jpegxl")}
        if legacy != {key: value for key, value in old["archive_bytes"].items() if key.startswith("txl-png-")}:
            raise ValueError(f"{name}: earlier PNG replay candidate sizes did not reproduce")
        new = {}
        for method, archive in archives.items():
            if not method.startswith("raster-jpegxl"):
                continue
            if unpack_png(archive, tools) != data:
                raise ValueError(f"{name}: {method} did not reconstruct the PNG byte for byte")
            new[f"txl-png-{method}"] = len(archive)
        print(f"{name}: " + (", ".join(f"{key}={value:,}" for key, value in new.items())
                              if new else "no compatible raster replay"), flush=True)
        results.append({
            "name": name, "input_bytes": len(data), "sha256": old["sha256"],
            "archive_bytes": {**old["archive_bytes"], **new}, "png_replay": facts,
            "replay_wall_s": round(time.perf_counter() - started, 3),
        })
    if set(baselines) != {row["name"] for row in results}:
        raise ValueError("inputs do not match the saved benchmark corpus")
    previous_summary, new_summary = summarize(previous["files"]), summarize(results)
    return {
        "previous_txl_or_original_bytes": previous_summary["txl_or_original_per_file_total"],
        "additional_bytes_saved": (previous_summary["txl_or_original_per_file_total"]
                                   - new_summary["txl_or_original_per_file_total"]),
        "summary": new_summary,
    }, results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="+", type=Path, help="frozen holdout PNG files")
    parser.add_argument("--photo", type=Path, required=True, help="frozen NASA JPEG to generate development PNGs")
    parser.add_argument("--jpeg-xl-tools", type=Path, required=True, help="directory with cjxl.exe and djxl.exe")
    parser.add_argument("--json", type=Path, required=True)
    args = parser.parse_args()
    tools = args.jpeg_xl_tools.resolve()
    dev, dev_rows = measure(development(args.photo), DEVELOPMENT, tools)
    holdout, holdout_rows = measure(((f.name, f.read_bytes()) for f in args.files), HOLDOUT, tools)
    result = {
        "method": "Complete PNG archives, including reconstruction instructions. All JPEG XL "
                  "candidates were decoded and compared byte-for-byte with the original PNG.",
        "jpegxl_version": command(tools / "cjxl.exe", "--version").decode().splitlines()[0],
        "efforts": [7, 9, 10], "distance": 0, "development": dev, "holdout": holdout,
        "development_measurements": dev_rows, "holdout_measurements": holdout_rows,
    }
    with args.json.open("x", encoding="utf-8") as file:
        json.dump(result, file, indent=2)
        file.write("\n")


if __name__ == "__main__":
    main()
