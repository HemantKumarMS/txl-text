import contextlib
import hashlib
import io
import json
import random
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from txl_text import (
    HEADER, JOINT_COLUMN_MODE, TRANSFORMS, ipv4_joint_payloads, join_ipv4_dictionary,
    join_ipv4_joint, main, pack_clock_lane, pack_header_columns, split_ipv4_dictionary,
    split_ipv4_tokens, trials, unpack_bytes, unpack_clock_lane,
)
from txl_text import MAGIC, PNG_SIGNATURE


class CompressionLabTests(unittest.TestCase):
    def test_auto_falls_back_to_raw_for_png_without_the_optional_backend(self):
        data = PNG_SIGNATURE + b"literal"
        with tempfile.TemporaryDirectory() as work, contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            source, packed, rejected = (Path(work) / name for name in ("input", "archive", "rejected"))
            source.write_bytes(data)
            with patch("txl_text.png_backend", side_effect=ValueError("install PNG support")):
                self.assertEqual(main(["pack", str(source), str(packed)]), 0)
                self.assertEqual(main(["pack", str(source), str(rejected), "--format", "png"]), 1)
            self.assertTrue(packed.read_bytes().startswith(MAGIC))
            self.assertEqual(unpack_bytes(packed.read_bytes()), data)
            self.assertFalse(rejected.exists())

    def test_transforms_preserve_exact_bytes(self):
        inputs = [
            b"",
            b"a",
            b"\n\r\n\n",
            bytes(range(256)) + b"AaZz",
            (
                b"INFO id=00009 n=-14\r\nWARN id=01 n=999\n"
                b"INFO id=8 n=-7\r\nINFO id=00007 n=-0002\n"
                b"INFO id=12345678901234567890123 n=+003\n"
                b"\xff\x00caf\xc3\xa9"
            ),
        ]
        for transform in TRANSFORMS:
            for data in inputs:
                with self.subTest(transform=transform.name, size=len(data)):
                    self.assertEqual(transform.inverse(transform.forward(data), len(data)), data)

    def test_column_prediction_improves_repeated_number_fields(self):
        data = b"".join(f"INFO seq={i:06d} elapsed={i % 10:02d}ms\r\n".encode()
                        for i in range(600))
        measurements = dict(
            (trial.transform, trial.archive_bytes)
            for trial, _ in trials(data, ["deflate"], ["template-delta", "template-columns"])
        )
        self.assertLess(measurements["template-delta"], measurements["raw"])
        self.assertLess(measurements["template-delta"], measurements["template-columns"])

    def test_header_columns_recover_shared_fields_and_mixed_whitespace(self):
        rng = random.Random(29)
        names = [bytes(rng.choice(b"abcdefghijklmnopqrstuvwxyz") for _ in range(10))
                 for _ in range(120)]
        rows = []
        for i in range(800):
            name, message = rng.choice(names), rng.choice(names)
            rows.append(f"{i + i // 8:010d} ".encode() + name + b"\t" + name
                        + b"\t\tmessage " + message + b"\r")
        data = b"\n".join(rows + [b"", b" short line", b"\xff\t\tend"])
        variants = dict(
            (trial.transform, (trial.archive_bytes, archive))
            for trial, archive in trials(data, ["lzma2"], ["header-columns", "template-delta"])
        )
        self.assertLess(variants["header-columns"][0], variants["template-delta"][0])
        self.assertEqual(unpack_bytes(variants["header-columns"][1]), data)

    def test_ipv4_dictionary_preserves_literals_and_multibyte_ids(self):
        addresses = b" ".join(f"192.0.2.{i}".encode("ascii") for i in range(140))
        data = (b"\xff\t" + addresses + b"\r\n[192.0.2.139]:22 0.0.0.0 255.255.255.255"
                b" 192.000.2.1 192.0.2.999 1.2.3.4.5\n192.0.2.139")
        encoded = split_ipv4_dictionary(data)
        self.assertIsNotNone(encoded)
        self.assertEqual(join_ipv4_dictionary(encoded, len(data)), data)
        self.assertIsNone(split_ipv4_dictionary(b"192.000.2.1 192.0.2.999 1.2.3.4.5"))
        self.assertIsNone(split_ipv4_dictionary(b"192.0.2.1\0"))

    def test_ipv4_is_opt_in_and_keeps_old_archive_when_it_ties(self):
        data = b"INFO status=200 elapsed=30ms"
        requested = list(trials(data, ["lzma2"], ["header-columns-ipv4"]))
        variants = {trial.transform: (trial, archive) for trial, archive in requested}
        old, new = (variants[key][0] for key in ("header-columns", "header-columns-ipv4"))
        self.assertEqual(old.archive_bytes, new.archive_bytes)
        self.assertEqual(unpack_bytes(variants["header-columns-ipv4"][1]), data)
        self.assertNotEqual(min(requested, key=lambda result: result[0].archive_bytes)[0].transform,
                            "header-columns-ipv4")
        self.assertNotIn("header-columns-ipv4", [trial.transform for trial, _ in trials(data, ["lzma2"])])

    def test_joint_dictionary_orders_preserve_mixed_fields_and_reject_truncation(self):
        data = (b"\xff\t255.255.255.255 n=00004\r\n[0.0.0.0]:22 n=-03\r\n"
                b"203.0.113.8 n=00002\n0.0.0.0 n=42\n255.255.255.255 n=007"
                b" 192.000.2.1 192.0.2.999 1.2.3.4.5")
        for payload in ipv4_joint_payloads(*split_ipv4_tokens(data)):
            with self.subTest(order=payload[0]):
                self.assertEqual(join_ipv4_joint(bytes(payload), len(data)), data)
                with self.assertRaises(ValueError):
                    join_ipv4_joint(bytes(payload[:-1]), len(data))

    def test_joint_mode_improves_interleaved_addresses_and_numbers(self):
        rng = random.Random(480)
        rows = [f"INFO client={rng.choice((10, 52, 94))}.0.0.{rng.randrange(256)} seq={i:06}\r".encode()
                for i in range(1200)]
        data = b"\n".join(rows)
        # With one constant header, the next lane contains an IPv4 field and no message body.
        joint = pack_header_columns(rows, 2, ipv4=True, joint=True)
        separate = pack_header_columns(rows, 2, ipv4=True)
        self.assertLess(len(joint), len(separate))
        variants = dict((trial.transform, archive) for trial, archive
                        in trials(data, ["deflate"], ["header-columns-joint"]))
        self.assertEqual(unpack_bytes(variants["header-columns-joint"]), data)
        self.assertLessEqual(len(variants["header-columns-joint"]), len(variants["header-columns-ipv4"]))

    def test_clock_lane_exact_across_rollover_and_noncanonical_times(self):
        data = (b"23:59:59 \n00:00:00 \n00:00:00 \nnot a time\xff\n12:00:00 \n00:00:00 "
                b"\n24:00:00 \n01:02:03  \n23:59:59 \n")
        payload = pack_clock_lane(data)
        self.assertEqual(unpack_clock_lane(payload, len(data)), data)
        with self.assertRaisesRegex(ValueError, "truncated clock lane"):
            unpack_clock_lane(payload[:-1], len(data))

    def test_typed_clock_earns_its_archive_space(self):
        rows = [f"LOG {i // 3600:02d}:{i // 60 % 60:02d}:{i % 60:02d} status=200".encode()
                for i in range(2500)]
        data = b"\n".join(rows)
        measured = dict((trial.transform, archive) for trial, archive
                        in trials(data, ["deflate"], ["header-columns-typed"]))
        self.assertLess(len(measured["header-columns-typed"]), len(measured["header-columns-joint"]))
        self.assertEqual(unpack_bytes(measured["header-columns-typed"]), data)

    def test_best_pack_matches_explicit_size_first_settings(self):
        data = b"".join(f"INFO 00:00:{i % 60:02d} seq={i:04d} ip=192.0.2.1\n".encode()
                        for i in range(120))
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory, contextlib.redirect_stdout(io.StringIO()):
            root = Path(directory)
            source, best, explicit = (root / name for name in ("source.log", "best.txl", "explicit.txl"))
            source.write_bytes(data)
            options = ["--codec", "deflate"]
            self.assertEqual(main(["pack", str(source), str(best), "--best", *options]), 0)
            self.assertEqual(main(["pack", str(source), str(explicit), *options, "--transform", "template-delta",
                                   "--transform", "header-columns-typed"]), 0)
            self.assertEqual(best.read_bytes(), explicit.read_bytes())
            self.assertEqual(unpack_bytes(best.read_bytes()), data)

    def test_pack_and_unpack_match_benchmark_winner(self):
        data = b"".join(f"clock {i:04d} requests={i * 16:05d}\r\n".encode()
                        for i in range(200))
        options = ["--codec", "deflate", "--transform", "template-delta"]
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory, contextlib.redirect_stdout(io.StringIO()):
            root = Path(directory)
            source, archive = root / "source.log", root / "packed.txl"
            restored, report = root / "restored.log", root / "results.json"
            source.write_bytes(data)
            self.assertEqual(main(["bench", str(source), *options, "--json", str(report)]), 0)
            self.assertEqual(main(["pack", str(source), str(archive), *options]), 0)
            self.assertEqual(main(["unpack", str(archive), str(restored)]), 0)
            result = json.loads(report.read_text(encoding="utf-8"))["files"][0]
            self.assertEqual(result["sha256"], hashlib.sha256(data).hexdigest())
            self.assertEqual(archive.stat().st_size, min(row["archive_bytes"] for row in result["trials"]))
            self.assertEqual(restored.read_bytes(), data)

    def test_unpack_rejects_mismatched_original_checksum(self):
        _, archive = next(trials(b"original bytes", ["deflate"], ["raw"]))
        modified = bytearray(archive)
        modified[HEADER.size - 1] ^= 1
        with self.assertRaisesRegex(ValueError, "integrity check failed"):
            unpack_bytes(modified)


if __name__ == "__main__":
    unittest.main()
