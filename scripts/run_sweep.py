"""Run a whole design list on this machine with a concurrency cap.

This is the Mac stand-in for the Slurm array. It writes the same run
directory that a cluster job writes. Placeholder mode is marked FAKE.

Examples:
    python scripts/run_sweep.py --mode fake --concurrency 1 --run-id mac-fake-c1
"""

import argparse
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from run_one import HFSS_REMOVED, ROOT
from workflow import WorkflowError, collect_run, prepare_run


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--mode", required=True, choices=["fake", "hfss"])
    parser.add_argument("--concurrency", required=True, type=int)
    parser.add_argument(
        "--list",
        type=Path,
        default=ROOT / "simulations" / "slot_widths.csv",
    )
    parser.add_argument("--config", type=Path)
    parser.add_argument("--runs-root", type=Path)
    namespace = parser.parse_args(arguments)
    run_id = namespace.run_id
    mode = namespace.mode
    concurrency = namespace.concurrency
    design_list = namespace.list
    config = namespace.config
    runs_root = namespace.runs_root
    if not isinstance(run_id, str) or not isinstance(mode, str):
        print("error: invalid arguments", file=sys.stderr)
        return 1
    if isinstance(concurrency, bool) or not isinstance(concurrency, int):
        print("error: invalid arguments", file=sys.stderr)
        return 1
    if not isinstance(design_list, Path):
        print("error: invalid arguments", file=sys.stderr)
        return 1
    if config is not None and not isinstance(config, Path):
        print("error: invalid arguments", file=sys.stderr)
        return 1
    if runs_root is not None and not isinstance(runs_root, Path):
        print("error: invalid arguments", file=sys.stderr)
        return 1
    if mode == "hfss" or config is not None:
        print(f"error: {HFSS_REMOVED}", file=sys.stderr)
        return 1

    try:
        run_dir = prepare_run(
            run_id=run_id,
            mode=mode,
            concurrency=concurrency,
            design_list=design_list,
            config=config,
            runs_root=runs_root,
        )
    except (WorkflowError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    from workflow import execute_task

    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        futures = [
            pool.submit(execute_task, run_dir, task_id) for task_id in range(1, _count(run_dir) + 1)
        ]
        outcomes = [future.result() for future in futures]
    for outcome in outcomes:
        print(outcome.message)

    try:
        assessment = collect_run(run_dir)
    except WorkflowError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(f"data_label={assessment.manifest.data_label}")
    print(f"run_dir={run_dir.resolve()}")
    print(f"mode={assessment.manifest.mode}")
    print(f"concurrency={assessment.manifest.concurrency}")
    print(f"tasks={assessment.n_expected}")
    print(f"complete={str(assessment.complete).lower()}")
    if assessment.reasons:
        print("incomplete: " + "; ".join(assessment.reasons), file=sys.stderr)
        return 2
    if any(outcome.return_code != 0 for outcome in outcomes):
        print("error: one or more jobs failed", file=sys.stderr)
        return 2
    return 0


def _count(run_dir: Path) -> int:
    from workflow import load_manifest

    return len(load_manifest(run_dir / "manifest.json").slot_widths_mm)


if __name__ == "__main__":
    sys.exit(main())
