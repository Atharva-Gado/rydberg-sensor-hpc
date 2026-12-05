import argparse
import json
import math
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from execution_resources import validate_resources


def octave_string(value):
    return "'" + str(value).replace("'", "''") + "'"


def run_command(command):
    print("\nRunning:", " ".join(map(str, command)), flush=True)
    subprocess.run(command, check=True)


def check_solver(case_dir, numerics):
    with (case_dir / "execution.json").open() as stream:
        execution = json.load(stream)

    if execution["solver_exit_code"] != 0:
        raise RuntimeError(f"{case_dir.name}: solver did not exit successfully.")

    if execution["status"] != "completed_unchecked":
        raise RuntimeError(f"{case_dir.name}: {execution['status']}")

    field_file = case_dir / "E_slot.h5"
    if not field_file.is_file() or field_file.stat().st_size == 0:
        raise RuntimeError(f"{case_dir.name}: missing or empty field file.")

    log = (case_dir / "solver.log").read_text(errors="replace")

    completed = re.findall(
        r"Time for\s+(\d+)\s+iterations", log
    )
    energy = re.findall(
        r"Timestep:\s*(\d+)[^\n]*Energy:[^\n]*"
        r"\(\s*([-+]?\d+(?:\.\d+)?)\s*dB\s*\)",
        log,
    )

    if not completed or not energy:
        raise RuntimeError(
            f"{case_dir.name}: cannot verify solver completion/energy."
        )

    final_steps = int(completed[-1])
    energy_step = int(energy[-1][0])
    final_db = float(energy[-1][1])
    target_db = 10.0 * math.log10(numerics["end_criteria"])

    # Be conservative: a normal exit alone is not sufficient.
    if final_steps >= numerics["max_timesteps"]:
        raise RuntimeError(
            f"{case_dir.name}: reached the maximum timestep budget."
        )

    if energy_step != final_steps:
        raise RuntimeError(
            f"{case_dir.name}: final energy sample is not at the final step."
        )

    if not math.isfinite(final_db) or final_db > target_db:
        raise RuntimeError(
            f"{case_dir.name}: final energy {final_db} dB "
            f"does not meet {target_db:.3f} dB."
        )

    return {
        "solver_exit_code": execution["solver_exit_code"],
        "solver_wall_seconds": execution["solver_wall_seconds"],
        "threads": execution["threads"],
        "final_timesteps": final_steps,
        "final_logged_energy_db": final_db,
        "requested_energy_db": target_db,
        "logged_stopping_check_passed": True,
    }


def main():
    parser = argparse.ArgumentParser(
        description="Evaluate one paired openEMS silicon-slot design."
    )
    parser.add_argument("config")
    parser.add_argument("output_dir")
    parser.add_argument("--reference-timeout", type=int, default=900)
    parser.add_argument("--silicon-timeout", type=int, default=3600)
    parser.add_argument("--execution-mode", choices=("slurm", "local"), default="slurm")
    parser.add_argument("--cpu-budget", type=int)
    args = parser.parse_args()

    config_path = Path(args.config).resolve()
    output_dir = Path(args.output_dir).resolve()
    scripts = Path(__file__).resolve().parent

    if output_dir.exists():
        parser.error("Output directory already exists. Choose a fresh name.")

    if min(args.reference_timeout, args.silicon_timeout) < 1:
        parser.error("Timeouts must be positive.")
    if args.cpu_budget is not None and args.cpu_budget < 1:
        parser.error("CPU budget must be a positive integer.")

    with config_path.open() as stream:
        config = json.load(stream)

    numerics = config["numerics"]
    threads = numerics["threads"]
    try:
        validate_resources(args.execution_mode, threads, args.cpu_budget)
    except ValueError as error:
        parser.error(str(error))

    # Preparation validates the configuration and refuses existing directories.
    run_command([
        sys.executable,
        str(scripts / "prepare_slot.py"),
        str(config_path),
        str(output_dir),
    ])

    result = {
        "schema_version": 1,
        "status": "running",
        "optimization_ready": False,
        "objective": {
            "name": "mean_field_enhancement",
            "direction": "maximize",
            "units": "dimensionless",
            "value": None,
        },
        "input": config,
        "cases": {},
        "slurm_job_id": os.environ.get("SLURM_JOB_ID"),
        "execution_mode": args.execution_mode,
        "notes": (
            "Preliminary model. Logged energy decay is checked, "
            "but mesh, boundary and time-window sensitivity "
            "remain unverified. No absolute V/m calibration."
        ),
    }

    started = time.monotonic()
    stage = "model_generation"
    failed = False

    try:
        expression = (
            f"addpath({octave_string(scripts)}); "
            f"build_slot({octave_string(output_dir)});"
        )
        run_command([
            "octave", "--no-gui", "--quiet", "--eval", expression
        ])

        cases = (
            ("reference", args.reference_timeout),
            ("silicon", args.silicon_timeout),
        )

        for mode, timeout in cases:
            stage = f"{mode}_solve"
            case_dir = output_dir / mode

            stage_command = [
                sys.executable,
                str(scripts / "run_slot.py"),
                str(case_dir),
                "--threads", str(threads),
                "--timeout-seconds", str(timeout),
                "--execution-mode", args.execution_mode,
            ]
            if args.cpu_budget is not None:
                stage_command.extend(["--cpu-budget", str(args.cpu_budget)])
            run_command(stage_command)

            stage = f"{mode}_stopping_check"
            result["cases"][mode] = check_solver(case_dir, numerics)

        stage = "postprocessing"
        metrics_path = output_dir / "metrics.json"
        expression = (
            f"addpath({octave_string(scripts)}); "
            f"compare_slot("
            f"{octave_string(output_dir / 'reference')}, "
            f"{octave_string(output_dir / 'silicon')}, "
            f"{octave_string(metrics_path)});"
        )
        run_command([
            "octave", "--no-gui", "--quiet", "--eval", expression
        ])

        with metrics_path.open() as stream:
            metrics = json.load(stream)

        values = metrics["metrics"]
        for name, value in values.items():
            if not isinstance(value, (int, float)) or not math.isfinite(value):
                raise RuntimeError(f"Non-finite or invalid metric: {name}")

        enhancement = values["mean_field_enhancement"]
        if enhancement <= 0:
            raise RuntimeError("Mean enhancement must be positive.")

        result["metrics"] = values
        result["sampling"] = metrics["sampling"]
        result["frequency_hz"] = metrics["frequency_hz"]
        result["objective"]["value"] = enhancement
        result["status"] = "completed_preliminary"

    except Exception as error:
        failed = True
        result["status"] = "failed"
        result["failed_stage"] = stage
        result["error"] = str(error)
        result["objective"]["value"] = None

    finally:
        result["evaluation_wall_seconds"] = time.monotonic() - started
        result_path = output_dir / "result.json"
        with result_path.open("x") as stream:
            json.dump(result, stream, indent=2, allow_nan=False)
            stream.write("\n")

        print(json.dumps(result, indent=2, allow_nan=False), flush=True)
        print("\nResult:", result_path, flush=True)

    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
