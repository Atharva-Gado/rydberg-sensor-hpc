"""Merge one-row job results into a sweep table.

The original parts folder still works:

    python scripts/collect.py

A prepared run directory is checked against its design list. Missing,
duplicate, and failed jobs are recorded, and whatever rows exist are kept.

    python scripts/collect.py --run runs/hfss-c1

``--run`` exits 2 when the design list is not fully satisfied.
"""

import argparse
import csv
import sys
from pathlib import Path

from run_one import COLUMNS, ROOT
from workflow import WorkflowError, collect_run


def read_parts(folder: Path) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for path in sorted(folder.glob("*.csv")):
        with path.open(newline="", encoding="utf-8") as handle:
            reader = csv.DictReader(handle)
            if reader.fieldnames != COLUMNS:
                raise ValueError(f"{path}: unexpected columns {reader.fieldnames}")
            for record in reader:
                rows.append({column: record[column] for column in COLUMNS})
    return rows


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--run",
        type=Path,
        help="prepared run directory to check and merge",
    )
    parser.add_argument(
        "--parts",
        type=Path,
        help="folder of one-row result files (default: results/parts)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="where to write the merged table (default: results/sweep.csv)",
    )
    namespace = parser.parse_args(arguments)
    run_dir = namespace.run
    parts = namespace.parts
    output = namespace.output
    if run_dir is not None:
        if parts is not None or output is not None:
            print("error: use either --run or --parts/--output", file=sys.stderr)
            return 1
        if not isinstance(run_dir, Path):
            print("error: invalid arguments", file=sys.stderr)
            return 1
        try:
            assessment = collect_run(run_dir)
        except (WorkflowError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        sweep = run_dir / "sweep.csv"
        print(f"wrote {len(assessment.rows)} rows to {sweep}")
        print(f"data_label={assessment.manifest.data_label}")
        if assessment.complete:
            print(f"complete: all {assessment.n_expected} jobs succeeded")
            return 0
        print("incomplete: " + "; ".join(assessment.reasons), file=sys.stderr)
        return 2

    parts_dir = parts if isinstance(parts, Path) else ROOT / "results" / "parts"
    output_path = output if isinstance(output, Path) else ROOT / "results" / "sweep.csv"
    try:
        rows = read_parts(parts_dir)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if not rows:
        print(f"error: no result files in {parts_dir}", file=sys.stderr)
        return 1
    rows.sort(key=lambda row: float(row["slot_width_mm"]))
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    failed = [row["slot_width_mm"] for row in rows if row["status"] == "ERROR"]
    print(f"wrote {len(rows)} rows to {output_path}")
    if failed:
        print(f"ERROR rows for slot widths: {', '.join(failed)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
