"""Compare whole-file PNG archives with byte-exact PNG-aware recompression."""

import argparse
import hashlib
import io
import json
import lzma
import re
import sys
import tempfile
import time
import zipfile
import zlib
from functools import partial
from pathlib import Path

import numpy as np
from PIL import PngImagePlugin, __version__ as pillow_version

from txl_png import command, compress_xz
from txl_png import png_archives as replay_archives, unpack_png as unpack_replay
from txl_text import CODECS, HEADER, MAGIC, unpack_bytes

from research.tools.compare_pixels import fixtures, pack_pixels, unpack_pixels


def best_pixel_archive(image) -> bytes:
    pixels = np.asarray(image)
    return min((pack_pixels(pixels, green_delta)[0] for green_delta in (False, True)), key=len)


png_archives = partial(replay_archives, pixel_encoder=best_pixel_archive)
unpack_png = partial(unpack_replay, pixel_decoder=unpack_pixels)


def codec_baselines(name: str, data: bytes, work: Path, seven_zip: Path, preflate: Path | None) -> dict:
    path = work / name
    path.write_bytes(data)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr(zipfile.ZipInfo(name), data, zipfile.ZIP_DEFLATED, compresslevel=9)
    with zipfile.ZipFile(out) as archive:
        if archive.read(name) != data:
            raise ValueError("ZIP round trip failed")
    xz = compress_xz(data)
    if lzma.decompress(xz) != data:
        raise ValueError("XZ round trip failed")
    trials = {"store": len(data), "zip": len(out.getvalue()), "xz": len(xz)}
    for label, method in (("7z-lzma2", "-m0=LZMA2"), ("7z-deflate64", "-m0=Deflate64")):
        encoded = work / f"{label}.7z"
        command(seven_zip, "a", "-t7z", "-mx=9", "-mmt=1", "-mtm=off", method, encoded, name, cwd=work)
        if command(seven_zip, "x", "-so", encoded, name, cwd=work) != data:
            raise ValueError("7-Zip round trip failed")
        trials[label] = encoded.stat().st_size
    if preflate is not None:
        output = command(preflate, "--verify", "--baseline", "--level", "14", path).decode(errors="replace")
        match = re.search(r"total seen ratio (\d+):(\d+):(\d+)", output)
        if match is None or int(match[3]) != len(data) or "decompression cpu time:" not in output:
            raise ValueError(f"unrecognized Preflate size output: {output[-400:]}")
        trials["preflate-zstd"] = int(match[1])
        trials["zstd-14"] = int(match[2])
    return trials


def measure(name: str, data: bytes, seven_zip: Path, preflate: Path | None) -> dict:
    started = time.perf_counter()
    with tempfile.TemporaryDirectory() as work:
        sizes = codec_baselines(name, data, Path(work), seven_zip, preflate)
    for i, codec in enumerate(CODECS):
        archive = HEADER.pack(MAGIC, i, 0, len(data), zlib.crc32(data)) + codec.compress(data)
        if unpack_bytes(archive) != data:
            raise ValueError("released TXL raw round trip failed")
        sizes[f"txl-raw-{codec.name}"] = len(archive)
    prototypes, facts = png_archives(data)
    for label, archive in prototypes.items():
        if unpack_png(archive) != data:
            raise ValueError(f"{label} did not restore exact PNG bytes")
        sizes[f"txl-png-{label}"] = len(archive)
    print(f"{name}: " + ", ".join(f"{key}={value:,}" for key, value in sizes.items()), flush=True)
    return {"name": name, "input_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
            "archive_bytes": sizes, "png_replay": facts, "wall_s": round(time.perf_counter() - started, 3)}


def development(photo: Path):
    for name, image in fixtures(photo):
        for optimized in (False, True):
            out = io.BytesIO()
            info = PngImagePlugin.PngInfo()
            info.add_text("Fixture", f"{name}, development")
            image.save(out, "PNG", optimize=optimized, pnginfo=info, compress_level=6)
            yield f"{name}-{'opt' if optimized else 'default'}.png", out.getvalue()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="*", type=Path)
    parser.add_argument("--photo", type=Path, help="frozen NASA JPEG to generate development PNGs")
    parser.add_argument("--7zip", dest="seven_zip", required=True, type=Path)
    parser.add_argument("--preflate", type=Path)
    parser.add_argument("--json", required=True, type=Path)
    args = parser.parse_args()
    if not args.files and not args.photo:
        parser.error("provide PNGs or --photo")
    seven_zip, preflate = args.seven_zip.resolve(), args.preflate.resolve() if args.preflate else None
    inputs = list(development(args.photo)) if args.photo else []
    inputs.extend((path.name, path.read_bytes()) for path in args.files)
    rows = [measure(name, data, seven_zip, preflate) for name, data in inputs]
    report = {
        "method": "Complete per-file sizes, exact original PNG bytes. Experimental archives replay the original DEFLATE "
                  "with the detected zlib recipe; unsupported bitstreams fall back to generic methods. Store has no container.",
        "python": sys.version.split()[0], "pillow": pillow_version, "numpy": np.__version__,
        "zlib": zlib.ZLIB_RUNTIME_VERSION, "preflate_enabled": bool(preflate), "files": rows,
    }
    with args.json.open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
