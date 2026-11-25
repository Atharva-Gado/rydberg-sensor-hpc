#!/usr/bin/env python3
"""File-based adaptive search CLI.

``demo`` is a small synthetic preset. ``benchmark`` is the predeclared
five-seed suite in the config file. Neither command submits a cluster job
or runs openEMS.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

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
    doctor = subparsers.add_parser(
        "integration-doctor",
        help="show solver and scheduler readiness without creating a run",
    )
    doctor.add_argument("--backend", choices=("native", "docker"), default="native")
    demo_integration = subparsers.add_parser(
        "integration-demo",
        help="ask/tell refill demo; docker uses a short fixture and does not run openEMS",
    )
    demo_integration.add_argument("--backend", choices=("injected", "docker"), default="injected")
    demo_integration.add_argument("--out", type=Path, required=True)
    integration_run = subparsers.add_parser(
        "integration-run",
        help="run a preflighted Docker campaign with the existing controller",
    )
    integration_run.add_argument("--backend", choices=("docker",), required=True)
    integration_run.add_argument("--config", type=Path, required=True)
    integration_run.add_argument("--out", type=Path, required=True)
    integration_run.add_argument("--dry-run", action="store_true")
    integration_run.add_argument("--max-wall-seconds", type=float)
    integration_run.add_argument("--max-failed-evaluations", type=int)
    integration_resume = subparsers.add_parser(
        "integration-resume",
        help="resume one execution until it is idle, paused, or cancelled",
    )
    integration_resume.add_argument("--backend", choices=("docker",), required=True)
    integration_resume.add_argument("--campaign", type=Path, required=True)
    integration_resume.add_argument("--execution", type=Path, required=True)
    integration_resume.add_argument("--max-wall-seconds", type=float)
    integration_resume.add_argument("--max-failed-evaluations", type=int)
    integration_cancel = subparsers.add_parser(
        "integration-cancel",
        help="cancel containers that belong to one fixture execution",
    )
    integration_cancel.add_argument("--backend", choices=("docker",), required=True)
    integration_cancel.add_argument("--campaign", type=Path, required=True)
    integration_cancel.add_argument("--execution", type=Path, required=True)
    integration_status = subparsers.add_parser(
        "integration-status",
        help="read campaign and attempt counts without starting work",
    )
    integration_status.add_argument("--campaign", type=Path, required=True)
    integration_status.add_argument("--execution", type=Path, required=True)
    integration_report = subparsers.add_parser(
        "integration-report",
        help="write a read-only PRELIMINARY report for one real trial",
    )
    integration_report.add_argument("--campaign", type=Path, required=True)
    integration_report.add_argument("--execution", type=Path, required=True)
    integration_report.add_argument("--out", type=Path, required=True)
    measured = subparsers.add_parser(
        "measured-dataset",
        help="merge accepted openEMS runs into one measured reference table",
    )
    measured.add_argument("--runs", type=Path, nargs="+", required=True)
    measured.add_argument("--out", type=Path, required=True)
    measured.add_argument(
        "--schema",
        choices=("width_1d", "width_gap_2d"),
        default="width_1d",
        help="width_1d keeps the nine-point table; width_gap_2d builds the fifteen-point table",
    )
    replay = subparsers.add_parser(
        "replay-benchmark",
        help="replay three policies on the measured table without a solver",
    )
    replay.add_argument("--dataset", type=Path, required=True)
    replay.add_argument("--out", type=Path, required=True)
    replay_report = subparsers.add_parser(
        "replay-report",
        help="write the offline measured-grid comparison report",
    )
    replay_report.add_argument("study", type=Path)
    replay_report.add_argument("--out", type=Path, required=True)
    smoke = subparsers.add_parser(
        "integration-smoke",
        help="one real baseline evaluation; it stops when the solver is unavailable",
    )
    smoke.add_argument("--baseline", type=Path, required=True)
    smoke.add_argument("--output", type=Path, required=True)
    smoke.add_argument("--execution-mode", choices=("local", "slurm"), required=True)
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
        if args.command == "integration-doctor":
            return _integration_doctor(args.backend)
        if args.command == "integration-demo":
            return _integration_demo(args.out, args.backend)
        if args.command == "integration-run":
            return _integration_run(
                args.config,
                args.out,
                args.dry_run,
                max_wall_seconds=args.max_wall_seconds,
                max_failed_evaluations=args.max_failed_evaluations,
            )
        if args.command == "integration-resume":
            return _integration_resume(
                args.campaign,
                args.execution,
                max_wall_seconds=args.max_wall_seconds,
                max_failed_evaluations=args.max_failed_evaluations,
            )
        if args.command == "integration-cancel":
            return _integration_cancel(args.campaign, args.execution)
        if args.command == "integration-status":
            return _integration_status(args.campaign, args.execution)
        if args.command == "integration-report":
            return _integration_report(args.campaign, args.execution, args.out)
        if args.command == "measured-dataset":
            return _measured_dataset(args.runs, args.out, schema=args.schema)
        if args.command == "replay-benchmark":
            return _replay_benchmark(args.dataset, args.out)
        if args.command == "replay-report":
            return _replay_report(args.study, args.out)
        if args.command == "integration-smoke":
            return _integration_smoke(args.baseline, args.output, args.execution_mode)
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


def _integration_doctor(backend: str = "native") -> int:
    if backend == "docker":
        from adaptive.docker_gateway import real_runtime

        docker = real_runtime()
        try:
            image = docker.image("rydberg-openems:arm64")
            resources = docker.engine_resources()
        except (OSError, RuntimeError, json.JSONDecodeError) as exc:
            print(f"docker doctor failed: {exc}", file=sys.stderr)
            return 2
        print(json.dumps({
            "architecture": image.get("Architecture"),
            "backend": "docker",
            "diagnostic_container": False,
            "engine": resources,
            "image_id": image.get("Id"),
            "physically_validated": 0,
            "solver_started": False,
        }, indent=2, sort_keys=True))
        return 0 if image.get("Architecture") == "arm64" else 2
    from adaptive.scheduler_loop import environment_report

    print(json.dumps(environment_report(), indent=2, sort_keys=True))
    return 0


def _integration_demo(out: Path, backend: str = "injected") -> int:
    if backend == "docker":
        from adaptive.scheduler_loop import run_docker_fixture_search

        report = run_docker_fixture_search(out)
        print(json.dumps(report, indent=2, sort_keys=True))
        print("label=INJECTED_DOCKER solver_ran=false")
        return 0
    from adaptive.scheduler_loop import run_injected_search

    report = run_injected_search(out)
    print(json.dumps(report, indent=2, sort_keys=True))
    print("label=INJECTED solver_ran=no")
    return 0


def run_docker_campaign(
    config: Path,
    out: Path,
    dry_run: bool,
    runtime: Any | None = None,
) -> int:
    """Run or dry-run one evaluator campaign through Controller.run."""
    return _integration_run(config, out, dry_run, runtime)


def resume_docker_campaign(
    campaign: Path,
    execution: Path,
    runtime: Any | None = None,
) -> int:
    """Resume one execution through the existing controller."""
    return _integration_resume(campaign, execution, runtime)


def _integration_run(
    config: Path,
    out: Path,
    dry_run: bool,
    runtime: Any | None = None,
    max_wall_seconds: float | None = None,
    max_failed_evaluations: int | None = None,
) -> int:
    raw = json.loads(config.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        print("config is not an object", file=sys.stderr)
        return 2
    document = cast(dict[str, object], raw)
    limit_problem = _limit_arguments(max_wall_seconds, max_failed_evaluations)
    if limit_problem is not None:
        print(limit_problem, file=sys.stderr)
        return 2
    from adaptive.scheduler_loop import (
        PINNED_OPENEMS_IMAGE,
        open_evaluator_execution,
        plan_real_evaluator,
    )

    plan = plan_real_evaluator(document, image_id=PINNED_OPENEMS_IMAGE)
    missing = plan["missing"]
    if missing:
        _print_not_started(dry_run, missing)
        if out.exists():
            print("output exists; nothing was written or started", file=sys.stderr)
        return 2
    if dry_run:
        from adaptive.trial_report import preview_trial

        shown = dict(plan)
        shown["max_failed_evaluations"] = max_failed_evaluations
        shown["max_wall_seconds"] = max_wall_seconds
        shown["trial"] = preview_trial(document)
        print(json.dumps(shown, indent=2, sort_keys=True))
        if out.exists():
            print("output exists; nothing was written or started", file=sys.stderr)
            return 2
        return 0
    baseline = _baseline_document(document)
    if baseline is None:
        print("frozen baseline is missing", file=sys.stderr)
        return 2
    if runtime is None:
        runtime = _docker_runtime()
        if runtime is None:
            _print_not_started(False, [])
            return 2
    capacity = _engine_capacity_problem(runtime, document)
    if capacity is not None:
        print(capacity, file=sys.stderr)
        _print_not_started(False, [capacity])
        return 2
    mode_problem = _mode_problem(runtime, document, execution=None, kind="evaluator")
    if mode_problem is not None:
        print(mode_problem, file=sys.stderr)
        _print_not_started(False, [mode_problem])
        return 2
    if out.exists():
        print("output exists; nothing was written or started", file=sys.stderr)
        return 2
    session = open_evaluator_execution(
        out,
        document,
        runtime=runtime,
        image_id=PINNED_OPENEMS_IMAGE,
        baseline=baseline,
        max_wall_seconds=max_wall_seconds,
        max_failed_evaluations=max_failed_evaluations,
    )
    return _drive(session)


def _integration_status(campaign: Path, execution: Path) -> int:
    raw_state = json.loads((execution / "state.json").read_text(encoding="utf-8"))
    raw_bridge = json.loads((execution / "bridge.json").read_text(encoding="utf-8"))
    state = cast(dict[str, object], raw_state) if isinstance(raw_state, dict) else {}
    bridge = cast(dict[str, object], raw_bridge) if isinstance(raw_bridge, dict) else {}
    tasks = state.get("tasks")
    counts: dict[str, int] = {}
    task_list = cast(list[object], tasks) if isinstance(tasks, list) else []
    for item in task_list:
        if not isinstance(item, dict):
            continue
        task = cast(dict[str, object], item)
        name = str(task.get("status", "unknown"))
        counts[name] = counts.get(name, 0) + 1
    raw_requests = bridge.get("requests")
    requests = cast(dict[str, object], raw_requests) if isinstance(raw_requests, dict) else {}
    phases: dict[str, int] = {}
    for item in requests.values():
        if not isinstance(item, dict):
            continue
        record = cast(dict[str, object], item)
        phase = str(record.get("phase", "unknown"))
        phases[phase] = phases.get(phase, 0) + 1
    from adaptive.scheduler_loop import recorded_execution_status

    recorded = recorded_execution_status(execution)
    print(json.dumps({
        "attempts": counts,
        "campaign": str(campaign),
        "data_origin": recorded["data_origin"],
        "execution": str(execution),
        "phases": phases,
        "physically_validated": recorded["physically_validated"],
        "solver_ran": recorded["solver_ran"],
    }, indent=2, sort_keys=True))
    return 0


def _print_not_started(dry_run: bool, missing: object) -> None:
    print(json.dumps({
        "containers_started": False,
        "dry_run": dry_run,
        "missing": missing,
        "output_created": False,
        "physically_validated": False,
        "ready": not missing,
        "solver_ran": False,
    }, indent=2, sort_keys=True))


def _docker_runtime() -> Any | None:
    from adaptive.docker_gateway import real_runtime

    try:
        return real_runtime()
    except (OSError, RuntimeError) as exc:
        print(f"Docker runtime is unavailable: {exc}", file=sys.stderr)
        return None


def _engine_capacity_problem(runtime: object, document: Mapping[str, object]) -> str | None:
    probe = getattr(runtime, "engine_resources", None)
    if not callable(probe):
        return None
    try:
        raw = probe()
    except (OSError, RuntimeError) as exc:
        return f"Docker engine resources are unavailable: {exc}"
    if not isinstance(raw, dict):
        return "Docker engine resources are unavailable."
    info = cast(dict[str, object], raw)
    resources = document.get("resources")
    if not isinstance(resources, dict):
        return None
    resource_map = cast(dict[str, object], resources)
    from adaptive.state import memory_bytes

    engine_cpus = info.get("cpus")
    budget = resource_map.get("cpu_budget")
    if (
        isinstance(engine_cpus, int)
        and not isinstance(engine_cpus, bool)
        and isinstance(budget, int)
        and not isinstance(budget, bool)
        and budget > engine_cpus
    ):
        return f"cpu_budget {budget} exceeds Docker engine CPUs {engine_cpus}"
    engine_memory = info.get("memory_bytes")
    per_text = resource_map.get("memory")
    workers = resource_map.get("workers")
    if (
        isinstance(engine_memory, int)
        and not isinstance(engine_memory, bool)
        and isinstance(per_text, str)
        and isinstance(workers, int)
        and not isinstance(workers, bool)
    ):
        if workers * memory_bytes(per_text) > engine_memory:
            return "container memory does not fit the Docker engine"
    return None


def _drive(session: Any) -> int:
    from adaptive.scheduler_loop import recorded_execution_status

    execution = session.execution_root
    paused = False
    reason = ""
    try:
        try:
            code = int(session.controller.run(session))
        except IndexError:
            if not session.paused:
                raise
            code = 2
            results = execution / "results.csv"
            if not results.exists():
                results.write_text("case_id,status\n", encoding="utf-8")
        paused = bool(session.paused)
        reason = str(session.pause_reason)
    finally:
        session.close()
    recorded = recorded_execution_status(execution)
    recorded["containers_started"] = any(execution.glob("cases/*/attempt-*/dispatch.json"))
    recorded["paused"] = paused
    if paused:
        recorded["pause_reason"] = reason
        print(reason, file=sys.stderr)
    print(json.dumps(recorded, indent=2, sort_keys=True))
    if paused:
        return 2
    return code


def _recorded_flag(execution: Path) -> bool:
    from adaptive.scheduler_loop import recorded_execution_status

    flag = recorded_execution_status(execution).get("solver_ran")
    return flag is True


def _measured_dataset(runs: list[Path], out: Path, schema: str = "width_1d") -> int:
    from adaptive.measured_study import build_measured_dataset

    try:
        build_measured_dataset(runs, out, repo_root=Path.cwd(), schema=schema)
    except FileExistsError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(out)
    return 0


def _replay_benchmark(dataset: Path, out: Path) -> int:
    from adaptive.measured_study import replay_measured_benchmark

    try:
        replay_measured_benchmark(dataset, out)
    except FileExistsError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(out)
    return 0


def _replay_report(study: Path, out: Path) -> int:
    from adaptive.measured_study import write_replay_report

    try:
        write_replay_report(study, out)
    except FileExistsError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(out)
    return 0


def _integration_report(campaign: Path, execution: Path, out: Path) -> int:
    from adaptive.trial_report import write_trial_report

    try:
        write_trial_report(campaign, execution, out)
    except FileExistsError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(out)
    return 0


def _limit_arguments(wall: float | None, failed: int | None) -> str | None:
    invalid_wall = wall is not None and (
        isinstance(wall, bool) or wall < 0 or wall != wall or wall == float("inf")
    )
    if invalid_wall:
        return "max-wall-seconds must be a finite number of seconds >= 0"
    if failed is not None and (isinstance(failed, bool) or failed < 1):
        return "max-failed-evaluations must be an integer >= 1"
    return None


def _resume_limit_problem(
    execution: Path,
    wall: float | None,
    failed: int | None,
) -> str | None:
    if wall is None and failed is None:
        return None
    identity = _identity_document(execution)
    if wall is not None:
        stored = identity.get("max_wall_seconds")
        if (
            isinstance(stored, bool)
            or not isinstance(stored, (int, float))
            or float(stored) != float(wall)
        ):
            return "resume cannot change the stored max_wall_seconds"
    if failed is not None and identity.get("max_failed_evaluations") != failed:
        return "resume cannot change the stored max_failed_evaluations"
    return None


def _mode_problem(
    runtime: object,
    document: Mapping[str, object] | None,
    *,
    execution: Path | None,
    kind: str | None,
) -> str | None:
    from adaptive.scheduler_loop import execution_mode_problem

    origin: str | None = None
    if execution is not None:
        identity = _identity_document(execution)
        recorded_kind = identity.get("execution_kind")
        if isinstance(recorded_kind, str):
            kind = recorded_kind
        recorded_origin = identity.get("data_origin")
        if isinstance(recorded_origin, str) and recorded_origin:
            origin = recorded_origin
        elif kind == "evaluator":
            origin = "INJECTED_SOFTWARE_TEST"
    if kind is None:
        return "execution kind cannot be checked"
    return execution_mode_problem(
        runtime,
        execution_kind=kind,
        data_origin=origin,
        document=document,
    )


def _campaign_document(campaign: Path) -> dict[str, object] | None:
    path = campaign / "config.json"
    if not path.is_file():
        return None
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        return None
    return cast(dict[str, object], raw)


def _identity_document(execution: Path) -> dict[str, object]:
    raw = json.loads((execution / "identity.json").read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        return {}
    return cast(dict[str, object], raw)


def _stored_origin(execution: Path) -> str:
    raw = json.loads((execution / "identity.json").read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise RuntimeError("execution identity is not an object")
    identity = cast(dict[str, object], raw)
    origin = identity.get("data_origin")
    if isinstance(origin, str) and origin:
        return origin
    if identity.get("execution_kind") == "fixture":
        return "INJECTED_DOCKER"
    return "INJECTED_SOFTWARE_TEST"


def _load_fixture_gateway(
    execution: Path,
    runtime: Any | None = None,
) -> tuple[Any, dict[str, object]]:
    from adaptive.docker_gateway import (
        DockerGateway,
        DockerPaused,
        load_execution_identity,
        real_runtime,
    )

    raw_state = json.loads((execution / "state.json").read_text(encoding="utf-8"))
    if not isinstance(raw_state, dict):
        raise RuntimeError("execution state is not an object")
    state = cast(dict[str, object], raw_state)
    try:
        identity = load_execution_identity(execution)
    except DockerPaused as exc:
        raise RuntimeError(str(exc)) from exc
    if identity.get("identity_version") != 2:
        raise RuntimeError(
            "execution has no frozen baseline or source manifest; refusing to resume or cancel"
        )
    kind = identity.get("execution_kind")
    if kind not in {"evaluator", "fixture"}:
        raise RuntimeError("execution kind cannot be resumed")
    image_id = identity.get("image_id")
    campaign_id = identity.get("campaign_id")
    if not isinstance(image_id, str) or not isinstance(campaign_id, str):
        raise RuntimeError("execution identity is incomplete")
    source_sha = identity.get("source_sha256")
    cpus = identity.get("cpus")
    case_timeout = identity.get("case_timeout")
    reference = identity.get("reference_timeout")
    silicon = identity.get("silicon_timeout")
    memory = identity.get("memory")
    if not isinstance(memory, str) or not memory:
        if kind == "evaluator":
            raise RuntimeError("execution identity is missing memory")
        memory = "256m"
    omp = identity.get("omp_threads")
    omp_threads = omp if isinstance(omp, int) and not isinstance(omp, bool) and omp >= 1 else 1
    attached = runtime if runtime is not None else real_runtime()
    gateway = DockerGateway(
        attached,
        image_id=image_id,
        campaign_id=campaign_id,
        source_dir=execution.parent / "source",
        execution_kind=kind if isinstance(kind, str) else "fixture",
        memory=memory,
        cpus=cpus if isinstance(cpus, int) and not isinstance(cpus, bool) else 1,
        omp_threads=omp_threads,
        case_timeout=_finite_float(case_timeout, 90),
        reference_timeout=_finite_float(reference, 1800),
        silicon_timeout=_finite_float(silicon, 7200),
        source_sha256=source_sha if isinstance(source_sha, str) else None,
    )
    return gateway, state


def _finite_float(value: object, default: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    return float(value)


def _cleanup_complete(execution: Path) -> bool:
    paths = list(execution.glob("cases/*/attempt-*/attempt.json"))
    if not paths:
        return False
    for path in paths:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return False
        record = cast(dict[str, object], raw)
        if record.get("cleanup_complete") is not True:
            return False
    return True


def _stored_baseline(execution: Path) -> dict[str, object]:
    path = execution / "baseline.json"
    if not path.is_file():
        raise RuntimeError("frozen baseline is missing and will not be reconstructed")
    raw_baseline = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw_baseline, dict):
        raise RuntimeError("frozen baseline is not an object")
    return cast(dict[str, object], raw_baseline)


def _baseline_document(document: Mapping[str, object]) -> dict[str, object] | None:
    raw_path = document.get("baseline_config")
    if not isinstance(raw_path, str):
        return None
    path = Path(raw_path)
    if not path.is_file():
        return None
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        return None
    return cast(dict[str, object], raw)


def _integration_resume(
    campaign: Path,
    execution: Path,
    runtime: Any | None = None,
    max_wall_seconds: float | None = None,
    max_failed_evaluations: int | None = None,
) -> int:
    from adaptive.scheduler_loop import reopen_execution

    refusal = _resume_limit_problem(execution, max_wall_seconds, max_failed_evaluations)
    if refusal is not None:
        print(refusal, file=sys.stderr)
        return 2
    if runtime is None:
        runtime = _docker_runtime()
        if runtime is None:
            return 2
    gateway, _state = _load_fixture_gateway(execution, runtime)
    mode_problem = _mode_problem(
        runtime,
        _campaign_document(campaign),
        execution=execution,
        kind=None,
    )
    if mode_problem is not None:
        print(mode_problem, file=sys.stderr)
        return 2
    baseline = _stored_baseline(execution)
    session = reopen_execution(
        campaign,
        execution,
        baseline,
        data_origin=_stored_origin(execution),
        gateway=gateway,
    )
    return _drive(session)


def _integration_cancel(
    campaign: Path,
    execution: Path,
    runtime: Any | None = None,
) -> int:
    from adaptive.scheduler_loop import reopen_execution

    if runtime is None:
        runtime = _docker_runtime()
        if runtime is None:
            return 2
    gateway, _state = _load_fixture_gateway(execution, runtime)
    baseline = _stored_baseline(execution)
    session = reopen_execution(
        campaign,
        execution,
        baseline,
        data_origin=_stored_origin(execution),
        gateway=gateway,
    )
    controller = cast(Any, session.controller)
    try:
        controller.provider = session
        settlement = session.cancel_running()
        if settlement == "confirmed":
            session.controller.poll()
    finally:
        session.close()
    print(json.dumps({
        "cancelled": settlement == "confirmed",
        "cleanup_complete": _cleanup_complete(execution),
        "data_origin": _stored_origin(execution),
        "physically_validated": False,
        "settlement": settlement,
        "solver_ran": _recorded_flag(execution),
    }, indent=2, sort_keys=True))
    return 0 if settlement == "confirmed" else 2


def _integration_smoke(baseline: Path, output: Path, execution_mode: str) -> int:
    from adaptive.scheduler_loop import environment_report

    report = environment_report()
    missing = report["missing"]
    if not isinstance(missing, list) or missing or execution_mode not in {"local", "slurm"}:
        print(
            "integration-smoke did not start a solver and did not fall back to the "
            "injected evaluator. Configure Octave, openEMS, and a Linux local host "
            "or a real Slurm allocation first.",
            file=sys.stderr,
        )
        print(json.dumps(report, indent=2, sort_keys=True), file=sys.stderr)
        return 2
    if output.exists():
        print("output already exists; no solver was started", file=sys.stderr)
        return 2
    evaluator = Path(__file__).resolve().parents[1] / "scripts" / "evaluate_slot.py"
    completed = subprocess.run(
        [
            sys.executable,
            str(evaluator),
            str(baseline),
            str(output),
            "--execution-mode",
            execution_mode,
            "--reference-timeout",
            "1800",
            "--silicon-timeout",
            "7200",
        ],
        check=False,
    )
    return completed.returncode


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
