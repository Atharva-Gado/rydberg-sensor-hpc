"""Merge the one-row result files written by the Slurm array into one table.

Example:
    python scripts/collect.py
"""

import argparse
import csv
import sys
from pathlib import Path

from run_one import COLUMNS, ROOT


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
        "--parts",
        type=Path,
        default=ROOT / "results" / "parts",
        help="folder of one-row result files",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "results" / "sweep.csv",
        help="where to write the merged table",
    )
    namespace = parser.parse_args(arguments)
    parts = namespace.parts
    output = namespace.output
    if not isinstance(parts, Path) or not isinstance(output, Path):
        print("error: invalid arguments", file=sys.stderr)
        return 1

    rows = read_parts(parts)
    if not rows:
        print(f"error: no result files in {parts}", file=sys.stderr)
        return 1
    rows.sort(key=lambda row: float(row["slot_width_mm"]))

    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)

    failed = [row["slot_width_mm"] for row in rows if row["status"] == "ERROR"]
    print(f"wrote {len(rows)} rows to {output}")
    if failed:
        print(f"ERROR rows for slot widths: {', '.join(failed)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
