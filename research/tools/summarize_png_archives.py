"""Reproduce the exact-PNG comparison using saved complete-archive measurements."""

import argparse
import json
from pathlib import Path


REPORTS = Path(__file__).resolve().parents[1] / "benchmarks"


def report(path: Path) -> dict:
    return json.loads(path.read_bytes())


def summarize(files: list[dict]) -> dict:
    rows = []
    for row in files:
        sizes = row["archive_bytes"]
        external = {key: value for key, value in sizes.items() if not key.startswith("txl-")}
        raw = {key: value for key, value in sizes.items() if key.startswith("txl-raw-")}
        txl = {key: value for key, value in sizes.items() if key.startswith("txl-")}
        best_external = min(external, key=external.get)
        best_txl = min(txl, key=txl.get)
        best_raw = min(raw, key=raw.get)
        # A storage system can retain the original PNG without wrapping it.
        eligible = {"store": sizes["store"], **txl}
        selected = min(eligible, key=eligible.get)
        rows.append({
            "name": row["name"], "input_bytes": row["input_bytes"], "best_external": best_external,
            "best_external_bytes": sizes[best_external], "best_txl": best_txl, "best_txl_bytes": sizes[best_txl],
            "best_released_txl": best_raw, "best_released_txl_bytes": sizes[best_raw],
            "selected": selected, "selected_bytes": sizes[selected],
            "selected_bytes_saved_vs_external": sizes[best_external] - sizes[selected],
        })
    methods = set.intersection(*(set(file["archive_bytes"]) for file in files))
    methods = sorted(key for key in methods if not key.startswith("txl-"))
    external_total = sum(p["best_external_bytes"] for p in rows)
    selected_total = sum(p["selected_bytes"] for p in rows)
    return {
        "files": rows,
        "external_totals_by_method": {key: sum(row["archive_bytes"][key] for row in files) for key in methods},
        "best_external_per_file_total": external_total,
        "released_txl_per_file_total": sum(p["best_released_txl_bytes"] for p in rows),
        "txl_or_original_per_file_total": selected_total,
        "txl_or_original_wins": sum(p["selected_bytes_saved_vs_external"] > 0 for p in rows),
        "txl_or_original_ties": sum(p["selected_bytes_saved_vs_external"] == 0 for p in rows),
        "txl_or_original_bytes_saved": external_total - selected_total,
        "txl_or_original_pct_smaller": round(100 * (1 - selected_total / external_total), 4),
        "recipe_matches": sum("replay_engine" in row["png_replay"] for row in files),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reports", type=Path, default=REPORTS)
    parser.add_argument("--json", type=Path, help="write the summary to a new file")
    args = parser.parse_args()
    development = report(args.reports / "png-archive-replay-development.json")["files"]
    holdout = report(args.reports / "png-archive-holdout.json")["files"]
    expected = {Path(p["path"]).name: (p["input_bytes"], p["sha256"])
                for p in report(REPORTS / "png-holdout-manifest.json")["files"]}
    actual = {p["name"]: (p["input_bytes"], p["sha256"]) for p in holdout}
    if expected != actual:
        raise ValueError("the holdout report does not match the frozen inputs")
    text = json.dumps({
        "metric": "Smallest complete archive per file. Store means the untouched original file with zero wrapper bytes. "
                  "TXL selection excludes external codecs and permits store, so its total may lose to the external total.",
        "development": summarize(development), "holdout": summarize(holdout),
    }, indent=2)
    if args.json:
        with args.json.open("x", encoding="utf-8") as file:
            file.write(text + "\n")
    else:
        print(text)


if __name__ == "__main__":
    main()
