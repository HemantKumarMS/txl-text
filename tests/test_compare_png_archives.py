import io
import contextlib
import tempfile
import unittest
import zlib
from pathlib import Path

try:
    import numpy as np
    from PIL import Image, PngImagePlugin
except ImportError as error:
    raise unittest.SkipTest("PNG research tests require Pillow and NumPy") from error

from research.tools.compare_png_archives import (
    png_archives, unpack_png,
)
from txl_png import (
    PNG, decode_jpeg_residual, jpeg_prediction, jpeg_residual, pixel_layout, png_chunk,
    reconstruct_scanlines, split_idat, undo_chroma_upsampling,
)
from txl_text import MAGIC, PNG_ARCHIVE_MAGIC, main, unpack_bytes


class ExactPNGTests(unittest.TestCase):
    def test_cli_detects_png_content_and_unpack_uses_archive_header(self):
        y, x = np.indices((384, 512), dtype=np.int32)
        image = np.stack((x // 2, (x + y) // 4, (x + y) // 4 + y // 12), axis=-1).astype(np.uint8)
        meta = PngImagePlugin.PngInfo()
        meta.add_text("Caption", "Preserve metadata")
        with tempfile.TemporaryDirectory() as work, contextlib.redirect_stdout(io.StringIO()):
            source, archive, decoded, raw = (Path(work) / name for name in ("image.log", "archive", "image.bin", "raw"))
            Image.fromarray(image).save(source, "PNG", pnginfo=meta)
            original = source.read_bytes()
            self.assertEqual(main(["pack", str(source), str(archive)]), 0)
            self.assertTrue(archive.read_bytes().startswith(PNG_ARCHIVE_MAGIC))
            self.assertEqual(main(["unpack", str(archive), str(decoded)]), 0)
            self.assertEqual(decoded.read_bytes(), original)
            self.assertEqual(main(["pack", str(source), str(raw), "--format", "raw"]), 0)
            self.assertTrue(raw.read_bytes().startswith(MAGIC))
            self.assertLess(archive.stat().st_size, raw.stat().st_size)
            damaged = bytearray(archive.read_bytes())
            damaged[4] ^= 1
            with self.assertRaisesRegex(ValueError, "failed byte-exact replay"):
                unpack_bytes(bytes(damaged))

    def test_jpegxl_layouts_restore_rectangular_rasters_and_hidden_rgb(self):
        for channels in (3, 4):
            pixels = np.random.default_rng(42).integers(0, 256, (5, 9, channels), dtype=np.uint8)
            if channels == 4:
                pixels[::2, :, 3] = 0
            image = Image.fromarray(pixels)
            for mode in (1, 2, 3):
                with self.subTest(channels=channels, layout=mode):
                    restored = pixel_layout(pixel_layout(image, mode), mode, inverse=True)
                    self.assertEqual(restored.size, image.size)
                    self.assertEqual(restored.tobytes(), image.tobytes())

    def test_jpeg_corrections_restore_every_rgb_byte(self):
        rng = np.random.default_rng(42)
        image = Image.fromarray(rng.integers(0, 256, (27, 35, 3), dtype=np.uint8))
        preview = jpeg_prediction(image, 75, 2)
        variants = jpeg_residual(image, preview)
        self.assertEqual(set(variants), {"xz", "webp"})
        for blob in variants.values():
            self.assertEqual(decode_jpeg_residual(blob, image.width, image.height), image.tobytes())
        with Image.open(io.BytesIO(preview)) as decoded:
            exact = jpeg_residual(decoded, preview)
            self.assertEqual(set(exact), {"zero"})
            self.assertEqual(decode_jpeg_residual(exact["zero"], decoded.width, decoded.height), decoded.tobytes())

    def test_inverse_chroma_recovers_samples_under_the_interpolation_model(self):
        values = np.array([[0., 35.], [8., 20.], [16., 40.], [0., 0.]])
        a, b = values[:-1], values[1:]
        interpolated = np.stack((0.75 * a + 0.25 * b, 0.25 * a + 0.75 * b), axis=1).reshape(-1, 2)
        samples = np.vstack([values[:1], interpolated, values[-1:]])
        np.testing.assert_allclose(undo_chroma_upsampling(samples), values, atol=1e-10)

    def test_exact_png_preserves_chunk_boundaries_metadata_and_trailing_bytes(self):
        image = np.arange(90, dtype=np.uint8).reshape((5, 6, 3))
        flags = bytes(range(5))
        filtered = reconstruct_scanlines(image.tobytes(), 6, 3, flags)
        compressed = zlib.compress(filtered, level=6)
        header = b"\0\0\0\6\0\0\0\5\x08\x02\0\0\0"
        data = (PNG + png_chunk(b"IHDR", header) + png_chunk(b"tEXt", b"key\0old metadata")
                + png_chunk(b"IDAT", compressed[:7]) + png_chunk(b"IDAT", b"")
                + png_chunk(b"IDAT", compressed[7:]) + png_chunk(b"IEND", b"") + b"literal trailer")
        with Image.open(io.BytesIO(data)) as decoded:
            self.assertEqual(decoded.tobytes(), image.tobytes())
        variants, facts = png_archives(data)
        self.assertIn("filtered-xz", variants)
        self.assertIn("raster-txl", variants)
        self.assertEqual(facts["idat_chunks"], 3)
        for variant in variants.values():
            self.assertEqual(unpack_png(variant), data)

    def test_pillow_rgba_replay_preserves_hidden_color_and_metadata(self):
        image = Image.new("RGBA", (16, 16), (90, 20, 70, 0))
        image.putpixel((3, 5), (10, 11, 12, 255))
        metadata = PngImagePlugin.PngInfo()
        metadata.add_text("Caption", "keep exact metadata")
        buffer = io.BytesIO()
        image.save(buffer, "PNG", optimize=True, pnginfo=metadata)
        original = buffer.getvalue()
        candidates, facts = png_archives(original)
        self.assertEqual(facts["replay_engine"], "Pillow")
        self.assertEqual(unpack_png(candidates["raster-webp"]), original)

    def test_wrong_idat_checksum_does_not_produce_replay_archive(self):
        image = Image.new("RGB", (4, 4))
        output = io.BytesIO()
        image.save(output, "PNG")
        png = output.getvalue()
        prefix, lengths, _, _ = split_idat(png)
        broken = bytearray(png)
        broken[len(prefix) + 8 + lengths[0]] ^= 1
        self.assertEqual(png_archives(bytes(broken))[0], {})


if __name__ == "__main__":
    unittest.main()
