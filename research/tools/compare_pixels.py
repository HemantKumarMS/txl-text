"""Compare reversible RGB prediction against complete lossless image files."""

import argparse
import hashlib
import io
import json
import lzma
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont, __version__ as pillow_version

from txl_text import COLUMN_FILTERS, compress_column


PIXEL_HEADER = struct.Struct("<4sBIII")
PLANE_HEADER = struct.Struct("<BI")
PREDICTORS = ("raw", "left", "up", "left-then-up")
PHOTO_URL = "https://images-assets.nasa.gov/image/as17-148-22727/as17-148-22727~small.jpg"
PHOTO_HASH = "5b62bc51015e2eaee1978518b2c7e60ec67271608c6d6a8ce2a7bdc396af476f"


def difference(plane: np.ndarray, mode: int) -> np.ndarray:
    residual = plane.copy()
    if mode & 1:
        residual[:, 1:] -= plane[:, :-1]
    if mode & 2:
        residual[1:, :] -= residual[:-1, :].copy()
    return residual


def restore(residual: np.ndarray, mode: int) -> np.ndarray:
    plane = residual
    if mode & 2:
        plane = np.cumsum(plane, axis=0, dtype=np.uint8)
    if mode & 1:
        plane = np.cumsum(plane, axis=1, dtype=np.uint8)
    return plane


def pack_pixels(rgb: np.ndarray, green_delta: bool) -> tuple[bytes, list[str]]:
    height, width, _ = rgb.shape
    planes = list(rgb.transpose(2, 0, 1))
    if green_delta:
        red, green, blue = planes
        planes = [green, red - green, blue - green]
    out = bytearray(PIXEL_HEADER.pack(b"TXI1", int(green_delta), width, height, zlib.crc32(rgb.tobytes())))
    used = []
    for plane in planes:
        candidates = [compress_column(difference(plane, mode).tobytes()) for mode in range(len(PREDICTORS))]
        mode = min(range(len(candidates)), key=lambda n: len(candidates[n]))
        payload = candidates[mode]
        out.extend(PLANE_HEADER.pack(mode, len(payload)))
        out.extend(payload)
        used.append(PREDICTORS[mode])
    return bytes(out), used


def unpack_pixels(archive: bytes) -> bytes:
    magic, green_delta, width, height, crc = PIXEL_HEADER.unpack_from(archive)
    if magic != b"TXI1" or green_delta > 1 or not width or not height:
        raise ValueError("invalid pilot image header")
    offset, planes = PIXEL_HEADER.size, []
    for _ in range(3):
        mode, size = PLANE_HEADER.unpack_from(archive, offset)
        offset += PLANE_HEADER.size
        end = offset + size
        if mode >= len(PREDICTORS) or end > len(archive):
            raise ValueError("invalid pilot image plane")
        raw = lzma.decompress(archive[offset:end], format=lzma.FORMAT_RAW, filters=COLUMN_FILTERS)
        residual = np.frombuffer(raw, dtype=np.uint8).reshape(height, width)
        planes.append(restore(residual, mode))
        offset = end
    if green_delta:
        green, red_delta, blue_delta = planes
        planes = [red_delta + green, green, blue_delta + green]
    rgb = np.stack(planes, axis=-1).tobytes()
    if offset != len(archive) or zlib.crc32(rgb) != crc:
        raise ValueError("pilot image integrity check failed")
    return rgb


def stock_image(image: Image.Image, format_name: str, **options) -> int:
    buffer = io.BytesIO()
    image.save(buffer, format=format_name, **options)
    with Image.open(buffer) as restored:
        if restored.size != image.size or restored.mode != image.mode or restored.tobytes() != image.tobytes():
            raise ValueError(f"{format_name}: pixel verification failed")
    return buffer.getbuffer().nbytes


def run_codec(*args) -> str:
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout.strip()


def jpegxl_image(image: Image.Image, tools: Path) -> int:
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        source, encoded, restored = (root / name for name in ("source.ppm", "encoded.jxl", "restored.ppm"))
        image.save(source, format="PPM")
        run_codec(tools / "cjxl.exe", source, encoded, "-d", "0", "-e", "9", "--num_threads=2")
        run_codec(tools / "djxl.exe", encoded, restored, "--num_threads=2")
        with Image.open(restored) as decoded:
            if decoded.size != image.size or decoded.mode != image.mode or decoded.tobytes() != image.tobytes():
                raise ValueError("JPEG XL pixel verification failed")
        return encoded.stat().st_size


def jpegxl_exact_file(photo: Path, tools: Path) -> int:
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        encoded, restored = root / "encoded.jxl", root / "restored.jpg"
        run_codec(tools / "cjxl.exe", photo, encoded, "-e", "9", "--lossless_jpeg=1", "--num_threads=2")
        run_codec(tools / "djxl.exe", encoded, restored, "--num_threads=2")
        if restored.read_bytes() != photo.read_bytes():
            raise ValueError("JPEG XL original JPEG verification failed")
        return encoded.stat().st_size


def fixtures(photo: Path):
    screenshot = Image.new("RGB", (640, 480), "#f4f4f5")
    draw = ImageDraw.Draw(screenshot)
    draw.rectangle((0, 0, 639, 45), fill="#233750")
    font = ImageFont.load_default(size=18)
    draw.text((18, 12), "SYSTEM STATUS / REGION 02", fill="#ffffff", font=font)
    for row in range(12):
        top = 60 + row * 32
        draw.rectangle((16, top, 623, top + 23), fill=("#ffffff", "#e7ebf1")[row % 2])
        draw.text((24, top + 2), f"Service {row:02d} - healthy", fill="#233750", font=font)
        draw.rectangle((314, top + 5, 314 + 24 * (row % 7 + 1), top + 17), fill="#346f66")
    yield "synthetic-interface", screenshot

    y, x = np.indices((384, 512), dtype=np.int32)
    gradient = np.stack((x // 2, (x + y) // 4, (x + y) // 4 + y // 12), axis=-1).astype(np.uint8)
    yield "synthetic-gradient", Image.fromarray(gradient)

    raw_photo = photo.read_bytes()
    if hashlib.sha256(raw_photo).hexdigest() != PHOTO_HASH:
        raise ValueError("photo does not match the frozen NASA input")
    with Image.open(io.BytesIO(raw_photo)) as original:
        yield "nasa-blue-marble", original.convert("RGB")

    noise = np.random.default_rng(42).integers(0, 256, (256, 320, 3), dtype=np.uint8)
    yield "synthetic-noise", Image.fromarray(noise)


def measure(name: str, image: Image.Image, jpegxl_tools: Path | None = None) -> dict:
    pixels = image.tobytes()
    same_codec = lzma.compress(pixels, format=lzma.FORMAT_RAW, filters=COLUMN_FILTERS)
    h, w = image.height, image.width
    if lzma.decompress(same_codec, format=lzma.FORMAT_RAW, filters=COLUMN_FILTERS) != pixels:
        raise ValueError("raw LZMA2 pixel verification failed")
    trials = {
        "raw-rgb-lzma2": PIXEL_HEADER.size + len(same_codec),
        "png": stock_image(image, "PNG", optimize=True),
        "webp-lossless": stock_image(image, "WEBP", lossless=True, quality=100, method=6),
        "jpeg2000-reversible": stock_image(image, "JPEG2000", irreversible=False),
    }
    if jpegxl_tools is not None:
        trials["jpegxl-lossless"] = jpegxl_image(image, jpegxl_tools)
    predictors = {}
    for label, green_delta in (("adaptive-rgb", False), ("adaptive-green-delta", True)):
        archive, chosen = pack_pixels(np.asarray(image), green_delta)
        if unpack_pixels(archive) != pixels:
            raise ValueError(f"{label}: pixel verification failed")
        trials[label] = len(archive)
        predictors[label] = chosen
    print(f"{name}: " + ", ".join(f"{key}={value:,}" for key, value in trials.items()), flush=True)
    return {
        "name": name, "width": w, "height": h, "rgb_bytes": len(pixels),
        "rgb_sha256": hashlib.sha256(pixels).hexdigest(),
        "encoded_bytes": trials, "selected_predictors": predictors,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("photo", type=Path, help="frozen NASA Blue Marble JPEG")
    parser.add_argument("--json", type=Path, required=True)
    parser.add_argument("--jpeg-xl-tools", type=Path, help="optional directory containing official cjxl.exe and djxl.exe")
    args = parser.parse_args()
    tools = args.jpeg_xl_tools.resolve() if args.jpeg_xl_tools else None
    files = [measure(name, image, tools) for name, image in fixtures(args.photo)]
    source = args.photo.read_bytes()
    exact = lzma.compress(source, preset=9 | lzma.PRESET_EXTREME)
    if lzma.decompress(exact) != source:
        raise ValueError("original photo file verification failed")
    report = {
        "method": "Exact 8-bit RGB pixels, not original file bytes, metadata, or color profiles. "
                  "Raw RGB LZMA2 includes the same fixed header size as an experimental image. "
                  "All stock and experimental pixel streams were decoded and compared byte for byte.",
        "python": sys.version.split()[0], "pillow": pillow_version, "numpy": np.__version__,
        "photo_source": {
            "url": PHOTO_URL, "sha256": PHOTO_HASH, "original_file_bytes": len(source),
            "byte_exact_xz_bytes": len(exact),
        },
        "files": files,
    }
    if tools is not None:
        report["jpegxl"] = {"version": run_codec(tools / "cjxl.exe", "--version"),
                            "pixel_effort": 9, "distance": 0}
        report["photo_source"]["byte_exact_jpegxl_bytes"] = jpegxl_exact_file(args.photo, tools)
    with args.json.open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
