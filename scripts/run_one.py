"""One vapor-cell design in, one result row out.

``fake`` mode uses placeholder fields so the workflow can be checked without
a solver. Those rows are marked FAKE. ``--mode hfss`` and ``--config`` are
rejected and do not write a result.

Examples:
    python scripts/run_one.py 0.5
    python scripts/run_one.py --list simulations/slot_widths.csv
"""

import argparse
import csv
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TypedDict

ROOT = Path(__file__).resolve().parent.parent

TOTAL_WIDTH_MM = 10.0
MODES = ("fake", "hfss")
HFSS_REMOVED = (
    "HFSS support has been removed. This command did not create a run directory "
    "and did not submit a job. It will not fall back to fake."
)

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
    """Placeholder fields. Narrower slots get a slightly larger mean field.

    These numbers are not a physics result.
    """
    mean_e = 3.0 + (0.5 - slot_width_mm) * 1.5
    max_e = mean_e * 2.1
    return mean_e, max_e


def data_label_for(mode: str) -> str:
    """Label stored beside every batch output. FAKE is only the placeholder mode."""
    if mode == "fake":
        return "FAKE"
    raise ValueError(HFSS_REMOVED)


def run_one(
    slot_width_mm: float,
    *,
    mode: str = "fake",
    config: Path | None = None,
    work_dir: Path | None = None,
) -> ResultRow:
    """Return one result row for a single slot width."""
    if mode not in MODES:
        return failed_row(slot_width_mm, f"unknown mode {mode!r}")
    if not (0 < slot_width_mm < TOTAL_WIDTH_MM):
        return failed_row(
            slot_width_mm,
            f"slot width must be between 0 and {TOTAL_WIDTH_MM:g} mm",
        )
    if mode != "fake" or config is not None:
        return failed_row(slot_width_mm, HFSS_REMOVED)
    del work_dir
    mean_e, max_e = fake_fields(slot_width_mm)
    return success_row(slot_width_mm, mean_e, max_e, "FAKE")


def failed_row(slot_width_mm: float, message: str) -> ResultRow:
    """An ERROR row. Field columns stay empty so they cannot be read as a result."""
    row = empty_row(slot_width_mm)
    if 0 < slot_width_mm < TOTAL_WIDTH_MM:
        row["rail_width_mm"] = round(rail_width_mm(slot_width_mm), 6)
    row["error"] = message
    return row


def success_row(
    slot_width_mm: float,
    mean_e: float,
    max_e: float,
    status: str,
) -> ResultRow:
    row = empty_row(slot_width_mm)
    row["rail_width_mm"] = round(rail_width_mm(slot_width_mm), 6)
    row["mean_E_V_per_m"] = round(mean_e, 6)
    row["max_E_V_per_m"] = round(max_e, 6)
    row["max_over_mean"] = round(max_e / mean_e, 6)
    row["status"] = status
    row["error"] = ""
    return row


def empty_row(slot_width_mm: float) -> ResultRow:
    return {
        "slot_width_mm": slot_width_mm,
        "rail_width_mm": "",
        "mean_E_V_per_m": "",
        "max_E_V_per_m": "",
        "max_over_mean": "",
        "status": "ERROR",
        "error": "",
    }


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


def write_rows(path: Path, rows: Sequence[Mapping[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)


def format_row(row: ResultRow) -> str:
    detail = f" | {row['error']}" if row["error"] else ""
    return (
        f"slot {row['slot_width_mm']} mm | "
        f"rails {row['rail_width_mm']} mm | "
        f"mean |E| {row['mean_E_V_per_m']} | "
        f"max |E| {row['max_E_V_per_m']} | "
        f"max/mean {row['max_over_mean']} | "
        f"{row['status']}{detail}"
    )


def print_row(row: ResultRow) -> None:
    print(format_row(row))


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
        help="where to write the result table (default with fake --list: results/fake_sweep.csv)",
    )
    parser.add_argument(
        "--mode",
        choices=MODES,
        default="fake",
        help="fake writes placeholder FAKE rows; hfss is rejected",
    )
    parser.add_argument(
        "--config",
        type=Path,
        help="Removed. Passing this flag is rejected.",
    )
    namespace = parser.parse_args(arguments)
    slot_width = namespace.slot_width_mm
    design_list = namespace.list
    output = namespace.output
    mode = namespace.mode
    config = namespace.config
    if not isinstance(mode, str):
        print("error: invalid arguments", file=sys.stderr)
        return 1
    if design_list is not None and slot_width is not None:
        parser.error("give a slot width or --list, not both")
    if mode == "hfss" or config is not None:
        print(f"error: {HFSS_REMOVED}", file=sys.stderr)
        return 1
    if output is not None and not isinstance(output, Path):
        print("error: invalid arguments", file=sys.stderr)
        return 1

    if design_list is not None:
        if not isinstance(design_list, Path):
            print("error: invalid arguments", file=sys.stderr)
            return 1
        target = output or ROOT / "results" / "fake_sweep.csv"
        rows = [run_one(width, mode=mode, config=config) for width in read_slot_widths(design_list)]
        write_rows(target, rows)
        for row in rows:
            print_row(row)
        print(f"wrote {len(rows)} rows to {target}")
        failed = [row for row in rows if row["status"] == "ERROR"]
        if failed:
            print(f"error: {len(failed)} row(s) failed", file=sys.stderr)
            return 1
        return 0

    if not isinstance(slot_width, float):
        parser.error("give a slot width, or pass --list")

    row = run_one(slot_width, mode=mode, config=config)
    print_row(row)
    if output is not None:
        write_rows(output, [row])
    if row["status"] == "ERROR":
        print(f"error: {row['error']}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
