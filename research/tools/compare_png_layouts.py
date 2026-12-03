"""Compare stronger JPEG XL settings and reversible layouts on frozen PNGs."""

import argparse
import hashlib
import json
import time
from pathlib import Path

from research.tools.compare_png_archives import command, development, png_archives, unpack_png
from research.tools.summarize_png_archives import REPORTS, report, summarize


def measure(inputs, originals: list[dict], tools: Path) -> list[dict]:
    remaining = {row["name"]: row for row in originals}
    rows = []
    for name, data in inputs:
        old = remaining.pop(name)
        if hashlib.sha256(data).hexdigest() != old["sha256"] or len(data) != old["input_bytes"]:
            raise ValueError(f"{name}: PNG differs from the frozen benchmark")
        start = time.perf_counter()
        variants, _ = png_archives(data, tools, compare_layouts=True)
        measured = {}
        for label, blob in variants.items():
            if not label.startswith("raster-jpegxl"):
                continue
            if unpack_png(blob, tools) != data:
                raise ValueError(f"{name}: {label} failed byte-exact PNG recovery")
            measured[f"txl-png-{label}"] = len(blob)
        expected = old["archive_bytes"].get("txl-png-raster-jpegxl-e10")
        if measured.get("txl-png-raster-jpegxl-e10") != expected:
            raise ValueError(f"{name}: prior JPEG XL effort 10 archive size did not reproduce")
        rows.append({
            **old, "archive_bytes": {**old["archive_bytes"], **measured},
            "layout_wall_s": round(time.perf_counter() - start, 3),
        })
        print(f"{name}: " + (", ".join(f"{key}={value:,}" for key, value in measured.items())
                              if measured else "no compatible raster replay"), flush=True)
    if remaining:
        raise ValueError("some expected PNGs were not measured")
    return rows


def compare(originals: list[dict], measured: list[dict]) -> dict:
    options = {
        "prior": {r["name"]: r["archive_bytes"] for r in originals},
        "control": {r["name"]: {k: v for k, v in r["archive_bytes"].items() if "jpegxl-layout" not in k}
                    for r in measured},
        "adaptive": {r["name"]: r["archive_bytes"] for r in measured},
    }
    return {tier: summarize([{"name": row["name"], "input_bytes": row["input_bytes"],
                              "png_replay": row["png_replay"], "archive_bytes": sizes[row["name"]]}
                             for row in measured])
            for tier, sizes in options.items()}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="+", type=Path, help="frozen holdout PNG files")
    parser.add_argument("--photo", required=True, type=Path)
    parser.add_argument("--jpeg-xl-tools", required=True, type=Path)
    parser.add_argument("--json", required=True, type=Path)
    args = parser.parse_args()
    tools = args.jpeg_xl_tools.resolve()
    prior = report(REPORTS / "png-jpegxl-comparison.json")
    source = dict(development(args.photo))
    original_dev = [row for row in prior["development_measurements"] if row["name"] in
                    {"nasa-blue-marble-default.png", "synthetic-interface-default.png"}]
    original_holdout = prior["holdout_measurements"]
    dev = measure(((row["name"], source[row["name"]]) for row in original_dev), original_dev, tools)
    holdout = measure(((path.name, path.read_bytes()) for path in args.files), original_holdout, tools)
    result = {
        "method": "Complete byte-exact PNG archives. Prior candidates are retained; control adds untransformed "
                  "effort 11 when it finishes within 30 seconds. Layout candidates transpose the raster, "
                  "use modular green-channel differences centered at 128, or combine both, at effort 10. "
                  "The layout byte is included. Only the photo and interface development fixtures were retested.",
        "jpegxl_version": command(tools / "cjxl.exe", "--version").decode().splitlines()[0],
        "development": compare(original_dev, dev), "holdout": compare(original_holdout, holdout),
        "development_measurements": dev, "holdout_measurements": holdout,
    }
    with args.json.open("x", encoding="utf-8") as file:
        json.dump(result, file, indent=2)
        file.write("\n")


if __name__ == "__main__":
    main()
