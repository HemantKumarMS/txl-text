"""Byte-exact PNG recompression used by the TXL CLI and research tools."""

import hashlib
import io
import lzma
import struct
import subprocess
import tempfile
import zlib
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image, __version__ as pillow_version, features

if __package__:
    from .txl_text import HEADER, PNG_ARCHIVE_MAGIC, PNG_SIGNATURE as PNG, append_uint, read_uint
else:
    from txl_text import HEADER, PNG_ARCHIVE_MAGIC, PNG_SIGNATURE as PNG, append_uint, read_uint


TXP = b"TPN1"
PNG_ENCODE_ERRORS = (ValueError, OSError, SyntaxError, zlib.error, lzma.LZMAError, Image.DecompressionBombError)
CHUNK = struct.Struct(">I4s")
MAX_SCANLINES = 32 * 1024 * 1024
MAX_PNG_INPUT = 48 * 1024 * 1024
LZMA_SETTINGS = {"preset": 9 | lzma.PRESET_EXTREME}
RECIPE = struct.Struct("<BBBB2s")
MODES = ("filtered-xz", "raster-webp", "raster-txl", "raster-jpegxl", "raster-jpegxl-layout", "raster-jpeg-residual")
JPEG_PREDICTOR_QUALITIES = (75, 85, 92, 97, 100)
STRATEGIES = (zlib.Z_DEFAULT_STRATEGY, zlib.Z_FILTERED, zlib.Z_FIXED, zlib.Z_RLE, zlib.Z_HUFFMAN_ONLY)
RASTER_MODES = {2: "RGB", 6: "RGBA"}


def png_chunk(kind: bytes, body: bytes) -> bytes:
    return CHUNK.pack(len(body), kind) + body + struct.pack(">I", zlib.crc32(kind + body))


def split_idat(data: bytes):
    if not data.startswith(PNG):
        return None
    offset, start, end = len(PNG), None, None
    bodies = []
    while offset + 12 <= len(data):
        size, kind = CHUNK.unpack_from(data, offset)
        next_offset = offset + size + 12
        if next_offset > len(data):
            return None
        if kind == b"IDAT":
            body = data[offset + 8:next_offset - 4]
            if (start is not None and end != offset
                    or data[next_offset - 4:next_offset] != struct.pack(">I", zlib.crc32(kind + body))):
                return None
            start = offset if start is None else start
            end = next_offset
            bodies.append(body)
        if kind == b"IEND":
            if start is None:
                return None
            return data[:start], tuple(map(len, bodies)), b"".join(bodies), data[end:]
        offset = next_offset
    return None


def encode_idat(filtered: bytes, recipe: bytes) -> bytes:
    window, level, memory, strategy, header = RECIPE.unpack(recipe)
    if strategy >= len(STRATEGIES):
        raise ValueError("invalid PNG compression strategy")
    encoder = zlib.compressobj(level, zlib.DEFLATED, window, memory, STRATEGIES[strategy])
    encoded = encoder.compress(filtered) + encoder.flush()
    return header + encoded[2:]


def pillow_idat(image: Image.Image, recipe: bytes) -> bytes:
    _, level, optimize, _, _ = RECIPE.unpack(recipe)
    if optimize > 1:
        raise ValueError("invalid Pillow PNG replay options")
    output = io.BytesIO()
    image.save(output, "PNG", optimize=bool(optimize), compress_level=level)
    layout = split_idat(output.getvalue())
    if layout is None:
        raise ValueError("could not read replayed Pillow IDAT")
    return layout[2]


def find_pillow_recipe(image: Image.Image, idat: bytes) -> bytes | None:
    for level, optimize in ((9, 1), (6, 0), (9, 0), (1, 0), (3, 0), (0, 0), (2, 0), (4, 0), (5, 0), (7, 0), (8, 0)):
        recipe = RECIPE.pack(0, level, optimize, 0, b"\0\0")
        if pillow_idat(image, recipe) == idat:
            return recipe
    return None


def find_recipe(idat: bytes, filtered: bytes) -> bytes | None:
    window = (idat[0] >> 4) + 8
    if not 9 <= window <= 15:
        return None
    hint = (idat[1] >> 6) & 3
    levels = ((1, 0), (3, 2, 4, 5), (6,), (9, 8, 7))[hint] + tuple(range(10))
    for memory in (8, 9):
        for strategy in range(len(STRATEGIES)):
            for level in dict.fromkeys(levels):
                if strategy >= 3 and level != 6:
                    continue
                recipe = RECIPE.pack(window, level, memory, strategy, idat[:2])
                if encode_idat(filtered, recipe) == idat:
                    return recipe
    return None


def compress_xz(data: bytes) -> bytes:
    return lzma.compress(data, **LZMA_SETTINGS)


def decompress_xz(payload: bytes, limit: int) -> bytes:
    decoder = lzma.LZMADecompressor(format=lzma.FORMAT_XZ, memlimit=128 * 1024 * 1024)
    restored = decoder.decompress(payload, max_length=limit + 1)
    if len(restored) > limit or not decoder.eof or decoder.unused_data:
        raise ValueError("invalid or oversized PNG archive stream")
    return restored


def reconstruct_scanlines(pixels: bytes, width: int, bpp: int, flags: bytes) -> bytes:
    row_size = width * bpp
    if len(pixels) != row_size * len(flags) or any(flag > 4 for flag in flags):
        raise ValueError("invalid PNG raster or filters")
    raster = np.frombuffer(pixels, np.uint8).reshape((len(flags), row_size)).astype(np.int16)
    padded = np.pad(raster, ((1, 0), (bpp, 0)))
    left = padded[1:, :-bpp]
    up = padded[:-1, bpp:]
    corner = padded[:-1, :-bpp]
    selected = np.frombuffer(flags, np.uint8)
    for flag in set(flags) - {0}:
        mask = selected == flag
        a, b = left[mask], up[mask]
        if flag == 1:
            predictor = a
        elif flag == 2:
            predictor = b
        elif flag == 3:
            predictor = (a + b) // 2
        else:
            c = corner[mask]
            a_dist, b_dist, c_dist = abs(b - c), abs(a - c), abs(a + b - 2 * c)
            predictor = np.where((a_dist <= b_dist) & (a_dist <= c_dist), a, np.where(b_dist <= c_dist, b, c))
        raster[mask] -= predictor
    result = np.empty((len(flags), row_size + 1), dtype=np.uint8)
    result[:, 0] = selected
    result[:, 1:] = raster
    return result.tobytes()


def raster_layout(prefix: bytes):
    if len(prefix) < 33 or CHUNK.unpack_from(prefix, 8) != (13, b"IHDR"):
        return None
    width, height, depth, kind, _, _, interlaced = struct.unpack_from(">IIBBBBB", prefix, 16)
    mode = RASTER_MODES.get(kind)
    if depth != 8 or mode is None or interlaced or not width or not height:
        return None
    if width * height * len(mode) > MAX_SCANLINES:
        return None
    return width, height, mode


def build_archive(data: bytes, mode: int, recipe: bytes, prefix: bytes, lengths, suffix: bytes,
                  flags: bytes, payload: bytes) -> bytes:
    layout = bytearray(recipe)
    for value in (len(lengths), *lengths, len(prefix), len(suffix), len(flags)):
        append_uint(layout, value)
    layout.extend(prefix + suffix + flags)
    if mode == 0:
        payload = compress_xz(bytes(layout) + payload)
    else:
        metadata = compress_xz(layout)
        layout = bytearray()
        append_uint(layout, len(metadata))
        payload = bytes(layout) + metadata + payload
    return HEADER.pack(TXP, 0, mode, len(data), zlib.crc32(data)) + payload


def pixel_layout(image: Image.Image, layout: int, inverse: bool = False) -> Image.Image:
    if not 1 <= layout <= 3:
        raise ValueError("invalid JPEG XL pixel layout")
    if inverse and layout & 1:
        image = image.transpose(Image.Transpose.TRANSPOSE)
    if layout & 2:
        channels = np.array(image)
        red, green, blue = (channels[:, :, i].copy() for i in range(3))
        if inverse:
            channels[:, :, 0] = green + red - np.uint8(128)
            channels[:, :, 2] = blue + green - np.uint8(128)
        else:
            channels[:, :, 0] = red - green + np.uint8(128)
            channels[:, :, 2] = blue - green + np.uint8(128)
        image = Image.fromarray(channels)
    if not inverse and layout & 1:
        image = image.transpose(Image.Transpose.TRANSPOSE)
    return image


def jpegxl_candidates(image: Image.Image, tools: Path, efforts=(7, 9, 10)) -> dict[int, bytes]:
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        source = root / ("source.ppm" if image.mode == "RGB" else "source.png")
        Image.frombytes(image.mode, image.size, image.tobytes()).save(source)
        candidates = {}
        for effort in efforts:
            output = root / f"effort-{effort}.jxl"
            options = ("--allow_expert_options",) if effort == 11 else ()
            try:
                command(tools / "cjxl.exe", source, output, "-d", "0", "-e", str(effort),
                        "--keep_invisible=1", "--num_threads=2", *options, timeout=30 if effort == 11 else None)
            except subprocess.TimeoutExpired:
                if effort != 11:
                    raise
                continue
            candidates[effort] = output.read_bytes()
        return candidates


def decode_jpegxl(payload: bytes, tools: Path, width: int, height: int, kind: str) -> bytes:
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        source = root / "source.jxl"
        restored = root / ("restored.ppm" if kind == "RGB" else "restored.png")
        source.write_bytes(payload)
        command(tools / "djxl.exe", source, restored, "--num_threads=2")
        with Image.open(restored) as image:
            if image.size != (width, height) or image.mode != kind:
                raise ValueError("wrong JPEG XL raster size or type")
            return image.tobytes()


def jpeg_preview(payload: bytes, shape: tuple[int, int]) -> np.ndarray:
    with Image.open(io.BytesIO(payload)) as preview:
        if preview.format != "JPEG" or preview.mode != "RGB" or preview.size != shape:
            raise ValueError("wrong JPEG predictor size or type")
        return np.array(preview)


def jpeg_prediction(image: Image.Image, quality: int, subsampling: int) -> bytes:
    with tempfile.TemporaryFile() as preview:
        try:
            image.save(preview, format="JPEG", quality=quality, subsampling=subsampling, optimize=True)
        except OSError:
            preview.seek(0)
            preview.truncate()
            image.save(preview, format="JPEG", quality=quality, subsampling=subsampling)
        preview.seek(0)
        return preview.read()


@lru_cache(maxsize=1)
def luma_quantization_tables() -> dict[int, np.ndarray]:
    tables = {}
    black = Image.new("RGB", (8, 8))
    for quality in range(55, 100):
        blob = io.BytesIO()
        black.save(blob, "JPEG", quality=quality)
        with Image.open(blob) as jpeg:
            tables[quality] = np.asarray(jpeg.quantization[0][1:])
    return tables


def estimate_jpeg_quality(image: Image.Image) -> tuple[int, float] | None:
    width, height = image.size
    wide, tall = width // 8, height // 8
    if not wide or not tall:
        return None
    y = np.asarray(image)[:tall * 8, :wide * 8] @ np.array([0.299, 0.587, 0.114])
    blocks = y.reshape(tall, 8, wide, 8).transpose(0, 2, 1, 3).reshape(-1, 8, 8)
    sample = blocks[::max(1, (len(blocks) + 2047) // 2048)] - 128
    n = np.arange(8)
    dct = np.cos(np.pi * n[:, None] * (n + 0.5) / 8) * 0.5
    dct[0] /= np.sqrt(2)
    ac = (dct @ sample @ dct.T).reshape(-1, 64)[:, 1:]
    active = np.abs(ac) > 20
    best = None
    for quality, step in luma_quantization_tables().items():
        mask = active & (step >= 3)
        if np.count_nonzero(mask) < 64:
            continue
        # A previous JPEG quantizer leaves coefficients clustered near multiples of its step.
        score = float(np.cos(2 * np.pi * ac / step)[mask].mean())
        if score >= 0.35 and (best is None or score > best[1]):
            best = quality, score
    return best


def undo_chroma_upsampling(samples: np.ndarray) -> np.ndarray:
    intervals = samples.shape[0] // 2
    if intervals == 1:
        return samples.mean(axis=0, keepdims=True)
    left, right = samples[1:-1:2], samples[2:-1:2]
    target = np.zeros_like(samples[::2])
    target[:-1] += 0.75 * left + 0.25 * right
    target[1:] += 0.25 * left + 0.75 * right
    target[0] += samples[0]
    target[-1] += samples[-1]
    # Solve the tridiagonal normal equations for libjpeg's approximate 3:1 interpolation.
    diagonal = np.full(intervals, 1.25)
    diagonal[[0, -1]] = 1.625
    for i in range(1, intervals):
        factor = 0.375 / diagonal[i - 1]
        diagonal[i] -= factor * 0.375
        target[i] -= factor * target[i - 1]
    target[-1] /= diagonal[-1]
    for i in range(intervals - 2, -1, -1):
        target[i] = (target[i] - 0.375 * target[i + 1]) / diagonal[i]
    return target


def restore_jpeg_chroma(image: Image.Image) -> Image.Image:
    ycc = np.asarray(image) @ np.array([
        [0.299, -0.1687358916, 0.5],
        [0.587, -0.3312641084, -0.4186875892],
        [0.114, 0.5, -0.0813124108],
    ])
    for channel in (1, 2):
        values = undo_chroma_upsampling(undo_chroma_upsampling(ycc[:, :, channel]).T).T + 128
        ycc[:, :, channel] = values.repeat(2, axis=0).repeat(2, axis=1)
    return Image.frombytes("YCbCr", image.size, np.rint(ycc).clip(0, 255).astype(np.uint8).tobytes())


def jpeg_residual(image: Image.Image, predictor: bytes) -> dict[str, bytes]:
    pixels = np.asarray(image)
    residual = pixels - jpeg_preview(predictor, image.size) + np.uint8(128)
    prefix = bytearray()
    append_uint(prefix, len(predictor))
    prefix.extend(predictor)
    if not np.any(residual != 128):
        return {"zero": bytes(prefix) + b"\x00"}
    webp = io.BytesIO()
    Image.fromarray(residual).save(webp, "WEBP", lossless=True, quality=100, method=6)
    return {
        "xz": bytes(prefix) + b"\x01" + compress_xz(residual.tobytes()),
        "webp": bytes(prefix) + b"\x02" + webp.getvalue(),
    }


def decode_jpeg_residual(payload: bytes, width: int, height: int) -> bytes:
    length, offset = read_uint(payload, 0)
    end = offset + length
    if end >= len(payload):
        raise ValueError("truncated JPEG predictor")
    prediction = jpeg_preview(payload[offset:end], (width, height))
    mode, correction = payload[end], payload[end + 1:]
    if mode == 0 and not correction:
        return prediction.tobytes()
    if mode == 1:
        restored = decompress_xz(correction, width * height * 3)
        residual = np.frombuffer(restored, dtype=np.uint8).reshape((height, width, 3))
    elif mode == 2:
        with Image.open(io.BytesIO(correction)) as image:
            if image.mode != "RGB" or image.size != (width, height):
                raise ValueError("wrong JPEG correction size or type")
            residual = np.array(image)
    else:
        raise ValueError("invalid JPEG correction codec")
    return (prediction + residual - np.uint8(128)).tobytes()


def unpack_png(archive: bytes, jpegxl_tools: Path | None = None, *, pixel_decoder=None) -> bytes:
    if len(archive) < HEADER.size:
        raise ValueError("truncated PNG replay archive")
    magic, codec, mode, expected, checksum = HEADER.unpack_from(archive)
    if magic != TXP or codec or mode >= len(MODES):
        raise ValueError("invalid exact PNG archive")
    payload = archive[HEADER.size:]
    if mode:
        size, offset = read_uint(payload, 0)
        end = offset + size
        if end >= len(payload):
            raise ValueError("truncated PNG layout")
        metadata = decompress_xz(payload[offset:end], expected + MAX_SCANLINES)
        image_data = payload[end:]
    else:
        metadata = decompress_xz(payload, expected + MAX_SCANLINES)
        image_data = b""
    recipe = metadata[:RECIPE.size]
    count, offset = read_uint(metadata, RECIPE.size)
    if not 1 <= count <= min(expected // 12, len(metadata) - offset):
        raise ValueError("invalid PNG chunk count")
    lengths = []
    for _ in range(count):
        value, offset = read_uint(metadata, offset)
        lengths.append(value)
    prefix_size, offset = read_uint(metadata, offset)
    suffix_size, offset = read_uint(metadata, offset)
    flags_size, offset = read_uint(metadata, offset)
    end = offset + prefix_size + suffix_size
    if end + flags_size > len(metadata) or end - offset + sum(lengths) + count * 12 != expected:
        raise ValueError("wrong PNG archive layout size")
    prefix, suffix = metadata[offset:offset + prefix_size], metadata[offset + prefix_size:end]
    flags = metadata[end:end + flags_size]
    if mode:
        layout = raster_layout(prefix)
        if layout is None:
            raise ValueError("unsupported PNG raster layout")
        width, height, kind = layout
        if len(flags) != (height if recipe[0] else 0) or end + flags_size != len(metadata):
            raise ValueError("invalid PNG scanline flags")
        if mode == 1:
            with Image.open(io.BytesIO(image_data)) as image:
                if image.size != (width, height) or image.mode not in (kind, "RGB"):
                    raise ValueError("wrong PNG raster size or type")
                pixels = image.convert(kind).tobytes()
        elif mode == 2:
            if pixel_decoder is None:
                raise ValueError("research-only PNG pixel codec")
            pixels = pixel_decoder(image_data)
        elif mode == 5:
            if kind != "RGB":
                raise ValueError("JPEG predictor only supports RGB")
            pixels = decode_jpeg_residual(image_data, width, height)
        else:
            if jpegxl_tools is None:
                raise ValueError("JPEG XL archives require the JPEG XL research decoder")
            if mode == 3:
                pixels = decode_jpegxl(image_data, jpegxl_tools, width, height, kind)
            else:
                if not image_data or image_data[0] not in (1, 2, 3):
                    raise ValueError("invalid JPEG XL pixel layout")
                layout = image_data[0]
                dimensions = (height, width) if layout & 1 else (width, height)
                rearranged = decode_jpegxl(image_data[1:], jpegxl_tools, *dimensions, kind)
                pixels = pixel_layout(Image.frombytes(kind, dimensions, rearranged), layout, inverse=True).tobytes()
        if recipe[0]:
            filtered = reconstruct_scanlines(pixels, width, len(kind), flags)
            idat = encode_idat(filtered, recipe)
        else:
            idat = pillow_idat(Image.frombytes(kind, (width, height), pixels), recipe)
    else:
        if flags or not recipe[0]:
            raise ValueError("unexpected PNG scanline flags")
        idat = encode_idat(metadata[end:], recipe)
    if len(idat) != sum(lengths):
        raise ValueError("encoded PNG stream changed")
    result = bytearray(prefix)
    offset = 0
    for length in lengths:
        result.extend(png_chunk(b"IDAT", idat[offset:offset + length]))
        offset += length
    result.extend(suffix)
    if len(result) != expected or zlib.crc32(result) != checksum:
        raise ValueError("exact PNG archive did not match original checksum")
    return bytes(result)


def png_archives(
    data: bytes, jpegxl_tools: Path | None = None, *, compare_layouts: bool = False,
    compare_jpeg: bool = False, reference_jpeg: bytes | None = None, jpegxl_efforts: tuple = (7, 9, 10),
    inferred_jpeg: bool = False, pixel_encoder=None,
) -> tuple[dict[str, bytes], dict]:
    if compare_layouts and jpegxl_tools is None:
        raise ValueError("JPEG XL tools are required for layout trials")
    layout = split_idat(data)
    if layout is None:
        return {}, {"recipe": "unsupported or invalid IDAT"}
    prefix, lengths, idat, suffix = layout
    decoder = zlib.decompressobj()
    try:
        filtered = decoder.decompress(idat, MAX_SCANLINES + 1)
    except zlib.error:
        return {}, {"recipe": "invalid zlib stream"}
    if not decoder.eof or decoder.unused_data or len(filtered) > MAX_SCANLINES:
        return {}, {"recipe": "unsupported zlib stream"}
    def build(mode, recipe, flags, payload):
        return build_archive(data, mode, recipe, prefix, lengths, suffix, flags, payload)

    variants = {}
    fingerprint = None
    raster = None
    if layout := raster_layout(prefix):
        width, height, kind = layout
        step = 1 + width * len(kind)
        if len(filtered) == height * step:
            flags = filtered[::step]
            with Image.open(io.BytesIO(data)) as decoded:
                image = None if getattr(decoded, "is_animated", False) else decoded.copy()
            if (image is not None and image.mode == kind and image.size == (width, height)
                    and reconstruct_scanlines(image.tobytes(), width, len(kind), flags) == filtered):
                raster = image, flags
    replay = find_pillow_recipe(raster[0], idat) if raster else None
    zlib_recipe = None if replay else find_recipe(idat, filtered)
    if replay is None and zlib_recipe is None:
        return {}, {"recipe": "Pillow and zlib replay could not match"}
    if zlib_recipe:
        variants[MODES[0]] = build(0, zlib_recipe, b"", filtered)
    if raster:
        image, flags = raster
        recipe = replay or zlib_recipe
        flags = b"" if replay else flags
        out = io.BytesIO()
        image.save(out, format="WEBP", lossless=True, quality=100, method=6, exact=True)
        with Image.open(out) as decoded:
            if decoded.convert(image.mode).tobytes() == image.tobytes():
                variants[MODES[1]] = build(1, recipe, flags, out.getvalue())
        if image.mode == "RGB" and pixel_encoder is not None:
            variants[MODES[2]] = build(2, recipe, flags, pixel_encoder(image))
        if jpegxl_tools is not None:
            efforts = (10, 11) if compare_layouts else jpegxl_efforts
            for effort, jpegxl in jpegxl_candidates(image, jpegxl_tools, efforts).items():
                variants[f"{MODES[3]}-e{effort}"] = build(3, recipe, flags, jpegxl)
        if compare_layouts:
            for layout, label in enumerate(("transpose", "green-delta", "transpose-green-delta"), 1):
                payload = jpegxl_candidates(pixel_layout(image, layout), jpegxl_tools, (10,))[10]
                variants[f"{MODES[4]}-{label}-e10"] = build(4, recipe, flags, bytes([layout]) + payload)
        if kind == "RGB" and compare_jpeg:
            for subsampling in (0, 2):
                for quality in JPEG_PREDICTOR_QUALITIES:
                    preview = jpeg_prediction(image, quality, subsampling)
                    for codec, payload in jpeg_residual(image, preview).items():
                        variants[f"{MODES[5]}-s{subsampling}-q{quality}-{codec}"] = build(5, recipe, flags, payload)
        if kind == "RGB" and (compare_jpeg or inferred_jpeg):
            fingerprint = estimate_jpeg_quality(image)
            if fingerprint is not None:
                quality, _ = fingerprint
                guesses = [(image, 0, "rgb"), (image, 2, "rgb")]
                if width % 2 == height % 2 == 0:
                    guesses.append((restore_jpeg_chroma(image), 2, "chroma-inverse"))
                for source, subsampling, label in guesses:
                    preview = jpeg_prediction(source, quality, subsampling)
                    for codec, payload in jpeg_residual(image, preview).items():
                        variants[f"{MODES[5]}-inferred-{label}-s{subsampling}-q{quality}-{codec}"] = build(
                            5, recipe, flags, payload)
        if kind == "RGB" and reference_jpeg is not None:
            for codec, payload in jpeg_residual(image, reference_jpeg).items():
                variants[f"reference-jpeg-{codec}"] = build(5, recipe, flags, payload)
    facts = {
        "recipe": list((replay or zlib_recipe)[:4]), "replay_engine": "Pillow" if replay else "zlib",
        "idat_chunks": len(lengths), "filtered_bytes": len(filtered),
    }
    if fingerprint is not None:
        facts["jpeg_fingerprint"] = {"quality": fingerprint[0], "score": round(fingerprint[1], 6)}
    return variants, facts


def command(*args, cwd=None, timeout=None) -> bytes:
    completed = subprocess.run(args, cwd=cwd, capture_output=True, timeout=timeout)
    if completed.returncode:
        raise ValueError(f"{Path(args[0]).name} exited with {completed.returncode}: "
                         + completed.stderr.decode(errors="replace")[-500:])
    return completed.stdout


def replay_environment() -> bytes:
    versions = (pillow_version, zlib.ZLIB_RUNTIME_VERSION, features.version_codec("zlib"),
                features.version_codec("jpg"), features.version_module("webp"))
    return "/".join(version or "-" for version in versions).encode("ascii")


def pack_image(data: bytes, *, best: bool, max_bytes: int) -> tuple[str, bytes] | None:
    if len(data) > MAX_PNG_INPUT or not features.check_module("webp"):
        return None
    try:
        candidates, _ = png_archives(data, inferred_jpeg=True, compare_jpeg=best)
    except PNG_ENCODE_ERRORS:
        return None
    versions = replay_environment()
    prefix = PNG_ARCHIVE_MAGIC + hashlib.sha256(data).digest() + bytes([len(versions)]) + versions
    for label, payload in sorted(candidates.items(), key=lambda item: len(item[1])):
        archive = prefix + payload
        if len(archive) >= max_bytes:
            break
        try:
            if unpack_image(archive) == data:
                return label, archive
        except ValueError:
            continue
    return None


def unpack_image(archive: bytes) -> bytes:
    if len(archive) <= 37 or archive[:4] != PNG_ARCHIVE_MAGIC:
        raise ValueError("invalid or truncated TXL PNG archive")
    offset = 37 + archive[36]
    payload = archive[offset:]
    if len(payload) < HEADER.size:
        raise ValueError("truncated TXL PNG payload")
    _, _, mode, expected, _ = HEADER.unpack_from(payload)
    if mode not in (0, 1, 5) or expected > MAX_PNG_INPUT:
        raise ValueError("invalid TXL PNG payload")
    try:
        restored = unpack_png(payload)
        if hashlib.sha256(restored).digest() != archive[4:36]:
            raise ValueError("original PNG SHA-256 mismatch")
        return restored
    except PNG_ENCODE_ERRORS as exc:
        packed_with = archive[37:offset].decode("ascii", errors="replace")
        if archive[37:offset] != replay_environment():
            raise ValueError(
                f"PNG replay failed; use the original codec versions ({packed_with})"
            ) from exc
        raise ValueError("PNG archive failed byte-exact replay (damaged archive or incompatible codec build)") from exc
