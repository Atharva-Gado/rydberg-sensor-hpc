"""Create one run directory without starting the jobs.

The Slurm submit script uses this. A laptop batch uses scripts/run_sweep.py,
which calls the same preparation. Leave the cluster flags unset for a local
run. Pass them when the jobs will be submitted to a scheduler so the
manifest records the same identity the comparison uses.

Example:
    python scripts/prepare_run.py --run-id euler-c1 --mode fake \\
        --concurrency 1 --cluster euler --scheduler slurm \\
        --partition instruction --time 00:30:00 --mem 2G

This script records the cluster you pass. It does not submit, and it does
not move the job to that cluster. --mode hfss, --config, and --hfss-module
are rejected before a run directory is created.
"""

import argparse
import sys
from pathlib import Path

from run_one import HFSS_REMOVED
from workflow import WorkflowError, load_manifest, make_execution, prepare_run


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--mode", required=True, choices=["fake", "hfss"])
    parser.add_argument("--concurrency", required=True, type=int)
    parser.add_argument(
        "--list",
        type=Path,
        default=Path("simulations/slot_widths.csv"),
        help="CSV with a slot_width_mm column",
    )
    parser.add_argument("--config", type=Path)
    parser.add_argument("--runs-root", type=Path)
    parser.add_argument("--cluster", default="")
    parser.add_argument("--scheduler", default="")
    parser.add_argument("--partition", default="")
    parser.add_argument("--time", default="")
    parser.add_argument("--mem", default="")
    parser.add_argument("--python-module", default="")
    parser.add_argument("--venv", default="")
    parser.add_argument("--hfss-module", default=argparse.SUPPRESS)
    namespace = parser.parse_args(arguments)
    run_id = namespace.run_id
    mode = namespace.mode
    concurrency = namespace.concurrency
    design_list = namespace.list
    config = namespace.config
    runs_root = namespace.runs_root
    cluster = namespace.cluster
    scheduler = namespace.scheduler
    partition = namespace.partition
    time_limit = namespace.time
    memory = namespace.mem
    python_module = namespace.python_module
    venv = namespace.venv
    hfss_module = getattr(namespace, "hfss_module", None)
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
    texts = (
        cluster,
        scheduler,
        partition,
        time_limit,
        memory,
        python_module,
        venv,
    )
    if not all(isinstance(item, str) for item in texts):
        print("error: invalid arguments", file=sys.stderr)
        return 1
    if mode == "hfss" or config is not None or hfss_module is not None:
        print(f"error: {HFSS_REMOVED}", file=sys.stderr)
        return 1
    execution = None
    if any(texts):
        try:
            execution = make_execution(
                cluster=cluster or "unspecified",
                scheduler=scheduler or "unspecified",
                partition=partition,
                time_limit=time_limit,
                memory=memory,
                python_module=python_module,
                venv=venv,
            )
        except WorkflowError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    try:
        run_dir = prepare_run(
            run_id=run_id,
            mode=mode,
            concurrency=concurrency,
            design_list=design_list,
            config=config,
            runs_root=runs_root,
            execution=execution,
        )
    except (WorkflowError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    task_count = load_manifest(run_dir / "manifest.json").n_tasks
    print(f"TASKS={task_count}")
    print(f"RUN_DIR={run_dir.resolve()}")
    print(f"prepared {task_count} tasks in {run_dir.resolve()}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
