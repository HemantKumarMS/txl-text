"""Verify the frozen public text corpus; optionally download missing inputs."""

import argparse
import hashlib
import json
import shutil
import tarfile
import tempfile
import zipfile
from pathlib import Path
from urllib.request import urlopen


RESEARCH = Path(__file__).resolve().parents[1]
CORPUS = RESEARCH.parent / "compression-lab-inputs"
LOGHUB = "https://raw.githubusercontent.com/logpai/loghub/dd61d0952749ee7963bde24220d1be5ede023033"
ZENODO = "https://zenodo.org/records/8196385/files"
SOURCES = {
    **{f"{name}_2k.log": (f"{LOGHUB}/{name}/{name}_2k.log", None)
       for name in ("Apache", "BGL", "HDFS", "OpenSSH", "Spark")},
    **{f"full-loghub/{name}.log": (f"{ZENODO}/{name}.tar.gz", f"{name}.log")
       for name in ("Apache", "Linux", "Proxifier", "Zookeeper")},
    "ipv4-holdout/OpenStack.log": (f"{ZENODO}/OpenStack.tar.gz", "openstack_abnormal.log"),
    "ipv4-holdout/Hadoop.log": (
        f"{ZENODO}/Hadoop.zip",
        "application_1445062781478_0017/container_1445062781478_0017_01_000001.log",
    ),
    "typed-holdout/Mac.log": (f"{ZENODO}/Mac.tar.gz", "Mac.log"),
    "pride-and-prejudice.txt": (
        "https://raw.githubusercontent.com/GITenberg/Pride-and-Prejudice_1342/"
        "81db45c9c48c592f0b77f01fc59e677ad0a5634e/1342.txt", None,
    ),
    **{f"rfc{number}.txt": (f"https://www.rfc-editor.org/rfc/rfc{number}.txt", None)
       for number in (1951, 9110)},
}


def obtain(url: str, member: str | None, limit: int) -> bytes:
    with urlopen(url, timeout=60) as response:
        if member is None:
            return response.read(limit + 1)
        with tempfile.TemporaryFile() as downloaded:
            shutil.copyfileobj(response, downloaded)
            downloaded.seek(0)
            if url.endswith(".zip"):
                with zipfile.ZipFile(downloaded) as archive, archive.open(member) as source:
                    return source.read(limit + 1)
            with tarfile.open(fileobj=downloaded) as archive:
                source = archive.extractfile(member)
                if source is None:
                    raise ValueError(f"{member} is not a file in {url}")
                with source:
                    return source.read(limit + 1)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("names", metavar="NAME", nargs="*", help="file name, or all files when omitted")
    parser.add_argument("--root", type=Path, default=CORPUS)
    parser.add_argument("--fetch", action="store_true", help="download missing files, never replace local files")
    parser.add_argument("--conversation", action="store_true", help="use only the frozen conversation holdouts")
    args = parser.parse_args()
    filename = "conversation-holdout-manifest.json" if args.conversation else "typed-benchmark-results.json"
    report = json.loads((RESEARCH / "benchmarks" / filename).read_text(encoding="utf-8"))
    expected = {row["name"]: row for row in report["files"]}
    sources = ({f"conversation-holdout/{row['name']}": (row["url"], row["member"]) for row in expected.values()}
               if args.conversation else SOURCES)
    if unknown := set(args.names) - expected.keys():
        parser.error(f"unknown dataset: {', '.join(sorted(unknown))}")
    for relative, (url, member) in sources.items():
        name = Path(relative).name
        if args.names and name not in args.names:
            continue
        target = args.root / relative
        row = expected[name]
        present = target.is_file()
        if not present and not args.fetch:
            parser.error(f"missing {target}; rerun with --fetch")
        cap = row.get("cap")
        data = target.read_bytes() if present else obtain(url, member, cap or row["input_bytes"])
        if not present and cap is not None and len(data) > cap:
            data = data[:data.rfind(b"\n", 0, cap) + 1]
        if len(data) != row["input_bytes"] or hashlib.sha256(data).hexdigest() != row["sha256"]:
            parser.error(f"{target}: bytes differ from the frozen benchmark input")
        if not present:
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as output:
                output.write(data)
        print(target)


if __name__ == "__main__":
    main()
