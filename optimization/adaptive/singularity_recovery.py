"""Explicit, evidence-checked continuation of a preempted Singularity campaign."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import pwd
import re
import shutil
import subprocess
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import TypedDict, cast

from adaptive.contract import classify_result
from adaptive.docker_gateway import (
    aggregate_source_digest,
    container_name,
    execution_labels,
    frozen_input_sha,
    load_execution_identity,
    source_manifest,
)
from adaptive.errors import PreflightError
from adaptive.evaluator_bridge import artifact_problem, freeze_input, parse_evaluator_result
from adaptive.execution_epochs import execution_epochs, take_execution_lock
from adaptive.scheduler_loop import (
    AdaptiveSession,
    execution_mode_problem,
    prepare_execution,
    unqualified_failure_count,
)
from adaptive.serialize import dumps, expect_dict, expect_int, expect_list, expect_str, sha256_json
from adaptive.singularity_gateway import (
    SingularityGateway,
    SingularityRuntime,
    digest,
    frozen_sif_problem,
    read_object,
)
from adaptive.state import journal_view, open_campaign, read_events

ROOT = Path(__file__).resolve().parents[2]
# Accounting clocks have second resolution and cleanup can follow the stop signal.
PREEMPTION_WINDOW_SECONDS = 120


class Accounting(TypedDict):
    job_id: str
    user: str
    node: str
    state: str
    started_at: float
    ended_at: float


def preempted_accounting(
    job: str, *, node: str, controller_started: float, controller_finished: float,
    expected_state: str = "PREEMPTED",
) -> Accounting:
    """Match a frozen controller to one allocation before checking its Slurm state."""
    require(re.fullmatch(r"[1-9][0-9]*", job) is not None, "invalid Slurm job ID")
    require(bool(node), "frozen execution node is missing")
    require(
        math.isfinite(controller_started)
        and math.isfinite(controller_finished)
        and controller_started < controller_finished,
        "invalid controller interval",
    )
    reply = subprocess.run(
        [
            "sacct",
            "--allocations",
            "--duplicates",
            "--noheader",
            "--parsable2",
            "--jobs",
            job,
            "--format=JobIDRaw,State%32,User%64,NodeList%4096,Start,End",
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
        env={**os.environ, "TZ": "UTC", "SLURM_TIME_FORMAT": "standard"},
    )
    owner = pwd.getpwuid(os.getuid()).pw_name
    matches: list[Accounting] = []
    for line in reply.stdout.splitlines():
        if not line.strip():
            continue
        fields = [field.strip() for field in line.split("|")]
        require(len(fields) == 6 and all(fields), "malformed Slurm accounting row")
        job_id, state, user, allocated_node, start, end = fields
        if (job_id, user, allocated_node) != (job, owner, node):
            continue
        started, ended = _accounting_utc(start), _accounting_utc(end)
        require(started < ended, "Slurm allocation has no valid terminal time")
        # Preserve the existing clock-resolution and cleanup allowances, but
        # require actual overlap, even for adjacent allocations with reused IDs.
        if (
            started < controller_finished
            and controller_started < ended
            and controller_started >= started - 1
            and controller_finished <= ended + PREEMPTION_WINDOW_SECONDS
        ):
            matches.append(
                {
                    "job_id": job_id,
                    "user": user,
                    "node": allocated_node,
                    "state": state,
                    "started_at": started,
                    "ended_at": ended,
                }
            )
    require(
        len(matches) == 1,
        f"Slurm accounting for job {job}: {len(matches)} records match owner, node and "
        "controller interval; expected exactly one",
    )
    match = matches[0]
    require(match["state"] == expected_state, f"Slurm job {job}: expected {expected_state}")
    return match


def _accounting_utc(value: str) -> float:
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError as exc:
        raise PreflightError(f"invalid Slurm accounting time: {value!r}") from exc
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    return stamp.timestamp()


def require(condition: bool, message: str) -> None:
    if not condition:
        raise PreflightError(message)


def bound_time(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise PreflightError(f"invalid or missing {label}")
    return float(value)


def epoch_start(identity: Mapping[str, object]) -> int:
    metadata = expect_dict(identity.get("continuation", {}), "continuation")
    return expect_int(metadata.get("prior_issued", 0), "prior_issued")


def check_frozen_source(execution: Path, identity: Mapping[str, object]) -> None:
    source = execution.parent / "source"
    manifest = source_manifest(source, "evaluator")
    require(
        manifest == identity.get("source_manifest")
        and aggregate_source_digest(manifest) == identity.get("source_sha256")
        and manifest == source_manifest(ROOT, "evaluator"),
        "frozen evaluator source does not match the manifest and checkout",
    )
    require(
        digest(source / "singularity_worker.py")
        == identity.get("transport_sha256")
        == digest(Path(__file__).with_name("singularity_worker.py")),
        "frozen Singularity supervisor differs from its digest or checkout",
    )


def result_records(campaign: Path) -> dict[str, tuple[dict[str, object], dict[str, object]]]:
    reservations: dict[str, dict[str, object]] = {}
    results: dict[str, tuple[dict[str, object], dict[str, object]]] = {}
    for event in read_events(campaign):
        payload = expect_dict(event["payload"], "journal payload")
        if event["type"] == "reserved":
            request = expect_dict(payload.get("request"), "request")
            key = expect_str(request["request_id"], "request_id")
            require(
                request.get("issued_index") == len(reservations)
                and key == f"req-{len(reservations):04d}",
                "journal request numbering differs from issued order",
            )
            reservations[key] = request
        elif event["type"] == "result":
            key = expect_str(payload["request_id"], "request_id")
            require(key in reservations and key not in results, "invalid journal result order")
            results[key] = (reservations[key], payload)
    require(results.keys() == reservations.keys(), "journal has outstanding requests")
    return {key: results[key] for key in reservations}


def check_attempt(
    execution: Path,
    identity: Mapping[str, object],
    task: Mapping[str, object],
    bridge: Mapping[str, object],
    request: Mapping[str, object],
    result: Mapping[str, object],
    baseline: Mapping[str, object],
) -> tuple[str, str, int, float]:
    key = expect_str(request["request_id"], "request_id")
    attempts = expect_list(task.get("attempts"), "attempts")
    require(len(attempts) == 1, f"{key}: expected exactly one attempt")
    stored = expect_dict(attempts[0], "state attempt")
    directory = execution / "cases" / key / "attempt-001"
    require(
        Path(str(stored.get("directory"))).resolve() == directory.resolve(),
        f"{key}: attempt path mismatch",
    )
    attempt = read_object(directory / "attempt.json")
    dispatch = read_object(directory / "dispatch.json")
    terminal = read_object(directory / "daemon_terminal.json")
    cleanup = read_object(directory / "cleanup.json")
    claim = read_object(directory / "claim.json")
    container_id = expect_str(dispatch.get("container_id"), "process record ID")
    require(re.fullmatch(r"[0-9a-f]{32}", container_id) is not None, f"{key}: invalid process ID")

    input_path = execution / "inputs" / f"{key}.json"
    saved_request = expect_dict(bridge.get("request"), "bridge request")
    request_fields = (
        "campaign_id",
        "config_digest",
        "pool_digest",
        "request_id",
        "issued_index",
        "candidate_id",
        "input_digest",
        "parameters",
        "resources",
    )
    require(
        bridge.get("phase") == "told"
        and all(key in saved_request for key in request_fields)
        and all(key in request and request[key] == value for key, value in saved_request.items())
        and Path(str(bridge.get("input_path"))).resolve() == input_path.resolve()
        and bridge.get("tell_kind") == result.get("kind"),
        f"{key}: bridge record differs from journal",
    )
    input_sha = frozen_input_sha(execution, key)
    parameters = expect_dict(request.get("parameters"), "request geometry")
    geometry = {axis: bound_time(value, axis) for axis, value in parameters.items()}
    threads = expect_int(identity.get("threads"), "threads")
    expected_input = freeze_input(baseline, geometry, threads)
    require(read_object(input_path) == expected_input, f"{key}: frozen input differs")
    labels = execution_labels(identity, key, directory.name, input_sha)
    name = container_name(str(identity["execution_id"]), key, directory.name)
    process = read_object(execution / ".singularity" / f"{container_id}.json")
    placement = expect_dict(identity.get("cpu_placement"), "CPU placement")
    allocation = expect_dict(identity.get("slurm_allocation"), "Slurm allocation")
    require(
        dispatch.get("started") is True
        and dispatch.get("labels") == process.get("labels") == labels
        and dispatch.get("name") == process.get("name") == name
        and dispatch.get("execution_id")
        == terminal.get("execution_id")
        == identity.get("execution_id")
        and dispatch.get("request_id") == terminal.get("request_id") == key
        and dispatch.get("attempt") == terminal.get("attempt") == directory.name
        and dispatch.get("input_sha256") == input_sha
        and dispatch.get("image_id") == identity.get("image_id")
        and claim.get("container_id") == container_id
        and claim.get("task_id") == key
        and claim.get("phase") == "started"
        and process.get("slurm_job_id") == allocation.get("SLURM_JOB_ID")
        and process.get("host") == placement.get("node")
        and process.get("cpus") in expect_list(placement.get("worker_groups"), "worker groups")
        and Path(str(process.get("work"))).resolve() == directory.resolve(),
        f"{key}: dispatch/process ownership mismatch",
    )
    exit_code = expect_int(process.get("exit_code"), "process exit code")
    state = expect_str(attempt.get("status"), "attempt status")
    require(
        state in {"completed", "failed", "timeout", "cancelled"}
        and task.get("status") == stored.get("status") == terminal.get("status") == state
        and attempt.get("backend") == "singularity"
        and all(
            item.get("container_id") == container_id
            for item in (attempt, stored, terminal, cleanup)
        )
        and all(item.get("container_exit") == exit_code for item in (attempt, stored, terminal))
        and attempt.get("cleanup_complete") is True
        and cleanup.get("cleanup_complete") is True
        and cleanup.get("cleanup_status") == "removed"
        and attempt.get("log_status") == terminal.get("log_status") == "collected"
        and (directory / "container.log").is_file()
        and process.get("status") == "exited"
        and expect_int(process.get("pid"), "supervisor pid") > 0
        and bool(expect_str(process.get("token"), "supervisor token"))
        and bool(expect_str(process.get("boot"), "supervisor boot"))
        and process.get("group_reaped") is True
        and process.get("removed") is True,
        f"{key}: process terminal state or cleanup is unconfirmed",
    )
    if state == "cancelled":
        marker = read_object(directory / "cancel_requested")
        require(
            marker.get("container_id") == container_id, f"{key}: cancellation identity mismatch"
        )
    envelope = expect_dict(result.get("envelope"), "journal envelope")
    classified = classify_result(
        envelope, request=request, campaign_data_class="OPENEMS_PRELIMINARY"
    )
    require(
        dumps(envelope) == result.get("result_canonical")
        and envelope.get("attempt_id") == directory.name
        and envelope.get("data_origin") == identity.get("data_origin")
        and classified.kind == result.get("kind")
        and classified.objective_value == result.get("objective_value"),
        f"{key}: journal result identity or score mismatch",
    )
    if classified.kind == "accept":
        path = directory / "evaluation" / "result.json"
        parsed = parse_evaluator_result(path, expected_input, threads)
        require(
            state == "completed"
            and exit_code == 0
            and parsed.get("kind") == "success"
            and parsed.get("objective_value") == classified.objective_value
            and artifact_problem(path, path.parent) is None,
            f"{key}: accepted evaluator result differs from its evidence",
        )
    # This is written on observation of exit; older supervisors omit an exit timestamp.
    observed = (directory / "daemon_terminal.json").stat().st_mtime
    return container_id, state, exit_code, observed


def check_epoch(
    execution: Path,
    identity: Mapping[str, object],
    records: dict[str, tuple[dict[str, object], dict[str, object]]],
    baseline: Mapping[str, object],
) -> tuple[float, float, dict[str, tuple[str, int, float]]]:
    require(
        identity.get("identity_version") == 2
        and identity.get("backend") == "singularity"
        and identity.get("execution_kind") == "evaluator"
        and identity.get("data_origin") == "OPENEMS_PRELIMINARY",
        "unsupported recovery origin",
    )
    require(sha256_json(baseline) == identity.get("baseline_sha256"), "frozen baseline changed")
    check_frozen_source(execution, identity)
    state = read_object(execution / "state.json")
    require(
        state.get("status") in {"interrupted", "completed", "completed_with_failures"},
        "previous controller has no terminal state",
    )
    started = bound_time(state.get("started_at"), "controller start")
    finished = bound_time(state.get("finished_at"), "controller finish")
    require(started < finished, "invalid controller interval")
    rows = expect_dict(read_object(execution / "bridge.json")["requests"], "bridge requests")
    require(rows.keys() == records.keys(), "bridge requests do not match the epoch journal")
    tasks: dict[str, dict[str, object]] = {}
    for item in expect_list(state["tasks"], "controller tasks"):
        task = expect_dict(item, "controller task")
        key = expect_str(task.get("id"), "task ID")
        require(key not in tasks, "duplicate controller task")
        tasks[key] = task
    require(tasks.keys() == records.keys(), "controller tasks do not match the epoch journal")
    found: set[str] = set()
    outcomes: dict[str, tuple[str, int, float]] = {}
    for key, (request, result) in records.items():
        identifier, status, code, stamp = check_attempt(
            execution, identity, tasks[key], expect_dict(rows[key], key), request, result, baseline
        )
        require(identifier not in found, "process ID used by multiple attempts")
        found.add(identifier)
        outcomes[key] = (status, code, stamp)
    require(
        {p.name for p in (execution / ".singularity").glob("*")}
        == {f"{identifier}.json" for identifier in found}
        and {
            p.relative_to(execution / "cases").parts
            for p in (execution / "cases").glob("*/attempt-*")
        }
        == {(key, "attempt-001") for key in records},
        "unknown or missing process/attempt records; no signal sent",
    )
    return started, finished, outcomes


def recover(args: argparse.Namespace, drive: Callable[[AdaptiveSession], int]) -> int:
    guard_stopped = args.guard_stopped_job is not None
    old_job = args.guard_stopped_job if guard_stopped else args.preempted_job
    require(
        guard_stopped == (args.new_failure_limit is not None),
        "a new failure limit is required only for a failure guard stop",
    )
    require(
        not guard_stopped or not args.preempted_request,
        "failure guard recovery cannot exempt preemption requests",
    )
    run = Path(args.run).resolve()
    campaign = run / "campaign"
    with take_execution_lock(run / "execution" / ".lock", existing=True) as lock:
        executions = execution_epochs(run)
        previous = executions[-1]
        identities = [load_execution_identity(path) for path in executions]
        first, identity = identities[0], identities[-1]
        previous_allocation = expect_dict(identity.get("slurm_allocation"), "previous allocation")
        require(
            previous_allocation.get("SLURM_JOB_ID") == old_job,
            "prior job is not the latest execution; recovery already used or wrong job",
        )
        require(
            os.environ.get("SLURM_JOB_ID") != old_job,
            "continuation requires a new allocation",
        )
        placement = expect_dict(identity.get("cpu_placement"), "previous CPU placement")
        previous_node = expect_str(placement.get("node"), "previous execution node")

        journal = (campaign / "events.jsonl").read_bytes()
        require(journal.endswith(b"\n"), "journal has a partial tail")
        view = journal_view(campaign)
        require(
            view["integrity_error"] is None and view["pending"] == 0 and view["state"] == "running",
            "journal is not intact, unpaused and fully settled",
        )
        issued = expect_int(view["issued"], "issued")
        config = read_object(campaign / "config.json")
        budget = expect_int(config["budget"], "budget")
        require(0 < issued < budget, "no remaining attempts or no previous work")
        baseline = read_object(previous / "baseline.json")
        bindings = (
            "config_digest",
            "baseline_sha256",
            "campaign_id",
            "image_id",
            "source_sha256",
            "transport_sha256",
            "singularity_profile",
        )
        require(first.get("config_digest") == sha256_json(config), "frozen config changed")
        require(
            first.get("campaign_id") == config.get("campaign_id") and first.get("budget") == budget,
            "campaign ID or budget mismatch",
        )
        require(
            all(all(item.get(k) == first.get(k) for k in bindings) for item in identities),
            "historical epoch identity differs from the original",
        )
        problem = frozen_sif_problem(identity)
        require(problem is None, problem or "SIF mismatch")

        records = result_records(campaign)
        ordered = list(records)
        starts = [epoch_start(item) for item in identities] + [issued]
        require(starts[0] == 0 and starts == sorted(set(starts)), "invalid epoch journal ranges")
        checked = [
            check_epoch(
                path,
                old,
                {key: records[key] for key in ordered[starts[i] : starts[i + 1]]},
                baseline,
            )
            for i, (path, old) in enumerate(zip(executions, identities, strict=True))
        ]
        require(
            all(left[1] <= right[0] for left, right in zip(checked, checked[1:], strict=False)),
            "execution epochs overlap",
        )
        total_seconds = sum(finished - started for started, finished, _ in checked)
        start, finish, outcomes = checked[-1]
        accounting = preempted_accounting(
            expect_str(previous_allocation["SLURM_JOB_ID"], "frozen Slurm job ID"),
            node=previous_node.split(".")[0],
            controller_started=start,
            controller_finished=finish,
            expected_state="FAILED" if guard_stopped else "PREEMPTED",
        )
        exemptions: set[str] = set()
        for i, old in enumerate(identities[1:], 1):
            saved = expect_dict(old.get("continuation"), "previous continuation")
            recorded_bytes = expect_int(saved.get("journal_prefix_bytes"), "journal prefix length")
            prior = expect_list(saved.get("new_preemption_cancellations"), "preempted requests")
            require(
                saved.get("previous_execution_id") == identities[i - 1].get("execution_id")
                and saved.get("previous_identity_sha256")
                == digest(executions[i - 1] / "identity.json")
                and hashlib.sha256(journal[:recorded_bytes]).hexdigest()
                == saved.get("journal_prefix_sha256"),
                "historical continuation identity or journal prefix changed",
            )
            for raw in prior:
                key = expect_str(raw, "previous preemption request")
                require(
                    key in checked[i - 1][2] and key not in exemptions,
                    "invalid historical preemption exemption",
                )
                exemptions.add(key)
            require(
                saved.get("failure_guard_exemptions") == sorted(exemptions),
                "historical failure guard exemptions changed",
            )
        selected = cast(list[str], args.preempted_request)
        require(len(selected) == len(set(selected)), "duplicate preemption request IDs")
        for key in selected:
            require(key in outcomes, f"{key}: not in the preempted execution")
            state, code, stamp = outcomes[key]
            require(
                key in ordered[issued - len(selected) :]
                and key not in exemptions
                and code == 143
                and state in {"cancelled", "failed"}
                and records[key][1].get("kind") in {"failure", "cancel"}
                and abs(stamp - accounting["ended_at"]) <= PREEMPTION_WINDOW_SECONDS,
                f"{key}: no corroborated preemption cancellation (tail, exit 143, accounting time)",
            )
            exemptions.add(key)
        previous_failure_limit = identity.get("max_failed_evaluations")
        failure_limit = previous_failure_limit
        guard_count = unqualified_failure_count(campaign, exclude=frozenset(exemptions))
        stop: dict[str, object] | None = None
        if guard_stopped:
            stop = read_object(previous / "stop.json")
            prior_limit = expect_int(previous_failure_limit, "prior failure limit")
            active_count = expect_int(
                stop.get("failure_guard_count", stop.get("failed_evaluations")),
                "recorded failure guard count",
            )
            require(
                stop.get("max_failed_evaluations") == prior_limit
                and prior_limit <= active_count <= guard_count
                and stop.get("reason") == (
                    f"{active_count} terminated unqualified evaluations reached "
                    "max_failed_evaluations; new evaluations were not started"
                ),
                "prior execution did not stop at its recorded failure guard",
            )
            stopped = bound_time(stop.get("stopped_at"), "failure guard stop time")
            require(start <= stopped <= finish, "failure guard stop is outside controller interval")
            failure_limit = expect_int(args.new_failure_limit, "new failure limit")
            require(
                guard_count < failure_limit <= budget,
                "new failure limit must exceed the counted failures and fit the attempt budget",
            )
        if failure_limit is not None:
            failure_limit = expect_int(failure_limit, "failure limit")
            require(
                guard_count < failure_limit,
                "original failure guard is exhausted by non-exempt failures",
            )
        wall_limit = first.get("max_wall_seconds")
        remaining_wall = (
            None if wall_limit is None else (bound_time(wall_limit, "wall limit") - total_seconds)
        )
        require(
            remaining_wall is None or remaining_wall > 0, "original active wall guard exhausted"
        )

        epoch = run / "epochs" / f"epoch-{len(executions):04d}"
        execution = epoch / "execution"
        profile = expect_dict(identity.get("singularity_profile"), "frozen Singularity profile")
        resources = expect_dict(config.get("resources"), "campaign resources")
        runtime = SingularityRuntime(execution, profile, resources)
        executable = str(profile.get("executable", "singularity"))
        require(
            shutil.which(executable) is not None and shutil.which("taskset") is not None,
            "Singularity and taskset are required on the new allocation",
        )
        mode = execution_mode_problem(
            runtime, execution_kind="evaluator", data_origin="OPENEMS_PRELIMINARY", document=config
        )
        require(mode is None, mode or "solver execution is disabled")
        require(
            read_object(campaign / "snapshot.json").get("event_count")
            == len(read_events(campaign)),
            "snapshot is not settled at the journal tip",
        )
        open_campaign(campaign)  # Also checks optimizer source, versions and the replay snapshot.
        require(
            (campaign / "events.jsonl").read_bytes() == journal,
            "journal changed during evidence validation",
        )
        audit: dict[str, object] = {
            "prior_issued": issued,
            "remaining_attempts": budget - issued,
            "previous_execution_id": identity["execution_id"],
            "previous_identity_sha256": digest(previous / "identity.json"),
            "previous_job": accounting,
            "journal_prefix_bytes": len(journal),
            "journal_prefix_sha256": hashlib.sha256(journal).hexdigest(),
            "prior_active_seconds": total_seconds,
            "failure_guard_exemptions": sorted(exemptions),
            "new_preemption_cancellations": selected,
            "preemption_evidence": {
                key: {
                    "attempt_status": outcomes[key][0],
                    "exit_code": outcomes[key][1],
                    "terminal_observed_at": outcomes[key][2],
                }
                for key in selected
            },
            "journal_failed_before": view["failed_or_ineligible"],
            "failure_guard_count_before": guard_count,
            "original_wall_limit": wall_limit,
            "remaining_wall_seconds": remaining_wall,
            "failure_limit": failure_limit,
        }
        if guard_stopped:
            audit["failure_guard_override"] = {
                "previous_limit": previous_failure_limit,
                "new_limit": failure_limit,
                "previous_stop": stop,
            }
        print(
            json.dumps(
                audit | {"execution": str(execution), "cpu_placement": runtime.placement}, indent=2
            ),
            flush=True,
        )
        if args.dry_run:
            return 0
        shutil.copytree(previous.parent / "source", epoch / "source")
        gateway = SingularityGateway(
            runtime,
            source_dir=epoch / "source",
            campaign_id=str(config["campaign_id"]),
            image_id=str(identity["image_id"]),
            execution_kind="evaluator",
            source_sha256=str(identity["source_sha256"]),
            memory=str(identity["memory"]),
            cpus=expect_int(identity["cpus"], "cpus"),
            omp_threads=expect_int(identity["omp_threads"], "omp_threads"),
            case_timeout=bound_time(identity["case_timeout"], "case timeout"),
            reference_timeout=bound_time(identity["reference_timeout"], "reference timeout"),
            silicon_timeout=bound_time(identity["silicon_timeout"], "silicon timeout"),
        )
        session = prepare_execution(
            campaign,
            execution,
            baseline,
            data_origin="OPENEMS_PRELIMINARY",
            gateway=gateway,
            max_wall_seconds=remaining_wall,
            max_failed_evaluations=failure_limit,
            continuation=audit,
            execution_lock=lock,
        )
        try:
            return drive(session)
        finally:
            if not lock.closed:
                session.close()
