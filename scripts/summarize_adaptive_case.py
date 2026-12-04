#!/usr/bin/env python3
"""Recompute frozen case-study tables. No solver, optimizer, runtime or raw-run access."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, cast

ROUND = "20261126T010519Z-2w-seed0"
DEFAULT_DATA = Path(__file__).resolve().parents[1] / "results/adaptive-case-study" / ROUND
POLICIES = ("bo_async", "sobol_fixed")


def read_json(path: Path) -> dict[str, Any]:
    value = cast(object, json.loads(path.read_text(encoding="utf-8")))
    if not isinstance(value, dict):
        raise ValueError(f"Expected an object: {path.name}")
    return cast(dict[str, Any], value)


def load(data: Path) -> tuple[dict[str, Any], dict[str, list[dict[str, Any]]]]:
    manifest = read_json(data / "manifest.json")
    if manifest.get("schema_version") != 1 or manifest.get("label") != "OPENEMS_PRELIMINARY":
        raise ValueError("Unsupported case-study manifest")
    if manifest.get("physically_validated") is not False:
        raise ValueError("This export must remain physically_validated=false")
    hashes = cast(dict[str, str], manifest["files_sha256"])
    required = {"evaluations.csv", "pool.json", "bo-config.json", "sobol-config.json"}
    if not required.issubset(hashes):
        raise ValueError("Manifest does not bind required files")
    for name, expected in hashes.items():
        if Path(name).name != name:
            raise ValueError("Export names must be local filenames")
        if hashlib.sha256((data / name).read_bytes()).hexdigest() != expected:
            raise ValueError(f"Export digest mismatch: {name}")
    pool = read_json(data / "pool.json")
    candidates = {str(c["candidate_id"]): c["parameters"] for c in pool["candidates"]}
    configs = {
        "bo_async": read_json(data / "bo-config.json"),
        "sobol_fixed": read_json(data / "sobol-config.json"),
    }
    ignored = {"campaign_id", "policy"}
    compared = [{k: v for k, v in cfg.items() if k not in ignored}
                for cfg in configs.values()]
    if compared[0] != compared[1]:
        raise ValueError("Paired experiment settings differ")
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    with (data / "evaluations.csv").open(newline="", encoding="utf-8") as stream:
        for item in csv.DictReader(stream):
            policy = item["policy"]
            if policy not in POLICIES:
                raise ValueError("Unexpected policy")
            row: dict[str, Any] = dict(item)
            row["issued_number"] = int(item["issued_number"])
            if int(item["seed"]) != manifest["seed"]:
                raise ValueError("Seed mismatch")
            coords = [float(item[name]) for name in pool["names"]]
            if coords != candidates.get(item["candidate_id"]):
                raise ValueError("Candidate coordinates differ from frozen pool")
            if item["status"] == "accept":
                value = float(item["objective"])
                if not math.isfinite(value) or value <= 0:
                    raise ValueError("Invalid accepted score")
                row["objective"] = value
            elif item["status"] == "failure" and item["objective"] == "":
                row["objective"] = None
            else:
                raise ValueError("Invalid result classification")
            grouped[policy].append(row)
    if set(grouped) != set(POLICIES):
        raise ValueError("Missing policy")
    for policy, rows in grouped.items():
        rows.sort(key=lambda r: int(r["issued_number"]))
        cfg = configs[policy]
        if [r["issued_number"] for r in rows] != list(range(1, cfg["budget"] + 1)):
            raise ValueError("Duplicate or incomplete issued sequence")
        if len({r["request_id"] for r in rows}) != len(rows):
            raise ValueError("Duplicate request")
        if len({r["candidate_id"] for r in rows}) != len(rows):
            raise ValueError("Repeated candidate")
        warmup = rows[:cfg["warmup"]]
        if [r["candidate_id"] for r in warmup] != pool["warmup_ids"]:
            raise ValueError("Warmup list differs")
        if any(r["selection_reason"] != "shared_warmup" for r in warmup):
            raise ValueError("Warmup classification differs")
    return manifest, dict(grouped)


def summarize(
    manifest: dict[str, Any], grouped: dict[str, list[dict[str, Any]]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    summaries: list[dict[str, Any]] = []
    progress: list[dict[str, Any]] = []
    for policy in POLICIES:
        rows = grouped[policy]
        accepted = [r for r in rows if r["status"] == "accept"]
        if not accepted:
            raise ValueError(f"No accepted observation: {policy}")
        best = max(accepted, key=lambda r: float(r["objective"]))
        summaries.append({
            "policy": policy, "seed": manifest["seed"], "attempts": len(rows),
            "accepted": len(accepted), "failed": len(rows) - len(accepted), "pending": 0,
            "best_objective": best["objective"], "best_request": best["request_id"],
            "best_issued_number": best["issued_number"],
            "rail_width_mm": float(best["rail_width_mm"]),
            "slot_gap_mm": float(best["slot_gap_mm"]),
            "elapsed_seconds": manifest["runs"][policy]["elapsed_seconds"],
        })
        current: float | None = None
        for row in rows:
            if row["objective"] is not None:
                current = (
                    max(current, row["objective"]) if current is not None else row["objective"]
                )
            progress.append({
                "policy": policy, "issued_number": row["issued_number"],
                "status": row["status"], "best_so_far": current,
            })
    return summaries, progress


def write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=DEFAULT_DATA)
    parser.add_argument("--out", type=Path, required=True, help="New output directory")
    args = parser.parse_args()
    try:
        if args.out.exists():
            raise FileExistsError("Output already exists; choose a new directory")
        manifest, grouped = load(args.data)
        summaries, progress = summarize(manifest, grouped)
        gain = (summaries[0]["best_objective"] / summaries[1]["best_objective"] - 1) * 100
        result = {
            "label": "OPENEMS_PRELIMINARY", "physically_validated": False,
            "regeneration_solver_calls": 0, "regeneration_gp_fits": 0,
            "scope": "One paired seed; failures count toward attempted budgets",
            "observed_bo_score_difference_percent": gain, "policies": summaries,
            "verification": "Export hashes/structure only; raw solver evidence not revalidated",
        }
        args.out.mkdir(parents=True)
        (args.out / "summary.json").write_text(json.dumps(result, indent=2) + "\n")
        write_csv(args.out / "summary.csv", summaries)
        write_csv(args.out / "best-vs-attempt.csv", progress)
        lines = [
            "# Frozen real two-worker case study",
            "",
            "OPENEMS_PRELIMINARY; physically_validated=false. One paired seed.",
            "",
            "| Policy | Attempts | Accepted | Failed | Best score |",
            "| --- | ---: | ---: | ---: | ---: |",
        ]
        for row in summaries:
            lines.append(
                f"| {row['policy']} | {row['attempts']} | {row['accepted']} | "
                f"{row['failed']} | {row['best_objective']:.6f} |"
            )
        lines.extend([
            "", f"Observed BO best-score difference vs Sobol: {gain:.4f}%.", "",
            "This is not statistical significance, a global optimum, fewer required evaluations",
            "or a clean wall-clock speedup. Actual failures and initial accepted data differ.",
            "Random was not run. Host timings include uncontrolled activity.",
            "Warmup parameter lists match; success of every warmup does not.",
            "Regeneration checks the compact export, not raw field integrations.",
            "See the published full report for failure, ROI and platform limitations.", "",
        ])
        (args.out / "report.md").write_text("\n".join(lines), encoding="utf-8")
        print(json.dumps(result, indent=2))
        print(f"REPORT={args.out / 'report.md'}")
        return 0
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"Case-study report failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

