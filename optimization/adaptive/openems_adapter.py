"""Stage wrapper around the existing openEMS preparation, build, run, and compare tools.

This module does not solve Maxwell's equations. ``plan_commands`` only prints
the argv that would be used. ``run_staged_evaluation`` is the testable stage
machine: tests inject an executor. The CLI does not enable real execution.

TODO(Atharva): confirm the container image, bind mounts, and whether that image
contains Python as well as Octave.
TODO(Atharva): automatic convergence and reference/silicon pair checks beyond
the subset currently asserted in compare_slot.m.
TODO(Nick): approved geometry bounds, material model, and objective component.
TODO(Chenchen): launch this stage machine inside a real allocation. Do not invent
SLURM_CPUS_PER_TASK here; a test fixture may pass it only through ``env_overrides``.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Protocol, cast

from adaptive.contract import read_execution, read_openems_metrics
from adaptive.errors import CampaignError, PreflightError, RealExecutionDisabled, ResultRejected
from adaptive.serialize import (
    expect_dict,
    expect_finite,
    expect_int,
    expect_list,
    read_json,
    sha256_file,
    sha256_json,
    write_json,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
PREPARE_SCRIPT = REPO_ROOT / "scripts" / "prepare_slot.py"
RUN_SCRIPT = REPO_ROOT / "scripts" / "run_slot.py"
BUILD_SCRIPT = REPO_ROOT / "scripts" / "build_slot.m"
COMPARE_SCRIPT = REPO_ROOT / "scripts" / "compare_slot.m"
LEGACY_MODEL = "slot_case.m"


# The argv ``--timeout-seconds`` value is the solver deadline. The executor
# receives that deadline plus this grace so a timeout handler inside the
# runner can write execution.json before the outer wait expires. A
# TimeoutExpired after the grace is terminal: this wrapper does not retry
# and does not invent a missing execution record.
OUTER_TIMEOUT_GRACE_SECONDS = 5
# After SIGTERM, descendants that ignore that signal are SIGKILL'd. The wait
# is bounded so a pipe inherited by a survivor cannot stall collection.
OWNED_GROUP_GRACE_SECONDS = 0.25


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False


@dataclass(frozen=True)
class PlannedCommand:
    stage: str
    argv: tuple[str, ...]
    cwd: str | None
    note: str


class StageExecutor(Protocol):
    def run(
        self,
        argv: Sequence[str],
        cwd: str | None,
        env: Mapping[str, str] | None,
        timeout: float | None,
    ) -> CommandResult: ...


class SubprocessExecutor:
    """Production executor. Not used by the CLI in this release.

    A timeout starts a new session and collects that session only. The caller's
    process group is not signaled. Descendants of the timed-out command are
    terminated and reaped before this method returns.
    """

    def run(
        self,
        argv: Sequence[str],
        cwd: str | None,
        env: Mapping[str, str] | None,
        timeout: float | None,
    ) -> CommandResult:
        if timeout is None:
            completed = subprocess.run(
                list(argv),
                cwd=cwd,
                env=None if env is None else dict(env),
                capture_output=True,
                text=True,
                check=False,
            )
            return CommandResult(completed.returncode, completed.stdout, completed.stderr)
        process = subprocess.Popen(
            list(argv),
            cwd=cwd,
            env=None if env is None else dict(env),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        # start_new_session makes this child the leader of a new group whose id
        # is its pid. Remember that id even if the leader exits first.
        owned_group = process.pid
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            _reap_owned_group(owned_group, process)
            stdout, stderr = _drain_pipes(process)
            detail = f"{stderr or ''}\nprocess group collected after timeout".strip()
            return CommandResult(124, stdout or "", detail, timed_out=True)
        # The leader can exit while a descendant is still in the owned group.
        _reap_owned_group(owned_group, process)
        returncode = process.returncode if process.returncode is not None else 1
        return CommandResult(returncode, stdout or "", stderr or "")


def _group_has_members(group: int) -> bool:
    """True when the owned group still has a process. Signal 0 does not kill.

    macOS can return EPERM for signal 0 on a session this process does not
    belong to, even when SIGTERM is allowed. Treat that as still present and
    let the real signal decide.
    """
    if group == os.getpgrp():
        return False
    try:
        os.killpg(group, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _reap_owned_group(group: int, process: subprocess.Popen[str]) -> None:
    """Stop every remaining member of the group created for this command.

    The leader's exit status is not enough: a child can ignore SIGTERM after
    the leader has already gone. This never signals the caller's process group.
    """
    if group == os.getpgrp():
        if process.poll() is None:
            process.kill()
            process.wait(timeout=1)
        return
    for signum in (signal.SIGTERM, signal.SIGKILL):
        if not _group_has_members(group):
            break
        try:
            os.killpg(group, signum)
        except ProcessLookupError:
            break
        deadline = time.monotonic() + OWNED_GROUP_GRACE_SECONDS
        while time.monotonic() < deadline:
            if process.poll() is None:
                try:
                    process.wait(timeout=0.05)
                except subprocess.TimeoutExpired:
                    pass
            if not _group_has_members(group):
                return
            time.sleep(0.02)
    if process.poll() is None:
        try:
            os.killpg(group, signal.SIGKILL)
        except ProcessLookupError:
            process.kill()
        try:
            process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=1)


def _drain_pipes(process: subprocess.Popen[str]) -> tuple[str, str]:
    """Read the leader's pipes without waiting on a descendant that held them."""
    try:
        stdout, stderr = process.communicate(timeout=1)
    except subprocess.TimeoutExpired:
        if process.poll() is None:
            process.kill()
        try:
            stdout, stderr = process.communicate(timeout=1)
        except subprocess.TimeoutExpired:
            return "", ""
    return stdout or "", stderr or ""


def _absolute_path(path: Path) -> Path:
    """Resolve a host path once. Does not create it."""
    if path.is_absolute():
        return path.resolve()
    return (Path.cwd() / path).resolve()


def _require_frozen_snapshot(
    campaign_root: Path,
    request: Mapping[str, object],
    baseline_path: Path,
    profile: Mapping[str, object],
) -> None:
    """Refuse a stage when the supplied model or resources leave the snapshot.

    This is a software identity check. It does not approve the physical model
    or decide that a solver has converged.
    """
    config_path = campaign_root / "config.json"
    provenance_path = campaign_root / "provenance.json"
    if not config_path.is_file() or not provenance_path.is_file():
        raise PreflightError("campaign snapshot is incomplete; no stage directory was created")
    config = expect_dict(read_json(config_path), "config")
    provenance = expect_dict(read_json(provenance_path), "provenance")
    digest = sha256_json(config)
    if digest != request.get("config_digest") or digest != provenance.get("config_digest"):
        raise PreflightError(
            "campaign config digest does not match the frozen request; "
            "no stage directory was created"
        )
    if sha256_file(config_path) != provenance.get("config_file_sha256"):
        raise PreflightError(
            "campaign config bytes do not match the stored snapshot; "
            "no stage directory was created"
        )
    if request.get("campaign_id") != config.get("campaign_id"):
        raise PreflightError("request campaign_id does not match the frozen config")
    if request.get("resources") != config.get("resources"):
        raise PreflightError("request resources do not match the frozen config")
    expected_baseline = config.get("baseline_sha256")
    if not isinstance(expected_baseline, str) or not baseline_path.is_file():
        raise PreflightError("frozen baseline SHA is missing; no stage directory was created")
    if sha256_file(baseline_path) != expected_baseline:
        raise PreflightError(
            "baseline content does not match the frozen campaign snapshot; "
            "a relocated copy is allowed only when the bytes match"
        )
    resources = expect_dict(config.get("resources"), "resources")
    frozen_threads = expect_int(resources.get("threads_per_evaluation"), "threads_per_evaluation")
    frozen_timeout = resources.get("timeout_seconds")
    if (
        isinstance(frozen_timeout, bool)
        or not isinstance(frozen_timeout, int)
        or frozen_timeout < 1
    ):
        raise PreflightError(
            "the frozen campaign has no positive timeout_seconds. "
            "This wrapper does not invent or override that deadline."
        )
    baseline = _load_baseline(baseline_path)
    numerics = expect_dict(baseline.get("numerics"), "numerics")
    baseline_threads = expect_int(numerics.get("threads"), "threads")
    if profile.get("threads") != frozen_threads or baseline_threads != frozen_threads:
        raise PreflightError(
            "thread count does not match the frozen campaign resources; "
            "no stage directory was created"
        )
    if profile.get("timeout_seconds") != frozen_timeout:
        raise PreflightError(
            "timeout_seconds does not match the frozen campaign resources. "
            "No timeout override is permitted, and no stage directory was created."
        )


BINDING_FIELDS = (
    "campaign_id",
    "request_id",
    "candidate_id",
    "input_digest",
    "config_digest",
    "parameters",
    "objective_name",
    "objective_definition",
)


def evaluate_request(
    *,
    request: Mapping[str, object],
    campaign_root: Path,
    baseline_path: Path,
    work_dir: Path,
    profile: Mapping[str, object],
    executor: StageExecutor,
    allow_execution: bool,
    env_overrides: Mapping[str, str] | None = None,
) -> dict[str, object]:
    """Run stages for one frozen request.

    Geometry comes from the request. The baseline file and the execution
    profile are checked against the campaign snapshot before any stage
    directory is created. A relocated baseline is accepted only when its bytes
    match the stored SHA-256. There is no timeout or thread override: both
    must equal the frozen ``resources`` block. Changed material, frequency,
    mesh, threads, or timeout is refused, and the reservation stays pending.
    """
    from adaptive.contract import require_request_fields

    require_request_fields(request)
    _require_frozen_snapshot(campaign_root, request, baseline_path, profile)
    parameters = expect_dict(request["parameters"], "parameters")
    geometry = {key: expect_finite(value, key) for key, value in parameters.items()}
    binding = {key: request[key] for key in BINDING_FIELDS}
    return run_staged_evaluation(
        baseline_path=baseline_path,
        geometry=geometry,
        work_dir=work_dir,
        profile=profile,
        executor=executor,
        allow_execution=allow_execution,
        env_overrides=env_overrides,
        binding=binding,
    )


def plan_commands(
    *,
    baseline_path: Path,
    geometry: Mapping[str, float],
    work_dir: Path,
    profile: Mapping[str, object],
) -> list[PlannedCommand]:
    """Return the stage commands. Does not create directories or call prepare."""
    baseline_path = _absolute_path(baseline_path)
    work_dir = _absolute_path(work_dir)
    _load_baseline(baseline_path)
    _validate_geometry_keys(baseline_path, geometry)
    _reject_unsafe_paths(work_dir, baseline_path)
    threads, timeout = _threads_and_timeout(profile, baseline_path)
    prepared = work_dir / "prepared"
    reference = prepared / "reference"
    silicon = prepared / "silicon"
    metrics = work_dir / "metrics.json"
    python = str(profile.get("host_python", "python3"))
    octave = str(profile.get("host_octave", "octave"))
    commands = [
        PlannedCommand(
            stage="prepare",
            argv=(
                python,
                str(PREPARE_SCRIPT),
                str(work_dir / "candidate_config.json"),
                str(prepared),
            ),
            cwd=str(REPO_ROOT),
            note="existing prepare_slot.py; writes input.json and params.m",
        ),
        PlannedCommand(
            stage="build_slot",
            argv=_octave(octave, _build_expression(prepared, profile), profile),
            cwd=str(REPO_ROOT),
            note="parameterized build_slot.m; not simulations/slot_case.m",
        ),
        PlannedCommand(
            stage="run_reference",
            argv=_maybe_container(
                (
                    python,
                    str(RUN_SCRIPT),
                    str(reference),
                    "--threads",
                    str(threads),
                    "--timeout-seconds",
                    str(timeout),
                ),
                profile,
            ),
            cwd=str(reference),
            note="first solver run; silicon starts only after this command returns",
        ),
        PlannedCommand(
            stage="run_silicon",
            argv=_maybe_container(
                (
                    python,
                    str(RUN_SCRIPT),
                    str(silicon),
                    "--threads",
                    str(threads),
                    "--timeout-seconds",
                    str(timeout),
                ),
                profile,
            ),
            cwd=str(silicon),
            note="second solver run",
        ),
        PlannedCommand(
            stage="compare_slot",
            argv=_octave(
                octave, _compare_expression(reference, silicon, metrics, profile), profile
            ),
            cwd=str(REPO_ROOT),
            note="extraction only after both executions produced E_slot.h5",
        ),
    ]
    for command in commands:
        if LEGACY_MODEL in " ".join(command.argv):
            raise CampaignError("refusing to plan the hardcoded slot_case.m path")
    return commands


def run_staged_evaluation(
    *,
    baseline_path: Path,
    geometry: Mapping[str, float],
    work_dir: Path,
    profile: Mapping[str, object],
    executor: StageExecutor,
    allow_execution: bool,
    env_overrides: Mapping[str, str] | None = None,
    binding: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Run prepare and the injected stage commands in a new directory.

    ``allow_execution`` only enables this stage machine. It is not physical
    approval and it is not a Slurm allocation. ``env_overrides`` is how tests
    supply a fake ``SLURM_CPUS_PER_TASK``; production calls leave it empty.
    """
    if not allow_execution:
        raise RealExecutionDisabled(
            "staged execution is off. Use plan_commands, or pass allow_execution "
            "only with an injected executor. The CLI does not do that."
        )
    baseline = _load_baseline(baseline_path)
    _validate_geometry_keys(baseline_path, geometry)
    _checked_threads, timeout = _threads_and_timeout(profile, baseline_path)
    del _checked_threads
    work_dir = _absolute_path(work_dir)
    baseline_path = _absolute_path(baseline_path)
    if work_dir.exists():
        raise CampaignError(f"{work_dir} already exists; refusing to reuse a partial evaluation")
    work_dir.mkdir(parents=True)
    if binding is not None:
        write_json(work_dir / "evaluation_binding.json", dict(binding))
    candidate = expect_dict(json.loads(json.dumps(baseline)), "candidate")
    geometry_block = expect_dict(candidate.get("geometry"), "geometry")
    for key, value in geometry.items():
        geometry_block[key] = value
    candidate["geometry"] = geometry_block
    config_path = work_dir / "candidate_config.json"
    config_path.write_text(json.dumps(candidate, indent=2) + "\n", encoding="utf-8")
    prepared = work_dir / "prepared"
    commands = plan_commands(
        baseline_path=baseline_path,
        geometry=geometry,
        work_dir=work_dir,
        profile=profile,
    )
    prepare = commands[0]
    prepare_result = _invoke(executor, prepare, None, None)
    if prepare_result.timed_out or prepare_result.returncode != 0:
        return _envelope(
            status="timeout" if prepare_result.timed_out else "prepare_failed",
            reason=_detail(prepare_result.stderr, prepare_result.stdout, "prepare"),
            work_dir=work_dir,
            commands=commands,
            extraction="skipped",
            timed_out=prepare_result.timed_out,
            binding=binding,
            diagnostics=_command_diagnostics(prepare, prepare_result, "prepare"),
        )
    build_result = _invoke(executor, commands[1], env_overrides, timeout)
    if build_result.timed_out or build_result.returncode != 0:
        return _envelope(
            status="timeout" if build_result.timed_out else "failed",
            reason=_detail(build_result.stderr, build_result.stdout, "build_slot failed"),
            work_dir=work_dir,
            commands=commands,
            extraction="skipped",
            timed_out=build_result.timed_out,
            binding=binding,
            diagnostics=_command_diagnostics(commands[1], build_result, "build_slot"),
        )
    reference = _run_solver(
        executor, commands[2], prepared / "reference", env_overrides, timeout
    )
    if _blocks_dependents(reference):
        return _stopped(
            outcome=reference,
            stage="run_reference",
            work_dir=work_dir,
            commands=commands,
            binding=binding,
            reference_status=reference.status,
            reference_exit_code=reference.returncode,
        )
    silicon = _run_solver(executor, commands[3], prepared / "silicon", env_overrides, timeout)
    if _blocks_dependents(silicon):
        return _stopped(
            outcome=silicon,
            stage="run_silicon",
            work_dir=work_dir,
            commands=commands,
            binding=binding,
            reference_status=reference.status,
            silicon_status=silicon.status,
            reference_exit_code=reference.returncode,
            silicon_exit_code=silicon.returncode,
        )
    reference_state = reference.status
    silicon_state = silicon.status
    extraction = "skipped"
    metrics = None
    comparable = (
        reference.returncode == 0
        and silicon.returncode == 0
        and not reference.timed_out
        and not silicon.timed_out
        and reference_state == "completed_unchecked"
        and silicon_state == "completed_unchecked"
    )
    if comparable:
        if (prepared / "reference" / "E_slot.h5").is_file() and (
            prepared / "silicon" / "E_slot.h5"
        ).is_file():
            compare = _invoke(executor, commands[4], env_overrides, timeout)
            if compare.timed_out or compare.returncode != 0:
                return _envelope(
                    status="timeout" if compare.timed_out else "failed",
                    reason=_detail(
                        compare.stderr,
                        compare.stdout,
                        "compare_timeout" if compare.timed_out else "compare_failed",
                    ),
                    work_dir=work_dir,
                    commands=commands,
                    extraction="compare_timeout" if compare.timed_out else "compare_failed",
                    reference_status=reference_state,
                    silicon_status=silicon_state,
                    reference_exit_code=reference.returncode,
                    silicon_exit_code=silicon.returncode,
                    timed_out=compare.timed_out,
                    binding=binding,
                    diagnostics=_command_diagnostics(commands[4], compare, "compare_slot"),
                )
            else:
                metrics_path = work_dir / "metrics.json"
                if metrics_path.is_file():
                    metrics = read_openems_metrics(metrics_path)
                    extraction = "metric_extraction_succeeded_not_approved"
                else:
                    extraction = "compare_did_not_write_metrics"
        else:
            extraction = "missing_field_output"
    auxiliary: dict[str, object] = {}
    if metrics is not None:
        auxiliary = {
            "field_cv": metrics.field_cv,
            "mean_field_enhancement_unaccepted": metrics.mean_field_enhancement,
            "metrics_data_class": metrics.data_class,
            "metrics_reason": metrics.reason,
        }
    status = (
        "preliminary_extracted"
        if extraction.startswith("metric_extraction")
        else "execution_incomplete"
    )
    return _envelope(
        status=status,
        reason=(
            "completed_unchecked is not convergence and optimization_ready stays false"
            if extraction.startswith("metric_extraction")
            else f"extraction {extraction}; reference={reference_state}; silicon={silicon_state}"
        ),
        work_dir=work_dir,
        commands=commands,
        extraction=extraction,
        auxiliary=auxiliary,
        reference_status=reference_state,
        silicon_status=silicon_state,
        reference_exit_code=reference.returncode,
        silicon_exit_code=silicon.returncode,
        timed_out=reference.timed_out or silicon.timed_out,
        binding=binding,
        diagnostics={
            "reference": _solver_diagnostics(reference, "run_reference"),
            "silicon": _solver_diagnostics(silicon, "run_silicon"),
        },
    )


@dataclass(frozen=True)
class SolverOutcome:
    status: str
    returncode: int | None
    timed_out: bool
    stderr: str
    stdout: str = ""
    argv: tuple[str, ...] = ()
    timeout_source: str | None = None


def tell_envelope(
    request: Mapping[str, object],
    stage: Mapping[str, object],
) -> dict[str, object]:
    """Turn a bound stage outcome into one preliminary tell envelope.

    The stage binding must already match this request. Identity is not copied
    from an unrelated request onto someone else's execution.
    """
    from adaptive.contract import require_request_fields

    require_request_fields(request)
    binding_raw = stage.get("binding")
    if not isinstance(binding_raw, dict):
        raise ResultRejected(
            "stage outcome is not bound to a request; the reservation stays pending"
        )
    binding = cast(dict[str, object], binding_raw)
    for key in BINDING_FIELDS:
        if binding.get(key) != request.get(key):
            raise ResultRejected(
                f"stage binding {key} does not match this request; the reservation stays pending"
            )
    stage_status = stage.get("status")
    timed_out = stage.get("timed_out") is True or stage_status == "timeout"
    if stage_status == "preliminary_extracted":
        result_status = "completed"
    elif timed_out:
        result_status = "timeout"
    else:
        result_status = "failed"
    auxiliary = stage.get("auxiliary")
    return {
        "auxiliary": auxiliary if isinstance(auxiliary, dict) else {},
        "campaign_id": request["campaign_id"],
        "candidate_id": request["candidate_id"],
        "config_digest": request["config_digest"],
        "convergence_checked": False,
        "data_class": "OPENEMS_PRELIMINARY",
        "input_digest": request["input_digest"],
        "objective_definition": request["objective_definition"],
        "objective_name": request["objective_name"],
        "objective_value": None,
        "optimization_ready": False,
        "parameters": request["parameters"],
        "provenance": {
            "bridge": "injected_stage_bridge",
            "convergence_evidence": "",
            "model_approved": False,
        },
        "raw_result": {
            "diagnostics": stage.get("diagnostics"),
            "extraction": stage.get("extraction"),
            "reason": stage.get("reason"),
            "reference_status": stage.get("reference_status"),
            "silicon_status": stage.get("silicon_status"),
            "stage_status": stage_status,
            "timeout_source": stage.get("timeout_source"),
            "work_dir": stage.get("work_dir"),
        },
        "reference_exit_code": stage.get("reference_exit_code"),
        "request_id": request["request_id"],
        "schema_version": 1,
        "silicon_exit_code": stage.get("silicon_exit_code"),
        "status": result_status,
        "timestamps": {"clock": "unknown", "completed": None, "started": None},
        "units": request["units"],
    }


def _run_solver(
    runner: StageExecutor,
    command: PlannedCommand,
    case_dir: Path,
    env_overrides: Mapping[str, str] | None,
    timeout: int,
) -> SolverOutcome:
    execution = case_dir / "execution.json"
    marker = case_dir / "runner_started.json"
    if execution.is_file():
        parsed = read_execution(execution)
        if parsed.status == "running":
            raise CampaignError(
                f"ambiguous partial evaluation in {case_dir}; not rerunning in place"
            )
        return _outcome_from_record(parsed.status, parsed.solver_exit_code, "")
    if marker.is_file() and not execution.is_file():
        raise CampaignError(f"ambiguous partial evaluation in {case_dir}; not rerunning in place")
    result = _invoke(runner, command, env_overrides, timeout)
    if result.returncode == 127 and not execution.is_file():
        return SolverOutcome(
            "launch_error",
            result.returncode,
            False,
            result.stderr,
            result.stdout,
            command.argv,
            None,
        )
    if result.timed_out:
        return SolverOutcome(
            "timeout",
            result.returncode,
            True,
            result.stderr,
            result.stdout,
            command.argv,
            "outer_timeout",
        )
    if not execution.is_file():
        status = "solver_failed" if result.returncode != 0 else "missing_execution_record"
        return SolverOutcome(
            status, result.returncode, False, result.stderr, result.stdout, command.argv
        )
    parsed = read_execution(execution)
    if result.returncode != 0 and parsed.status == "completed_unchecked":
        return SolverOutcome(
            "contradictory_execution",
            result.returncode,
            False,
            result.stderr or "nonzero exit contradicts completed_unchecked",
            result.stdout,
            command.argv,
            None,
        )
    return _outcome_from_record(
        parsed.status,
        result.returncode,
        result.stderr,
        result.stdout,
        command.argv,
    )


def _outcome_from_record(
    status: str,
    returncode: int | None,
    stderr: str,
    stdout: str = "",
    argv: tuple[str, ...] = (),
) -> SolverOutcome:
    if status == "timeout":
        return SolverOutcome("timeout", returncode, True, stderr, stdout, argv, "execution_record")
    if status == "completed_unchecked" and returncode not in {None, 0}:
        return SolverOutcome(
            "contradictory_execution", returncode, False, stderr, stdout, argv, None
        )
    return SolverOutcome(status, returncode, False, stderr, stdout, argv, None)


def _invoke(
    runner: StageExecutor,
    command: PlannedCommand,
    env_overrides: Mapping[str, str] | None,
    deadline: int | None,
) -> CommandResult:
    outer = None if deadline is None else deadline + OUTER_TIMEOUT_GRACE_SECONDS
    try:
        return runner.run(
            command.argv,
            command.cwd,
            None if env_overrides is None else dict(env_overrides),
            outer,
        )
    except subprocess.TimeoutExpired as exc:
        stdout = exc.stdout if isinstance(exc.stdout, str) else ""
        stderr = exc.stderr if isinstance(exc.stderr, str) else ""
        detail = stderr or (
            f"TimeoutExpired after outer wait {outer}s; runner deadline was {deadline}s. "
            "The child was not retried and no execution evidence was invented."
        )
        return CommandResult(124, stdout, detail, timed_out=True)
    except OSError as exc:
        return CommandResult(127, "", f"OSError: {exc}", timed_out=False)


def _envelope(
    *,
    status: str,
    reason: str,
    work_dir: Path,
    commands: Sequence[PlannedCommand],
    extraction: str,
    auxiliary: dict[str, object] | None = None,
    reference_status: str | None = None,
    silicon_status: str | None = None,
    reference_exit_code: int | None = None,
    silicon_exit_code: int | None = None,
    timed_out: bool = False,
    binding: Mapping[str, object] | None = None,
    diagnostics: dict[str, object] | None = None,
    timeout_source: str | None = None,
) -> dict[str, object]:
    return {
        "auxiliary": auxiliary or {},
        "binding": None if binding is None else dict(binding),
        "commands": [{"argv": list(item.argv), "stage": item.stage} for item in commands],
        "data_class": "OPENEMS_PRELIMINARY",
        "diagnostics": diagnostics or {},
        "extraction": extraction,
        "objective_value": None,
        "optimization_ready": False,
        "reason": reason,
        "reference_exit_code": reference_exit_code,
        "reference_status": reference_status,
        "silicon_exit_code": silicon_exit_code,
        "silicon_status": silicon_status,
        "status": status,
        "timed_out": timed_out,
        "timeout_source": timeout_source,
        "validation_state": extraction,
        "work_dir": str(work_dir),
    }


def _blocks_dependents(outcome: SolverOutcome) -> bool:
    return outcome.timed_out or outcome.status in {
        "contradictory_execution",
        "launch_error",
        "timeout",
    }


def _detail(stderr: str, stdout: str, fallback: str) -> str:
    return stderr or stdout or fallback


def _command_diagnostics(
    command: PlannedCommand,
    result: CommandResult,
    stage: str,
) -> dict[str, object]:
    return {
        "argv": list(command.argv),
        "returncode": result.returncode,
        "stage": stage,
        "stderr": result.stderr,
        "stdout": result.stdout,
        "timed_out": result.timed_out,
    }


def _solver_diagnostics(outcome: SolverOutcome, stage: str) -> dict[str, object]:
    return {
        "argv": list(outcome.argv),
        "execution_status": outcome.status,
        "returncode": outcome.returncode,
        "stage": stage,
        "stderr": outcome.stderr,
        "stdout": outcome.stdout,
        "timeout_source": outcome.timeout_source,
    }


def _stopped(
    *,
    outcome: SolverOutcome,
    stage: str,
    work_dir: Path,
    commands: Sequence[PlannedCommand],
    binding: Mapping[str, object] | None,
    reference_status: str | None = None,
    silicon_status: str | None = None,
    reference_exit_code: int | None = None,
    silicon_exit_code: int | None = None,
) -> dict[str, object]:
    timed_out = outcome.timed_out or outcome.status == "timeout"
    return _envelope(
        status="timeout" if timed_out else "failed",
        reason=_detail(outcome.stderr, outcome.stdout, outcome.status),
        work_dir=work_dir,
        commands=commands,
        extraction="skipped",
        reference_status=reference_status,
        silicon_status=silicon_status,
        reference_exit_code=reference_exit_code,
        silicon_exit_code=silicon_exit_code,
        timed_out=timed_out,
        binding=binding,
        timeout_source=outcome.timeout_source,
        diagnostics=_solver_diagnostics(outcome, stage),
    )


def _load_baseline(path: Path) -> dict[str, object]:
    try:
        return expect_dict(read_json(path), "baseline")
    except CampaignError as exc:
        raise PreflightError("baseline config must be an object") from exc


def _validate_geometry_keys(path: Path, geometry: Mapping[str, float]) -> None:
    payload = _load_baseline(path)
    try:
        block = expect_dict(payload.get("geometry"), "geometry")
    except CampaignError as exc:
        raise PreflightError("baseline geometry section is missing") from exc
    for key in geometry:
        if key not in block:
            raise PreflightError(f"unknown geometry key {key}; refusing to ignore it")


def _threads_and_timeout(profile: Mapping[str, object], baseline_path: Path) -> tuple[int, int]:
    baseline = _load_baseline(baseline_path)
    try:
        numerics = expect_dict(baseline.get("numerics"), "numerics")
        baseline_threads = expect_int(numerics.get("threads"), "threads")
    except CampaignError as exc:
        raise PreflightError("baseline numerics.threads is missing") from exc
    profile_threads = profile.get("threads", baseline_threads)
    if profile_threads != baseline_threads:
        raise PreflightError(
            "thread counts disagree across the baseline, the runner argument, and the profile"
        )
    timeout = profile.get("timeout_seconds")
    if not isinstance(timeout, int) or isinstance(timeout, bool) or timeout < 1:
        raise PreflightError(
            "environment timeout_seconds must be a positive integer before execution"
        )
    return baseline_threads, timeout


def _reject_unsafe_paths(*paths: Path) -> None:
    for path in paths:
        text = str(path)
        if "'" in text or "\n" in text or "\r" in text:
            raise PreflightError(
                f"path {text!r} contains a quote or newline. "
                "Octave single-quote wrapping would be ambiguous, so this path is rejected."
            )


def _octave(octave: str, expression: str, profile: Mapping[str, object]) -> tuple[str, ...]:
    return _maybe_container((octave, "--eval", expression), profile)


def _build_expression(prepared: Path, profile: Mapping[str, object]) -> str:
    scripts = _map_path(PREPARE_SCRIPT.parent, profile)
    target = _map_path(prepared, profile)
    _reject_unsafe_paths(Path(scripts), Path(target))
    return f"addpath('{scripts}'); build_slot('{target}');"


def _compare_expression(
    reference: Path,
    silicon: Path,
    output: Path,
    profile: Mapping[str, object],
) -> str:
    scripts = _map_path(COMPARE_SCRIPT.parent, profile)
    reference_text = _map_path(reference, profile)
    silicon_text = _map_path(silicon, profile)
    output_text = _map_path(output, profile)
    _reject_unsafe_paths(
        Path(scripts),
        Path(reference_text),
        Path(silicon_text),
        Path(output_text),
    )
    return (
        f"addpath('{scripts}'); compare_slot('{reference_text}', "
        f"'{silicon_text}', '{output_text}');"
    )


def _container_enabled(profile: Mapping[str, object]) -> bool:
    runtime = profile.get("container_runtime")
    return isinstance(runtime, str) and bool(runtime)


def _map_path(path: Path, profile: Mapping[str, object]) -> str:
    text = str(path if path.is_absolute() else path.resolve())
    return _map_text(text, profile, required=_container_enabled(profile))


def _map_text(text: str, profile: Mapping[str, object], *, required: bool) -> str:
    canonical = str(Path(text).resolve())
    matches: list[tuple[int, str, str]] = []
    text_parts = PurePosixPath(canonical).parts
    for host, guest in _bind_pairs(profile):
        host_canonical = str(Path(host).resolve())
        host_parts = PurePosixPath(host_canonical).parts
        if text_parts[: len(host_parts)] == host_parts:
            matches.append((len(host_parts), host_canonical, guest))
    if not matches:
        if required:
            raise PreflightError(f"no container bind covers {text}")
        return text
    matches.sort(key=lambda item: item[0], reverse=True)
    best_length = matches[0][0]
    best = [item for item in matches if item[0] == best_length]
    if len(best) > 1:
        raise PreflightError(f"ambiguous container bind for {canonical}")
    _length, host, guest = best[0]
    suffix = canonical[len(host) :]
    if suffix and not suffix.startswith("/"):
        raise PreflightError(f"container bind {host} does not cover {canonical}")
    return guest + suffix


def _maybe_container(argv: tuple[str, ...], profile: Mapping[str, object]) -> tuple[str, ...]:
    if not _container_enabled(profile):
        return argv
    image = profile.get("container_image")
    if not isinstance(image, str) or not image:
        raise PreflightError("container_runtime is set but container_image is missing")
    host_python = str(profile.get("host_python", "python3"))
    host_octave = str(profile.get("host_octave", "octave"))
    translated = tuple(
        _translate_argument(argument, profile, host_python, host_octave) for argument in argv
    )
    runtime = str(profile.get("container_runtime"))
    wrapped = [runtime, "exec"]
    for host, guest in _bind_pairs(profile):
        wrapped.extend(["--bind", f"{host}:{guest}"])
    wrapped.append(image)
    wrapped.extend(translated)
    return tuple(wrapped)


def _translate_argument(
    argument: str,
    profile: Mapping[str, object],
    host_python: str,
    host_octave: str,
) -> str:
    if argument == host_python:
        guest = profile.get("container_python")
        if not isinstance(guest, str) or not guest:
            raise PreflightError(
                "container_python is unconfirmed; the host virtualenv is not used inside the image"
            )
        return guest
    if argument == host_octave:
        guest = profile.get("container_octave")
        if not isinstance(guest, str) or not guest:
            raise PreflightError(
                "container_octave is unconfirmed; the host Octave binary is not used in the image"
            )
        return guest
    if argument.startswith("--") or _is_plain_number(argument) or not argument.startswith("/"):
        return argument
    return _map_text(argument, profile, required=True)


def _is_plain_number(argument: str) -> bool:
    try:
        float(argument)
    except ValueError:
        return False
    return True


def _bind_pairs(profile: Mapping[str, object]) -> list[tuple[str, str]]:
    raw = profile.get("bind_mounts", [])
    if raw is None:
        return []
    try:
        items = expect_list(raw, "bind_mounts")
    except CampaignError as exc:
        raise PreflightError("bind_mounts must be a list of [host, guest] pairs") from exc
    pairs: list[tuple[str, str]] = []
    for item in items:
        try:
            pair = expect_list(item, "bind")
        except CampaignError as exc:
            raise PreflightError("bind_mounts entries must be [host, guest] lists") from exc
        if len(pair) != 2 or not isinstance(pair[0], str) or not isinstance(pair[1], str):
            raise PreflightError("bind_mounts entries must be two absolute path strings")
        host = _normalize_bind(pair[0])
        guest = _normalize_bind(pair[1])
        if not host.startswith("/") or not guest.startswith("/"):
            raise PreflightError("bind mounts must be absolute paths")
        if any(mark in host or mark in guest for mark in ("'", "\n", "\r")):
            raise PreflightError("bind mounts cannot contain quotes or newlines")
        pairs.append((host, guest))
    return pairs


def _normalize_bind(path: str) -> str:
    if len(path) > 1 and path.endswith("/"):
        return path.rstrip("/")
    return path
