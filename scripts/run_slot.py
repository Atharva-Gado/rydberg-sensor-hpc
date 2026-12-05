import argparse
import json
import subprocess
import time
from pathlib import Path

from execution_resources import validate_resources


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("case_dir")
    parser.add_argument("--threads", type=int, required=True)
    parser.add_argument("--timeout-seconds", type=int, required=True)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--execution-mode", choices=("slurm", "local"), default="slurm")
    parser.add_argument("--cpu-budget", type=int)
    args = parser.parse_args()

    if args.threads < 1 or args.timeout_seconds < 1:
        parser.error("Threads and timeout must be positive.")
    if args.cpu_budget is not None and args.cpu_budget < 1:
        parser.error("CPU budget must be a positive integer.")

    case_dir = Path(args.case_dir).resolve()
    if not (case_dir / "slot.xml").is_file():
        parser.error("Case directory must contain slot.xml.")

    command = [
        "openEMS",
        "slot.xml",
        f"--numThreads={args.threads}",
    ]

    print("Case:", case_dir, flush=True)
    print("Command:", " ".join(command), flush=True)
    print("Timeout:", args.timeout_seconds, "seconds", flush=True)

    if args.dry_run:
        print("DRY RUN: no solver launched and no files changed.")
        return

    try:
        validate_resources(args.execution_mode, args.threads, args.cpu_budget)
    except ValueError as error:
        parser.error(str(error))

    # Protect previous results and avoid simultaneous runs in this directory.
    marker = case_dir / "runner_started.json"
    if any((case_dir / name).exists() for name in
           ("solver.log", "E_slot.h5", "execution.json", "run_status.txt")):
        parser.error("Existing solver output found; use a fresh case.")

    with marker.open("x") as stream:
        json.dump({"command": command, "threads": args.threads}, stream)

    result = {
        "status": "running",
        "solver_exit_code": None,
        "solver_wall_seconds": None,
        "threads": args.threads,
        "execution_mode": args.execution_mode,
        "convergence_checked": False,
        "optimization_ready": False,
    }

    started = time.monotonic()
    try:
        with (case_dir / "solver.log").open("x") as log:
            completed = subprocess.run(
                command,
                cwd=case_dir,
                stdout=log,
                stderr=subprocess.STDOUT,
                timeout=args.timeout_seconds,
                check=False,
            )

        result["solver_exit_code"] = completed.returncode
        if completed.returncode != 0:
            result["status"] = "solver_failed"
        elif not (case_dir / "E_slot.h5").is_file():
            result["status"] = "missing_field_output"
        else:
            result["status"] = "completed_unchecked"

    except subprocess.TimeoutExpired:
        result["status"] = "timeout"
    except OSError as error:
        result["status"] = "launch_failed"
        result["error"] = str(error)
    finally:
        result["solver_wall_seconds"] = time.monotonic() - started
        with (case_dir / "execution.json").open("x") as stream:
            json.dump(result, stream, indent=2, allow_nan=False)
            stream.write("\n")

    print(json.dumps(result, indent=2))
    if result["status"] != "completed_unchecked":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
