"""Recalculate the TXL study's comparisons from its saved benchmark reports."""

import argparse
import json
from pathlib import Path


REPORTS = Path(__file__).resolve().parents[1] / "benchmarks"


def report(name: str, root: Path = REPORTS) -> dict:
    return json.loads((root / name).read_text(encoding="utf-8"))


def smaller(new: int, baseline: int | float) -> float:
    return round(100 * (1 - new / baseline), 4)


def aggregate(rows: list[dict], baseline: str) -> dict:
    new = sum(row["selected_bytes"] for row in rows)
    old = sum(row[baseline] for row in rows)
    return {"files": len(rows), "wins": sum(row["selected_bytes"] < row[baseline] for row in rows),
            "ties": sum(row["selected_bytes"] == row[baseline] for row in rows),
            "selected_bytes": new, "baseline_bytes": round(old, 4), "pct_smaller": smaller(new, old)}


def verify_identity(current: dict, reference: dict) -> None:
    if any(current[key] != reference[key] for key in ("input_bytes", "sha256")):
        raise ValueError(f"{current['name']}: input bytes differ between reports")


def summarize(runs: Path = REPORTS) -> dict:
    measured = {}
    for name in ("joint-benchmark-results.json", "joint-mac-holdout-results.json"):
        for row in report(name, runs)["files"]:
            measured[row["name"]] = row
    files = {}
    for current in report("typed-benchmark-results.json", runs)["files"]:
        name = current["name"]
        previous = measured[name]
        verify_identity(current, previous)
        if current["native_bytes"] != previous["native_bytes"]:
            raise ValueError(f"{name}: stock codec sizes differ between runs")
        legacy = min((row for row in previous["trials"] if row["transform"] != "header-columns-joint"),
                     key=lambda row: row["archive_bytes"])
        joint = min((row for row in previous["trials"] if row["transform"] == "header-columns-joint"),
                    key=lambda row: row["archive_bytes"])
        typed = min((row for row in current["trials"] if row["transform"] == "header-columns-typed"),
                    key=lambda row: row["archive_bytes"])
        winner = min((legacy, joint, typed), key=lambda row: row["archive_bytes"])
        native = min(current["native_bytes"].values())
        files[name] = {
            "name": name, "input_bytes": current["input_bytes"], "sha256": current["sha256"],
            "stock_bytes": native, "prior_bytes": legacy["archive_bytes"], "joint_bytes": joint["archive_bytes"],
            "typed_bytes": typed["archive_bytes"], "selected_bytes": winner["archive_bytes"],
            "selected_codec": winner["codec"], "selected_transform": winner["transform"],
            "selected_pct_smaller_than_stock": smaller(winner["archive_bytes"], native),
            "selected_pct_smaller_than_prior": smaller(winner["archive_bytes"], legacy["archive_bytes"]),
        }
    if set(files) != set(measured):
        raise ValueError("the typed and joint reports cover different datasets")

    logshrink = []
    for reference in report("logshrink-comparison-results.json")["rows"]:
        row = files[reference["input"]]
        verify_identity(row, reference)
        logshrink.append({"name": row["name"], "selected_bytes": row["selected_bytes"],
                          "bare_bytes": reference["logshrink_archive_bytes"],
                          "exact_bytes": reference["logshrink_verified_bytes"]})

    published = {"LogFold": [], "LogPrism": []}
    for reference in report("logfold-logprism-comparison.json")["files"]:
        row = files[reference["input"]]
        verify_identity(row, reference)
        for source, target in reference["published_targets"].items():
            implied = row["input_bytes"] / target["published_ratio"]
            published[source].append({"name": row["name"], "selected_bytes": row["selected_bytes"],
                                      "implied_bytes": implied,
                                      "included": target["included_in_total"],
                                      "pct_smaller_than_implied": smaller(row["selected_bytes"], implied)})

    orders = report("joint-order-results.json", runs)["files"]
    for row in orders:
        current = files[row["name"]]
        verify_identity(current, row)
        if row["orders"]["adaptive"]["best_bytes"] != current["joint_bytes"]:
            raise ValueError(f"{row['name']}: adaptive ablation disagrees with main experiment")

    logs = [row for row in files.values() if row["name"].endswith(".log")]
    full_logs = [row for row in logs if not row["name"].endswith("_2k.log")]
    prose = [row for row in files.values() if row["name"].endswith(".txt")]
    return {
        "formula": "100 * (1 - selected archive bytes / baseline bytes); aggregates sum bytes first",
        "files": list(files.values()),
        "groups": {
            label: {"vs_prior": aggregate(rows, "prior_bytes"), "vs_stock": aggregate(rows, "stock_bytes")}
            for label, rows in (("logs", logs), ("full_logs", full_logs), ("prose", prose))
        },
        "logshrink_windows_adapter": {"rows": logshrink, "vs_bare": aggregate(logshrink, "bare_bytes"),
                                     "vs_exact": aggregate(logshrink, "exact_bytes")},
        "published_estimates_not_head_to_head": {
            name: {"rows": rows, "aggregate": aggregate([row for row in rows if row["included"]], "implied_bytes")}
            for name, rows in published.items()
        },
        "dictionary_order_totals": {
            order: sum(row["orders"][order]["best_bytes"] for row in orders) for order in orders[0]["orders"]
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=Path, default=REPORTS, help="directory with the current four TXL trial reports")
    parser.add_argument("--json", type=Path, help="write the summary to a new file")
    args = parser.parse_args()
    text = json.dumps(summarize(args.runs), indent=2)
    if args.json:
        with args.json.open("x", encoding="utf-8") as output:
            output.write(text + "\n")
    else:
        print(text)


if __name__ == "__main__":
    main()
