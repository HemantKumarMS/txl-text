"""Reproduce the conversation study's byte counts and paper-implied comparisons."""

import argparse
import json
from pathlib import Path


REPORTS = Path(__file__).resolve().parents[1] / "benchmarks"


def load(name: str, root: Path = REPORTS) -> dict:
    return json.loads((root / name).read_bytes())


def verify_input(actual: dict, frozen: dict) -> None:
    if any(actual[name] != frozen[name] for name in ("input_bytes", "sha256")):
        raise ValueError(f"{actual['name']}: input bytes differ between reports")


def comparisons(files: list[dict], baseline: dict, estimates: dict | None = None,
                extended: list[dict] | None = None) -> dict:
    if set(baseline) != {row["name"] for row in files}:
        raise ValueError("the baseline and experiment cover different datasets")
    extra = {row["name"]: row for row in extended or []}
    if extra.keys() - baseline.keys():
        raise ValueError("the extended-clock report includes an unexpected dataset")
    rows = []
    for row in files:
        name = row["name"]
        prior = baseline[name]
        verify_input(row, prior)
        if row["methods"]["typed"]["best_bytes"] != prior["typed_bytes"]:
            raise ValueError(f"{name}: shared typed baseline did not reproduce")
        candidates = {"prior-txl": prior["selected_bytes"]}
        candidates.update((method, result["best_bytes"]) for method, result in row["methods"].items()
                          if method != "typed")
        if name in extra:
            other = extra[name]
            verify_input(other, prior)
            for method, result in other["methods"].items():
                label = "extended-clock+source-grouping" if method == "source-grouping" else method
                candidates[label] = result["best_bytes"]
        winner = min(candidates, key=candidates.get)
        winner_size = candidates[winner]
        result = {
            "name": name, "winner": winner, "selected_bytes": winner_size,
            "candidate_bytes": candidates,
            "bytes_saved": candidates["prior-txl"] - winner_size,
            "pct_smaller_than_prior": round(100 * (1 - winner_size / candidates["prior-txl"]), 4),
        }
        if estimates is not None:
            estimate = estimates[name]
            result.update(logprism_paper_implied_bytes=round(estimate, 4),
                          txl_bytes_above_paper_estimate=round(winner_size - estimate, 4))
        rows.append(result)
    if estimates is not None and estimates.keys() != baseline.keys():
        raise ValueError("the paper estimates and experiment cover different datasets")
    previous = sum(row["candidate_bytes"]["prior-txl"] for row in rows)
    selected = sum(row["selected_bytes"] for row in rows)
    result = {"files": rows, "prior_bytes": previous, "selected_bytes": selected, "bytes_saved": previous - selected,
              "pct_smaller_than_prior": round(100 * (1 - selected / previous), 4)}
    if estimates is not None:
        total = sum(estimates.values())
        result.update(logprism_paper_implied_bytes=round(total, 4),
                      txl_bytes_above_paper_estimate=round(selected - total, 4))
    return result


def summarize(runs: Path, include_extended: bool = False) -> dict:
    historical = load("benchmark-summary.json")
    estimates = {row["name"]: row["implied_bytes"]
                 for row in historical["published_estimates_not_head_to_head"]["LogPrism"]["rows"] if row["included"]}
    development = {row["name"]: row for row in historical["files"] if row["name"] in estimates}
    holdout = {}
    frozen = {row["name"]: row for row in load("conversation-holdout-manifest.json")["files"]}
    for row in load("conversation-holdout-baselines.json", runs)["files"]:
        verify_input(row, frozen[row["name"]])
        sizes = row["trials"]
        holdout[row["name"]] = {
            **row, "selected_bytes": min(trial["archive_bytes"] for trial in sizes),
            "typed_bytes": min(trial["archive_bytes"] for trial in sizes if trial["transform"] == "header-columns-typed"),
        }
    extended = {stage: load(f"extended-clock-{stage}-results.json", runs)["files"]
                for stage in ("development", "holdout")} if include_extended else {}
    return {
        "method": "Select the smallest of prior TXL and all byte-exact experimental archives per input. "
                  "LogPrism counts are paper-implied, not independently measured archives.",
        "development": comparisons(load("conversation-development-results.json", runs)["files"], development,
                                   estimates, extended.get("development")),
        "holdout": comparisons(load("conversation-holdout-results.json", runs)["files"], holdout,
                               extended=extended.get("holdout")),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=Path, default=REPORTS)
    parser.add_argument("--extended", action="store_true", help="include the second-stage extended clock trials")
    parser.add_argument("--json", type=Path, help="write the comparison to a new file")
    args = parser.parse_args()
    text = json.dumps(summarize(args.runs, args.extended), indent=2)
    if args.json:
        with args.json.open("x", encoding="utf-8") as output:
            output.write(text + "\n")
    else:
        print(text)


if __name__ == "__main__":
    main()
