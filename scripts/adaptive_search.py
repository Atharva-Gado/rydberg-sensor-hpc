#!/usr/bin/env python3
"""File-based adaptive search CLI.

``demo`` is a small synthetic preset. ``benchmark`` is the predeclared
five-seed suite in the config file. Neither command submits a cluster job
or runs openEMS.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

MIN_PYTHON = (3, 11)


def main(argv: list[str] | None = None) -> int:
    if sys.version_info < MIN_PYTHON:
        print(
            f"Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]} or newer is required "
            f"(this interpreter is {sys.version.split()[0]}).",
            file=sys.stderr,
        )
        return 1
    parser = argparse.ArgumentParser(
        description=(
            "Finite-pool adaptive search. "
            "demo is a short synthetic example; "
            "benchmark --config configs/adaptive/synthetic_demo.json is the five-seed suite."
        )
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    demo = subparsers.add_parser("demo", help="small SYNTHETIC comparison, not the five-seed suite")
    demo.add_argument(
        "--out", type=Path, help="output directory; a unique directory is used if omitted"
    )
    benchmark = subparsers.add_parser(
        "benchmark",
        help="run the study config, including every declared seed",
    )
    benchmark.add_argument("--config", type=Path, required=True)
    benchmark.add_argument("--out", type=Path, required=True)
    init = subparsers.add_parser("init", help="create a campaign directory from a config file")
    init.add_argument("--config", type=Path, required=True)
    init.add_argument("--out", type=Path)
    init.add_argument("--dry-run", action="store_true")
    ask = subparsers.add_parser("ask", help="reserve up to --max-new candidates")
    ask.add_argument("--campaign", type=Path, required=True)
    ask.add_argument("--max-new", type=int, required=True)
    tell = subparsers.add_parser("tell", help="record one result JSON file")
    tell.add_argument("--campaign", type=Path, required=True)
    tell.add_argument("--result", type=Path, required=True)
    status = subparsers.add_parser("status", help="print campaign counts")
    status.add_argument("--campaign", type=Path, required=True)
    report = subparsers.add_parser(
        "report", help="recompute tables and plots from a study directory"
    )
    report.add_argument("study", type=Path)
    report.add_argument("--out", type=Path)
    reconcile = subparsers.add_parser("reconcile", help="fail or cancel one pending request")
    reconcile.add_argument("--campaign", type=Path, required=True)
    reconcile.add_argument("--request-id", required=True)
    reconcile.add_argument("--action", choices=("fail", "cancel"), required=True)
    reconcile.add_argument("--reason", required=True)
    plan = subparsers.add_parser(
        "openems-plan", help="print openEMS stage commands without running them"
    )
    plan.add_argument("--baseline", type=Path, required=True)
    plan.add_argument("--geometry", required=True, help="key=value, for example slot_gap_mm=0.5")
    plan.add_argument("--work-dir", type=Path, required=True)
    plan.add_argument("--timeout-seconds", type=int, required=True)
    execute = subparsers.add_parser(
        "openems-execute",
        help="disabled real-execution entry; it does not launch openEMS",
    )
    execute.add_argument("--campaign", type=Path)
    args = parser.parse_args(argv)
    try:
        return _dispatch(args)
    except Exception as exc:
        name = type(exc).__name__
        print(f"{name}: {exc}", file=sys.stderr)
        return 1


def _dispatch(args: argparse.Namespace) -> int:
    from adaptive.errors import MissingSearchDependencyError, PreflightError

    try:
        if args.command == "demo":
            return _demo(args.out)
        if args.command == "benchmark":
            return _benchmark(args.config, args.out)
        if args.command == "init":
            return _init(args.config, args.out, args.dry_run)
        if args.command == "ask":
            return _ask(args.campaign, args.max_new)
        if args.command == "tell":
            return _tell(args.campaign, args.result)
        if args.command == "status":
            return _status(args.campaign)
        if args.command == "report":
            return _report(args.study, args.out)
        if args.command == "reconcile":
            return _reconcile(args.campaign, args.request_id, args.action, args.reason)
        if args.command == "openems-plan":
            return _openems_plan(args.baseline, args.geometry, args.work_dir, args.timeout_seconds)
        if args.command == "openems-execute":
            print(
                "openems-execute is disabled. Real openEMS, SSH, and CHTC submission "
                "are outside this release. Use openems-plan to inspect commands. "
                "TODO(Atharva/Chenchen): enable this only on a compute node after "
                "the container, convergence checks, and approved bounds exist.",
                file=sys.stderr,
            )
            return 2
    except MissingSearchDependencyError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except PreflightError as exc:
        print(f"preflight_rejected=1 solver_ran=no\n{exc}", file=sys.stderr)
        return 1
    return 2


def _demo(out: Path | None) -> int:
    from adaptive.report import write_report
    from adaptive.simulator import run_local_executor_demo
    from adaptive.study import run_demo

    root = Path("analysis") / "adaptive"
    destination = out if out is not None else _unique_dir(root, "demo")
    print(
        f"SYNTHETIC demo preset. This is not the five-seed suite.\noutput={destination}", flush=True
    )
    run_demo(destination)
    report = write_report(destination)
    local = run_local_executor_demo(destination / "local_executor")
    print(f"report={report}", flush=True)
    print(
        "local_executor timing_basis=local_sleep_demo "
        f"completion_issued_order={local['completion_issued_order']} "
        f"out_of_order={local['out_of_order']}",
        flush=True,
    )
    return 0


def _benchmark(config: Path, out: Path) -> int:
    from adaptive.report import write_report
    from adaptive.study import run_study

    print(
        "SYNTHETIC five-seed suite from the config. Every declared seed is retained.",
        flush=True,
    )
    run_study(config, out)
    report = write_report(out)
    print(f"report={report}", flush=True)
    return 0


def _init(config: Path, out: Path | None, dry_run: bool) -> int:
    from adaptive.errors import CampaignError
    from adaptive.serialize import expect_dict, read_json
    from adaptive.state import create_campaign, plan_campaign

    try:
        payload = expect_dict(read_json(config), "config")
    except CampaignError as exc:
        raise ValueError("config must be a JSON object") from exc
    if dry_run:
        print(json.dumps(plan_campaign(payload), indent=2, sort_keys=True))
        print("dry_run=yes campaign_created=no solver_ran=no")
        return 0
    if out is None:
        raise ValueError("init requires --out unless --dry-run is set")
    out.parent.mkdir(parents=True, exist_ok=True)
    campaign = create_campaign(payload, out)
    print(f"campaign={campaign.root}")
    return 0


def _ask(campaign: Path, max_new: int) -> int:
    from adaptive.state import ask, open_campaign

    requests = ask(open_campaign(campaign), max_new)
    print(json.dumps(requests, indent=2, sort_keys=True))
    return 0


def _tell(campaign: Path, result: Path) -> int:
    from adaptive.errors import CampaignError
    from adaptive.serialize import expect_dict, read_json
    from adaptive.state import open_campaign, tell

    try:
        payload = expect_dict(read_json(result), "result")
    except CampaignError as exc:
        raise ValueError("result must be a JSON object") from exc
    print(json.dumps(tell(open_campaign(campaign), payload), indent=2, sort_keys=True))
    return 0


def _status(campaign: Path) -> int:
    from adaptive.state import open_campaign, status

    print(json.dumps(status(open_campaign(campaign)), indent=2, sort_keys=True))
    return 0


def _report(study: Path, out: Path | None) -> int:
    from adaptive.report import write_report

    print(write_report(study, out))
    return 0


def _reconcile(campaign: Path, request_id: str, action: str, reason: str) -> int:
    from adaptive.state import open_campaign, reconcile

    print(json.dumps(reconcile(open_campaign(campaign), request_id, action, reason), indent=2))
    return 0


def _openems_plan(baseline: Path, geometry: str, work_dir: Path, timeout: int) -> int:
    from adaptive.openems_adapter import plan_commands

    updates: dict[str, float] = {}
    for item in geometry.split(","):
        key, value = item.split("=", 1)
        updates[key] = float(value)
    profile = {
        "container_image": None,
        "container_runtime": None,
        "host_octave": "octave",
        "host_python": sys.executable,
        "threads": 2,
        "timeout_seconds": timeout,
    }
    commands = plan_commands(
        baseline_path=baseline,
        geometry=updates,
        work_dir=work_dir,
        profile=profile,
    )
    for command in commands:
        print(f"{command.stage}: {' '.join(command.argv)}")
    print("dry_run=yes prepare_called=no solver_ran=no")
    if work_dir.exists():
        print("warning=work directory already existed and was not modified")
    return 0


def _unique_dir(root: Path, prefix: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%dT%H%M%S")
    candidate = root / f"{prefix}-{stamp}"
    suffix = 1
    while candidate.exists():
        candidate = root / f"{prefix}-{stamp}-{suffix}"
        suffix += 1
    return candidate


if __name__ == "__main__":
    raise SystemExit(main())
