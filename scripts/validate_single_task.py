"""Run a negative smoke test and a full baseline against the committed example."""

import argparse
import datetime
import json
import math
import subprocess
import sys
from pathlib import Path

from evaluate_slot import octave_string


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--threads", type=int, default=2)
    args = parser.parse_args()
    if args.threads < 1:
        parser.error("Threads must be positive.")
    project = Path(__file__).resolve().parents[1]
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    campaign = project / "runs" / f"single-task-{stamp}"
    campaign.mkdir(parents=True, exist_ok=False)
    status = {"status": "running", "stage": "smoke", "directory": str(campaign)}
    status_path = campaign / "validation.json"
    write_json(status_path, status)
    print(f"Validation directory: {campaign}", flush=True)
    baseline_config = project / "configs/slot_baseline.json"
    config = json.loads(baseline_config.read_text())
    expected = json.loads((project / "examples/evaluator_baseline_result.json").read_text())
    if config != expected["input"]:
        raise RuntimeError("Repository baseline input differs from the committed reference input.")
    config["numerics"]["threads"] = args.threads
    write_json(campaign / "baseline-input.json", config)
    smoke_config = json.loads(json.dumps(config))
    smoke_config["numerics"]["max_timesteps"] = 20
    write_json(campaign / "smoke-input.json", smoke_config)
    evaluator = project / "scripts/evaluate_slot.py"

    def evaluate(input_path, output_path, label):
        with (campaign / f"{label}.log").open("x") as log:
            completed = subprocess.run([
                "/usr/bin/time", "-v", "-o", str(campaign / f"{label}-resources.txt"),
                sys.executable, str(evaluator), str(input_path), str(output_path),
                "--execution-mode", "local", "--reference-timeout", "1800",
                "--silicon-timeout", "7200",
            ], stdout=log, stderr=subprocess.STDOUT, cwd=project)
        return completed.returncode, json.loads((output_path / "result.json").read_text())

    try:
        code, smoke = evaluate(campaign / "smoke-input.json", campaign / "smoke", "smoke")
        execution = json.loads((campaign / "smoke/reference/execution.json").read_text())
        if not (code != 0 and smoke["status"] == "failed"
                and smoke["objective"]["value"] is None
                and smoke.get("failed_stage") == "reference_stopping_check"
                and execution["solver_exit_code"] == 0):
            raise RuntimeError("Negative smoke test did not reject an incomplete solve as expected.")
        status["smoke_passed"] = True
        # Exercise the compiled HDF5 reader before spending time on a full solve.
        expression = (
            f"addpath({octave_string(project / 'scripts')}); load_openems; "
            f"[field, grid] = ReadHDF5Dump({octave_string(campaign / 'smoke/reference/E_slot.h5')}); "
            "assert(numel(field.FD.frequency) == 1); "
            "assert(all(isfinite(field.FD.values{1}(:))));"
        )
        with (campaign / "smoke-hdf5.log").open("x") as log:
            subprocess.run(["octave", "--no-gui", "--quiet", "--eval", expression],
                           stdout=log, stderr=subprocess.STDOUT, check=True, cwd=project)
        status["smoke_hdf5_read_passed"] = True
        status["stage"] = "baseline"
        write_json(status_path, status)
        print("Smoke passed; starting complete baseline.", flush=True)
        code, result = evaluate(campaign / "baseline-input.json", campaign / "baseline", "baseline")
        if code != 0 or result["status"] != "completed_preliminary":
            raise RuntimeError(f"Baseline failed: {result.get('error', result['status'])}")
        if result["input"] != config:
            raise RuntimeError("Baseline result input differs from the requested input.")
        if not all(result["cases"][mode]["logged_stopping_check_passed"]
                   for mode in ("reference", "silicon")):
            raise RuntimeError("Solver stopping checks did not both pass.")
        actual = result["objective"]["value"]
        reference = expected["objective"]["value"]
        relative_difference = abs(actual - reference) / abs(reference)
        status.update(
            objective=actual, reference_objective=reference,
            relative_difference=relative_difference, relative_tolerance=1e-4,
            evaluation_wall_seconds=result["evaluation_wall_seconds"],
            threads=args.threads,
            reference_threads=expected["input"]["numerics"]["threads"],
            physical_validation_complete=False,
        )
        if not math.isfinite(actual) or relative_difference > 1e-4:
            raise RuntimeError("Baseline objective differs by more than 0.01% from the committed example.")
        status.update(status="passed", stage="complete")
        write_json(status_path, status)
        print(json.dumps(status, indent=2), flush=True)
        return 0
    except Exception as error:
        status.update(status="failed", error=str(error))
        write_json(status_path, status)
        raise


if __name__ == "__main__":
    raise SystemExit(main())
