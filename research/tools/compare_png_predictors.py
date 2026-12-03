"""Screen JPEG predictions with exact residuals on the frozen PNG corpus."""

import argparse
import hashlib
import io
import json
from pathlib import Path

from PIL import Image

from txl_png import JPEG_PREDICTOR_QUALITIES

from research.tools.compare_png_archives import command, development, png_archives, unpack_png
from research.tools.summarize_png_archives import REPORTS, report


def measure(name: str, data: bytes, previous: dict, reference: bytes | None) -> dict:
    if hashlib.sha256(data).hexdigest() != previous["sha256"]:
        raise ValueError(f"{name}: PNG differs from the frozen benchmark")
    archives, facts = png_archives(data, compare_jpeg=True, reference_jpeg=reference)
    results, references = {}, {}
    for label, blob in archives.items():
        if not label.startswith(("raster-jpeg-residual-", "reference-jpeg-")):
            continue
        if unpack_png(blob) != data:
            raise ValueError(f"{name}: {label} failed byte-exact PNG recovery")
        (references if label.startswith("reference-") else results)[label] = len(blob)
    winner = min(results, key=results.get, default=None)
    reference_size = min(references.values(), default=None)
    print(f"{name}: PNG-only={results.get(winner)} ({winner}); prior={previous['selected_bytes']}; "
          f"source-assisted={reference_size}", flush=True)
    return {
        "name": name, "input_bytes": len(data), "sha256": previous["sha256"],
        "prior_best": previous["selected_bytes"], "png_only_trials": results, "source_assisted_trials": references,
        "jpeg_fingerprint": facts.get("jpeg_fingerprint"),
    }


def frozen_photo(folder: Path, row: dict) -> bytes:
    source = (folder / row["name"]).read_bytes()
    if hashlib.sha256(source).hexdigest() != row["jpeg_sha256"]:
        raise ValueError(f"{row['name']}: unexpected source JPEG")
    with Image.open(io.BytesIO(source)) as original:
        width, height = original.size
        x, y = max(0, (width - 256) // 32 * 16), max(0, (height - 256) // 32 * 16)
        raster = original.convert("RGB").crop((x, y, min(width, x + 256), min(height, y + 256)))
    output = io.BytesIO()
    raster.save(output, "PNG", compress_level=6)
    data = output.getvalue()
    if hashlib.sha256(data).hexdigest() != row["png_sha256"] or len(data) != row["png_input_bytes"]:
        raise ValueError(f"{row['name']}: PNG differs from the frozen fixture")
    return data


def photo_holdout(folder: Path, tools: Path) -> dict:
    manifest = report(REPORTS / "png-predictor-photo-manifest.json")
    rows = []
    for row in manifest["files"]:
        png = frozen_photo(folder, row)
        archives, facts = png_archives(png, tools, compare_jpeg=True, jpegxl_efforts=(9, 10, 11))
        sizes = {}
        for label, blob in archives.items():
            if unpack_png(blob, tools) != png:
                raise ValueError(f"{row['name']}: {label} failed byte-exact PNG recovery")
            sizes[label] = len(blob)
        baseline = min((k for k in sizes if not k.startswith("raster-jpeg-residual-")), key=sizes.get)
        selected = min(sizes, key=sizes.get)
        rows.append({
            "name": Path(row["name"]).with_suffix(".png").name, "png_input_bytes": len(png),
            "png_sha256": row["png_sha256"], "jpeg_fingerprint": facts.get("jpeg_fingerprint"),
            "baseline": baseline, "baseline_bytes": sizes[baseline],
            "selected": selected, "selected_bytes": sizes[selected], "archive_bytes": sizes,
        })
        print(f"{row['name']}: {baseline}={sizes[baseline]:,}; {selected}={sizes[selected]:,}", flush=True)
    return {
        "method": "PNG-only encoder, JPEG XL 9/10 and effort 11 with a 30-second limit; omitted effort 11 "
                  "means it did not finish in time. All archives restore the exact PNG.",
        "jpegxl_version": command(tools / "cjxl.exe", "--version").decode().splitlines()[0],
        "files": rows,
        "baseline_total": sum(row["baseline_bytes"] for row in rows),
        "selected_total": sum(row["selected_bytes"] for row in rows),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="*", type=Path, help="frozen holdout PNG files")
    parser.add_argument("--photo", type=Path)
    parser.add_argument("--fresh-dir", type=Path, help="directory with the three pinned JPEG sources for the fresh PNGs")
    parser.add_argument("--jpeg-xl-tools", type=Path)
    parser.add_argument("--json", required=True, type=Path)
    args = parser.parse_args()
    if args.fresh_dir:
        if not args.jpeg_xl_tools or args.photo or args.files:
            parser.error("--fresh-dir requires --jpeg-xl-tools and no --photo or PNG files")
        result = photo_holdout(args.fresh_dir, args.jpeg_xl_tools.resolve())
    else:
        if not args.photo or not args.files:
            parser.error("provide --photo and the frozen PNG files")
        result = prior_corpus(args.photo, args.files)
    with args.json.open("x", encoding="utf-8") as file:
        json.dump(result, file, indent=2)
        file.write("\n")


def prior_corpus(photo: Path, files: list[Path]) -> dict:
    prior = report(REPORTS / "png-jpegxl-comparison.json")
    measured = {row["name"]: row for stage in ("development", "holdout")
                for row in prior[f"{stage}_measurements"]}
    selected = {row["name"]: row for stage in ("development", "holdout") for row in prior[stage]["summary"]["files"]}
    inputs = [(name, data) for name, data in development(photo) if name.endswith("-default.png")]
    inputs.extend((path.name, path.read_bytes()) for path in files)
    return {
        "method": "Each generated JPEG preview is stored along with an exact RGB residual and PNG recipe. "
                  "Only the source-assisted probe can use the original NASA JPEG; it is not a PNG-only result.",
        "jpeg_qualities": JPEG_PREDICTOR_QUALITIES, "jpeg_subsampling": ["4:4:4", "4:2:0"],
        "files": [measure(name, data, {**measured[name], **selected[name]},
                          photo.read_bytes() if name == "nasa-blue-marble-default.png" else None)
                  for name, data in inputs],
    }


if __name__ == "__main__":
    main()
