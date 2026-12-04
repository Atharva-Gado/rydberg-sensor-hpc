#!/usr/bin/env python3
"""Short Docker fixture. It does not load Octave or openEMS.

The score is an injected number. A release file can hold one container while
the scheduler fits the others. The wait is bounded.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import cast


def main() -> int:
    if len(sys.argv) < 3:
        print("usage: docker_fixture_eval.py INPUT OUTPUT", file=sys.stderr)
        return 2
    raw_source = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    if not isinstance(raw_source, dict):
        print("fixture input is not an object", file=sys.stderr)
        return 1
    source = cast(dict[str, object], raw_source)
    output = Path(sys.argv[2])
    control_path = output.parent / "fixture_control.json"
    control: dict[str, object] = {}
    if control_path.is_file():
        loaded = json.loads(control_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            control = cast(dict[str, object], loaded)
    wait_for = control.get("wait_for")
    limit = control.get("max_wait", 0)
    if (
        isinstance(wait_for, str)
        and isinstance(limit, (int, float))
        and not isinstance(limit, bool)
    ):
        deadline = time.time() + float(limit)
        while not Path(wait_for).exists() and time.time() < deadline:
            time.sleep(0.05)
    value = control.get("value", 1.0)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not float(value) > 0:
        print("fixture value is not a positive number", file=sys.stderr)
        return 1
    threads = 1
    numerics = source.get("numerics")
    if isinstance(numerics, dict):
        numeric_map = cast(dict[str, object], numerics)
        observed = numeric_map.get("threads")
        if type(observed) is int:
            threads = observed
    output.mkdir(parents=True)
    for mode in ("reference", "silicon"):
        case = output / mode
        case.mkdir()
        (case / "E_slot.h5").write_bytes(b"INJECTED fixture field\n")
        (case / "solver.log").write_text(
            "INJECTED Docker fixture\nsolver_ran=false\nopenEMS was not started\n",
            encoding="utf-8",
        )
    score = float(value)
    metrics = {"mean_field_enhancement": score}
    (output / "metrics.json").write_text(
        json.dumps({"metrics": metrics}, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    result = {
        "cases": {
            mode: {
                "logged_stopping_check_passed": True,
                "solver_exit_code": 0,
                "threads": threads,
            }
            for mode in ("reference", "silicon")
        },
        "evaluation_wall_seconds": None,
        "input": source,
        "label": "INJECTED",
        "metrics": metrics,
        "objective": {
            "direction": "maximize",
            "name": "mean_field_enhancement",
            "units": "dimensionless",
            "value": score,
        },
        "optimization_ready": False,
        "schema_version": 1,
        "solver_ran": False,
        "status": "completed_preliminary",
    }
    (output / "result.json").write_text(
        json.dumps(result, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print("INJECTED Docker fixture solver_ran=false", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
