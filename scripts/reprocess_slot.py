"""Recover a postprocessing failure from existing, rechecked solver outputs."""

import argparse
import hashlib
import json
import math
import time
from pathlib import Path

from evaluate_slot import check_solver, octave_string, run_command


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evaluation_dir")
    parser.add_argument("output_dir", help="New directory; original results are preserved.")
    args = parser.parse_args()
    source = Path(args.evaluation_dir).resolve()
    output = Path(args.output_dir).resolve()
    original_bytes = (source / "result.json").read_bytes()
    result = json.loads(original_bytes)
    config = json.loads((source / "input.json").read_text())
    if result.get("status") != "failed" or result.get("failed_stage") != "postprocessing":
        parser.error("Only a recorded postprocessing failure can be recovered.")
    if config != result["input"]:
        parser.error("Saved input differs from the original evaluation result.")
    output.mkdir(parents=True, exist_ok=False)
    started = time.monotonic()
    original_seconds = result["evaluation_wall_seconds"]
    result["recovery"] = {
        "source_directory": str(source),
        "source_result_sha256": hashlib.sha256(original_bytes).hexdigest(),
        "method": "postprocessing_only_with_solver_rechecks",
        "original_evaluation_wall_seconds": original_seconds,
    }
    failed = False
    try:
        for mode in ("reference", "silicon"):
            result["cases"][mode] = check_solver(source / mode, config["numerics"])
        scripts = Path(__file__).resolve().parent
        metrics_path = output / "metrics.json"
        expression = (
            f"addpath({octave_string(scripts)}); compare_slot("
            f"{octave_string(source / 'reference')}, "
            f"{octave_string(source / 'silicon')}, {octave_string(metrics_path)});"
        )
        run_command(["octave", "--no-gui", "--quiet", "--eval", expression])
        metrics = json.loads(metrics_path.read_text())
        values = metrics["metrics"]
        if any(type(value) not in (int, float) or not math.isfinite(value)
               for value in values.values()):
            raise RuntimeError("Invalid or non-finite field metrics.")
        if values["mean_field_enhancement"] <= 0:
            raise RuntimeError("Mean field enhancement must be positive.")
        result.update(status="completed_preliminary", metrics=values,
                      sampling=metrics["sampling"], frequency_hz=metrics["frequency_hz"])
        result["objective"]["value"] = values["mean_field_enhancement"]
        result.pop("failed_stage", None)
        result.pop("error", None)
    except Exception as error:
        failed = True
        result.update(status="failed", failed_stage="postprocessing_recovery", error=str(error))
        result["objective"]["value"] = None
    finally:
        seconds = time.monotonic() - started
        result["recovery"]["wall_seconds"] = seconds
        # Active execution time, excluding the intervening diagnosis/repair time.
        result["evaluation_wall_seconds"] = original_seconds + seconds
        (output / "result.json").write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
        print(json.dumps(result, indent=2), flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
