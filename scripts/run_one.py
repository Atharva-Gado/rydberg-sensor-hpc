"""One vapor-cell design in, one result row out.

The electric-field numbers are placeholders. They exist so the list of
designs can be exercised on a machine that does not have ANSYS HFSS.
Replace `fake_fields` with a real HFSS call when that machine is available.

Example:
    python scripts/run_one.py 0.5
    python scripts/run_one.py --list simulations/slot_widths.csv
"""

import argparse
import csv
import sys
from pathlib import Path
from typing import TypedDict

ROOT = Path(__file__).resolve().parent.parent

TOTAL_WIDTH_MM = 10.0

COLUMNS = [
    "slot_width_mm",
    "rail_width_mm",
    "mean_E_V_per_m",
    "max_E_V_per_m",
    "max_over_mean",
    "status",
    "error",
]


class ResultRow(TypedDict):
    slot_width_mm: float
    rail_width_mm: float | str
    mean_E_V_per_m: float | str
    max_E_V_per_m: float | str
    max_over_mean: float | str
    status: str
    error: str


def rail_width_mm(slot_width_mm: float) -> float:
    """Silicon left on each side after the slot is cut from a 10 mm device."""
    return (TOTAL_WIDTH_MM - slot_width_mm) / 2.0


def fake_fields(slot_width_mm: float) -> tuple[float, float]:
    """Stand-in for HFSS. Narrower slots get a slightly larger mean field.

    These numbers are not a physics result.
    """
    mean_e = 3.0 + (0.5 - slot_width_mm) * 1.5
    max_e = mean_e * 2.1
    return mean_e, max_e


def run_one(slot_width_mm: float) -> ResultRow:
    """Return one result row for a single slot width."""
    row: ResultRow = {
        "slot_width_mm": slot_width_mm,
        "rail_width_mm": "",
        "mean_E_V_per_m": "",
        "max_E_V_per_m": "",
        "max_over_mean": "",
        "status": "ERROR",
        "error": "",
    }

    if not (0 < slot_width_mm < TOTAL_WIDTH_MM):
        row["error"] = f"slot width must be between 0 and {TOTAL_WIDTH_MM:g} mm"
        return row

    mean_e, max_e = fake_fields(slot_width_mm)
    row["rail_width_mm"] = round(rail_width_mm(slot_width_mm), 6)
    row["mean_E_V_per_m"] = round(mean_e, 6)
    row["max_E_V_per_m"] = round(max_e, 6)
    row["max_over_mean"] = round(max_e / mean_e, 6)
    row["status"] = "FAKE"
    return row


def read_slot_widths(path: Path) -> list[float]:
    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        fieldnames = reader.fieldnames
        if fieldnames is None or "slot_width_mm" not in fieldnames:
            raise ValueError(f"{path} needs a slot_width_mm column")
        widths: list[float] = []
        for line_number, record in enumerate(reader, start=2):
            raw = record.get("slot_width_mm")
            if not isinstance(raw, str):
                raise ValueError(f"{path}:{line_number}: missing slot_width_mm")
            text = raw.strip()
            if text == "":
                continue
            try:
                widths.append(float(text))
            except ValueError as exc:
                raise ValueError(f"{path}:{line_number}: {text!r} is not a number") from exc
    if not widths:
        raise ValueError(f"{path} has no slot widths")
    return widths


def write_rows(path: Path, rows: list[ResultRow]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)


def print_row(row: ResultRow) -> None:
    detail = f" | {row['error']}" if row["error"] else ""
    print(
        f"slot {row['slot_width_mm']} mm | "
        f"rails {row['rail_width_mm']} mm | "
        f"mean |E| {row['mean_E_V_per_m']} | "
        f"max |E| {row['max_E_V_per_m']} | "
        f"max/mean {row['max_over_mean']} | "
        f"{row['status']}{detail}"
    )


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "slot_width_mm",
        nargs="?",
        type=float,
        help="one slot width, in millimeters",
    )
    parser.add_argument(
        "--list",
        type=Path,
        help="CSV of slot widths to run one at a time",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="where to write the result table (default with --list: results/fake_sweep.csv)",
    )
    namespace = parser.parse_args(arguments)
    slot_width = namespace.slot_width_mm
    design_list = namespace.list
    output = namespace.output
    if output is not None and not isinstance(output, Path):
        print("error: invalid arguments", file=sys.stderr)
        return 1

    if design_list is not None:
        if not isinstance(design_list, Path):
            print("error: invalid arguments", file=sys.stderr)
            return 1
        target = output or ROOT / "results" / "fake_sweep.csv"
        rows = [run_one(width) for width in read_slot_widths(design_list)]
        write_rows(target, rows)
        for row in rows:
            print_row(row)
        print(f"wrote {len(rows)} rows to {target}")
        return 0

    if not isinstance(slot_width, float):
        parser.error("give a slot width, or pass --list")

    row = run_one(slot_width)
    print_row(row)
    if output is not None:
        write_rows(output, [row])
    return 1 if row["status"] == "ERROR" else 0


if __name__ == "__main__":
    sys.exit(main())
