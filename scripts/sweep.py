"""User entry for the batch workflow.

Run ``python3 scripts/sweep.py --help``. This file stays importable on
older Pythons so it can explain how to get Python 3.11 before the rest of
the command loads.
"""

import sys

if sys.version_info < (3, 11):  # noqa: UP036
    sys.stderr.write(
        "error: Python 3.11 or newer is required. "
        "This interpreter is " + sys.version.split()[0] + ".\n"
        "On your own computer, install Python 3.11 or newer, or run "
        "sh scripts/bootstrap_venv.sh and use .venv/bin/python.\n"
        "On Euler, pass --python-module with the module your account provides, "
        "or --venv with a virtualenv built on the cluster. "
        "Do not assume a module name. Then run this command with that Python.\n"
    )
    raise SystemExit(1)

from sweep_cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
