r"""Compare TXL with a pinned LogShrink checkout on identical input bytes.

Windows setup: apply logshrink-environment.patch to the pinned checkout.
Build THULR.exe from main.cpp, template.cpp and LengthSearch.cpp, and
Elastic.exe from elastic.cpp, inside python_compression\parser. For both use
GCC -std=c++11 -include <absolute path to logshrink-windows.hpp>
-Wl,--stack,67108864. This run used w64devkit 2.11.0 and 7-Zip 26.04.

The Python 3.12 environment used numpy==1.26.4, pandas==2.2.3,
scipy==1.12.0, scikit-learn==1.4.2, python-Levenshtein==0.25.1,
textdistance==4.2.1, and tqdm==4.64.0.
"""

import argparse
import builtins
import glob
import hashlib
import json
import lzma
import os
import random
import runpy
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from txl_text import append_uint, read_uint, trials


LOGSHRINK_REVISION = "59ce49434eec06c709c7e16027a46214a6c37961"
HEADER_LENGTHS = {"Apache": 6, "BGL": 9, "HDFS": 5, "Linux": 5, "OpenSSH": 5,
                  "Proxifier": 4, "Spark": 4, "Zookeeper": 6}
TEMPLATES = ("head.format", "template.col")
SCRIPT = Path(__file__).resolve()
LOGSHRINK_OPTIONS = ["-E", "E", "-C", "-K", "lzma", "-V", "-P", "-wh", "50",
                     "-th", "10", "-NC", "16", "-S", "-TN", "1"]


def worker(checkout: Path, seven_zip: Path, script: str, *args: str) -> None:
    import numpy as np

    random.seed(0)
    np.random.seed(0)
    file_open = builtins.open

    def lf_open(file, mode="r", buffering=-1, encoding=None, errors=None, newline=None,
                closefd=True, opener=None):
        if "b" not in mode and any(flag in mode for flag in "wax+") and newline is None:
            newline = "\n"
        return file_open(file, mode, buffering, encoding, errors, newline, closefd, opener)

    def command(cmd, *, shell=False):
        name, *argv = cmd.split()
        cwd = None
        if name == "python3":
            argv = [sys.executable, "-B", str(SCRIPT), "--worker", str(checkout),
                    str(seven_zip), *argv]
        elif name == "7z":
            action, archive, member, *flags = argv
            cwd = Path(member).resolve().parent
            argv = [str(seven_zip), action, str(Path(archive).resolve().with_suffix(".7z")),
                    "*", *flags, "-mmt=1", "-mtm=off", "-bso0", "-bsp0"]
        elif name == "7za":
            action, archive, output = argv
            dest = Path(output[2:]).resolve()
            argv = [str(seven_zip), action, str(Path(archive).resolve()), "-o" + str(dest),
                    "-mmt=1", "-bso0", "-bsp0"]
        elif Path(name).name in ("THULR", "Elastic"):
            argv = [str(Path(name).resolve().with_suffix(".exe")), *argv]
        elif name == "mv":
            for path in glob.glob(argv[0]):
                shutil.move(path, argv[1])
            return 0
        elif name == "rm":
            target = Path(argv[-1]).resolve()
            if not target.is_relative_to(checkout) or target == checkout:
                raise ValueError(f"refusing cleanup outside the checkout: {target}")
            if target.is_dir() and argv[0] == "-rf":
                shutil.rmtree(target)
            elif target.is_file():
                target.unlink()
            return 0
        else:
            raise ValueError(f"unexpected LogShrink command: {name}")
        code = subprocess.run(argv, cwd=cwd, check=False).returncode
        if code:
            print(f"{name} exited with status {code}", file=sys.stderr, flush=True)
        return code

    builtins.open = lf_open
    subprocess.call = command
    os.system = command
    sys.argv = [script, *args]
    sys.path[:0] = [str(Path(script).resolve().parent), str(checkout / "python_compression"),
                    str(checkout)]
    runpy.run_path(script, run_name="__main__")


def execute(repo: Path, seven_zip: Path, cwd: Path, log: Path, script: str, *args: str) -> float:
    argv = [sys.executable, "-B", str(SCRIPT), "--worker", str(repo), str(seven_zip), script, *args]
    started = time.perf_counter()
    with log.open("ab") as output:
        subprocess.run(argv, cwd=cwd, stdout=output, stderr=subprocess.STDOUT, check=True,
                       env={**os.environ, "PYTHONUTF8": "1", "PYTHONHASHSEED": "0"}, timeout=480)
    return time.perf_counter() - started


def correction(target: bytes, restored: bytes) -> bytes | None:
    """Record newline style and sparse changes in corresponding lines."""
    for mode in range(4):
        if apply_correction(restored, bytes([mode])) == target:
            return bytes([mode])

    mode = int(not target.endswith(b"\n")) | (2 if target.count(b"\r\n") == target.count(b"\n") else 0)
    desired = target.split(b"\n")
    actual = apply_correction(restored, bytes([mode])).split(b"\n")
    if len(desired) != len(actual):
        return None
    edits = bytearray([mode | 4])
    previous = -1
    for i, (old, new) in enumerate(zip(actual, desired)):
        if old == new:
            continue
        prefix = 0
        limit = min(len(old), len(new))
        while prefix < limit and old[prefix] == new[prefix]:
            prefix += 1
        suffix = 0
        while suffix < limit - prefix and old[-1 - suffix] == new[-1 - suffix]:
            suffix += 1
        replacement = new[prefix:len(new) - suffix]
        for value in (i - previous, prefix, len(old) - prefix - suffix, len(replacement)):
            append_uint(edits, value)
        edits.extend(replacement)
        previous = i
    return bytes(edits)


def apply_correction(restored: bytes, code: bytes) -> bytes:
    mode = code[0]
    if mode & 1 and restored.endswith(b"\n"):
        restored = restored[:-1]
    if mode & 2:
        restored = restored.replace(b"\n", b"\r\n")
    if not mode & 4:
        return restored

    rows = restored.split(b"\n")
    index, pos = -1, 1
    while pos < len(code):
        delta, pos = read_uint(code, pos)
        prefix, pos = read_uint(code, pos)
        removed, pos = read_uint(code, pos)
        length, pos = read_uint(code, pos)
        index += delta
        if not delta or index >= len(rows) or pos + length > len(code):
            raise ValueError("invalid line repair")
        row = rows[index]
        if prefix + removed > len(row):
            raise ValueError("line repair extends past the line")
        rows[index] = row[:prefix] + code[pos:pos + length] + row[prefix + removed:]
        pos += length
    return b"\n".join(rows)


def package(blocks, templates, sidecar: bytes) -> bytes:
    metadata = bytearray()
    append_uint(metadata, len(sidecar))
    metadata.extend(sidecar)
    for template in templates:
        append_uint(metadata, len(template))
        metadata.extend(template)
    encoded = lzma.compress(metadata, preset=9 | lzma.PRESET_EXTREME)
    package_bytes = bytearray(b"LSC1")
    append_uint(package_bytes, len(encoded))
    package_bytes.extend(encoded)
    append_uint(package_bytes, len(blocks))
    for block in blocks:
        append_uint(package_bytes, len(block))
        package_bytes.extend(block)
    return bytes(package_bytes)


def unpackage(data: bytes):
    if not data.startswith(b"LSC1"):
        raise ValueError("invalid comparison archive")
    length, cursor = read_uint(data, 4)
    metadata = lzma.decompress(data[cursor:cursor + length])
    cursor += length
    count, cursor = read_uint(data, cursor)
    blocks, templates = [], []
    for _ in range(count):
        length, cursor = read_uint(data, cursor)
        blocks.append(data[cursor:cursor + length])
        cursor += length
    sidecar_length, pos = read_uint(metadata, 0)
    sidecar = metadata[pos:pos + sidecar_length]
    pos += sidecar_length
    for _ in TEMPLATES:
        length, pos = read_uint(metadata, pos)
        templates.append(metadata[pos:pos + length])
        pos += length
    if cursor != len(data) or pos != len(metadata):
        raise ValueError("wrong comparison package length")
    return blocks, templates, sidecar


def compare_file(source: Path, repo: Path, zip_exe: Path, diagnostics: Path) -> dict:
    dataset = source.stem.removesuffix("_2k")
    if dataset not in HEADER_LENGTHS:
        raise ValueError(f"no published LogShrink header setting for {dataset}")
    raw = source.read_bytes()
    large = len(raw) >= 1_000_000
    codecs = ["lzma2"] if large else None
    transforms = ["template-delta", "template-columns"] if large else None
    ours, _ = min(trials(raw, codecs, transforms), key=lambda item: item[0].archive_bytes)
    header = next(trial for trial, _ in trials(raw, ["lzma2"], ["header-columns"])
                  if trial.transform == "header-columns")
    result = {
        "input": source.name, "input_bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),
        "txl_bytes": ours.archive_bytes, "txl_codec": ours.codec, "txl_transform": ours.transform,
        "txl_encode_s": ours.encode_s, "txl_decode_s": ours.decode_s,
        "txl_header_columns_bytes": header.archive_bytes,
        "txl_header_columns_encode_s": header.encode_s, "txl_header_columns_decode_s": header.decode_s,
    }

    home = repo / "python_compression"
    diagnostics.mkdir(parents=True, exist_ok=True)
    encode_log = diagnostics / f"{source.stem}.encode.log"
    decode_log = diagnostics / f"{source.stem}.decode.log"
    with tempfile.TemporaryDirectory(prefix="txl-", dir=home) as tmp:
        root = Path(tmp)
        staged = root / "input" / dataset / f"{dataset}.log"
        staged.parent.mkdir(parents=True)
        staged.write_bytes(raw)
        output = root / "archives"
        trained = home / "template" / dataset
        if trained.exists():
            raise ValueError(f"refusing to overwrite an existing template: {trained}")
        try:
            result["logshrink_encode_s"] = execute(
                repo, zip_exe, home, encode_log, "run.py", "-I",
                os.path.relpath(staged.parent.parent, home) + os.sep, "-ds", dataset,
                "-L", str(HEADER_LENGTHS[dataset]), "-outdir", os.path.relpath(output, home),
                *LOGSHRINK_OPTIONS,
            )
        except subprocess.CalledProcessError as exc:
            result.update(logshrink_exact=False, logshrink_encode_error=f"exit status {exc.returncode}")
            return result
        finally:
            if trained.is_dir():
                trained.rename(root / "templates")

        archives = sorted((output / dataset).glob("*.7z"), key=lambda file: int(file.stem))
        if not archives or [int(p.stem) for p in archives] != list(range(len(archives))):
            raise ValueError("LogShrink did not produce sequential archive blocks")
        blocks = [archive.read_bytes() for archive in archives]
        templates = [(root / "templates" / name).read_bytes() for name in TEMPLATES]
        baseline = package(blocks, templates, b"\0")
        result.update(logshrink_archive_bytes=sum(map(len, blocks)),
                      logshrink_raw_template_bytes=sum(map(len, templates)),
                      logshrink_packaged_bytes=len(baseline))

        decode_home = home / "decompression"
        decoded_root = root / "decode"
        decoded_root.mkdir()
        blocks, templates, _ = unpackage(baseline)
        for name, template in zip(TEMPLATES, templates):
            (decoded_root / name).write_bytes(template)
        restored_parts = []
        seconds = 0.0
        try:
            for i, block in enumerate(blocks):
                archived, restored = decoded_root / f"{i}.7z", decoded_root / f"{i}.out"
                archived.write_bytes(block)
                rel = lambda path: os.path.relpath(path, decode_home)
                seconds += execute(repo, zip_exe, decode_home, decode_log, "restore.py",
                                   "-I", rel(archived), "-O", rel(restored), "-T", rel(decoded_root),
                                   "-t", rel(decoded_root / f"part-{i}"), "-K", "lzma")
                restored_parts.append(restored.read_bytes())
        except (OSError, subprocess.SubprocessError) as exc:
            error = f"exit status {exc.returncode}" if isinstance(exc, subprocess.CalledProcessError) else str(exc)
            result.update(logshrink_exact=False, logshrink_decode_error=error)
            return result
        restored = b"".join(restored_parts)
        result.update(logshrink_decode_s=seconds, logshrink_restored_bytes=len(restored),
                      logshrink_restored_sha256=hashlib.sha256(restored).hexdigest(),
                      logshrink_restored_lf_count=restored.count(b"\n"), input_lf_count=raw.count(b"\n"),
                      logshrink_exact=restored == raw)
        sidecar = correction(raw, restored)
        if sidecar is not None:
            repaired = package(blocks, templates, sidecar)
            _, _, decoded_sidecar = unpackage(repaired)
            if apply_correction(restored, decoded_sidecar) != raw:
                raise ValueError("comparison wrapper round trip failed")
            result.update(logshrink_verified_bytes=len(repaired),
                          logshrink_repair="line patches" if sidecar[0] & 4 else "newline only" if sidecar[0] else "none",
                          logshrink_repair_raw_bytes=len(sidecar))
        return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--checkout", type=Path, required=True)
    parser.add_argument("--seven-zip", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--diagnostics", type=Path, required=True)
    parser.add_argument("files", type=Path, nargs="+")
    options = parser.parse_args()
    repo, zip_exe = options.checkout.resolve(strict=True), options.seven_zip.resolve(strict=True)
    rev = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    if rev != LOGSHRINK_REVISION:
        parser.error(f"unexpected LogShrink revision: {rev}")
    report = {"logshrink_revision": rev, "logshrink_options": LOGSHRINK_OPTIONS,
              "format": "Native Windows adapter, 7z LZMA and packed required decoder templates",
              "python": sys.version.split()[0], "rows": []}
    for source in options.files:
        print(f"Comparing {source}...", flush=True)
        try:
            row = compare_file(source, repo, zip_exe, options.diagnostics.resolve())
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            row = {"input": source.name, "error": str(exc)}
        report["rows"].append(row)
        print(json.dumps(row), flush=True)
    with options.report.open("x", encoding="utf-8") as file:
        json.dump(report, file, indent=2)
        file.write("\n")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--worker"]:
        worker(Path(sys.argv[2]), Path(sys.argv[3]), *sys.argv[4:])
    else:
        main()
