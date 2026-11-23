"""Run one prepared task. Slurm calls this once per array index.

Example:
    python scripts/run_job.py --run runs/fake-c1 --task 1
"""

import argparse
import sys
from pathlib import Path

from workflow import WorkflowError, execute_task


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--task", type=int, required=True)
    namespace = parser.parse_args(arguments)
    run_dir = namespace.run
    task_id = namespace.task
    if not isinstance(run_dir, Path):
        print("error: invalid arguments", file=sys.stderr)
        return 1
    if isinstance(task_id, bool) or not isinstance(task_id, int):
        print("error: invalid arguments", file=sys.stderr)
        return 1
    try:
        outcome = execute_task(run_dir, task_id)
    except WorkflowError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(outcome.message)
    return outcome.return_code


if __name__ == "__main__":
    sys.exit(main())
