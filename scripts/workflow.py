"""Prepare, run, and check one batch of slot-width jobs.

A run directory is the handoff between a laptop and the cluster. It keeps
the design list, the mode, the concurrency cap, the submission time, and
one folder per job. Physics rows stay in the original columns. Timing and
completeness live beside them.

Speedup and throughput use one clock, defined by COMPARISON_TIME_DEFINITION.
"""

import hashlib
import json
import math
import platform
import shutil
import socket
import time
import traceback
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TypedDict, cast

from hfss_adapter import HfssError, load_settings, refuse_fake, resolve_adapter
from run_one import (
    COLUMNS,
    ROOT,
    ResultRow,
    data_label_for,
    failed_row,
    format_row,
    read_slot_widths,
    run_one,
    write_rows,
)

SCHEMA_VERSION = 1
COMPARISON_TIME = "first_start_to_last_end"
COMPARISON_TIME_DEFINITION = (
    "Speedup and throughput use the time from the first job start to the last job end. "
    "That interval can still include waiting between jobs. "
    "The time from submission to the last job end is reported separately and is not used "
    "for speedup or throughput."
)
NOT_COMPUTABLE = "not_computable"
BASELINE_CONCURRENCY = 1
RUN_ID_MAX = 80


class WorkflowError(Exception):
    """The run directory cannot be prepared or read."""


@dataclass
class Execution:
    """Where a run was submitted and which per-job resources it requested.

    The comparison identity is the cluster, scheduler, partition, time limit,
    memory, and requested Python or HFSS environment. Hostname and the
    submit-machine Python are recorded so the run can be audited, and they
    stay out of that identity so two login nodes on one cluster still match.
    """

    cluster: str
    scheduler: str
    partition: str
    time_limit: str
    memory: str
    python_module: str
    venv: str
    hfss_module: str
    hostname: str
    submit_python: str

    def to_json(self) -> dict[str, str]:
        return {
            "cluster": self.cluster,
            "scheduler": self.scheduler,
            "partition": self.partition,
            "time_limit": self.time_limit,
            "memory": self.memory,
            "python_module": self.python_module,
            "venv": self.venv,
            "hfss_module": self.hfss_module,
            "hostname": self.hostname,
            "submit_python": self.submit_python,
        }


def local_execution() -> Execution:
    """A campaign started on this computer, with no scheduler resources."""
    return make_execution(cluster="local", scheduler="local")


def unspecified_execution() -> Execution:
    """Identity for a manifest written before execution was recorded."""
    return Execution(
        cluster="unspecified",
        scheduler="unspecified",
        partition="",
        time_limit="",
        memory="",
        python_module="",
        venv="",
        hfss_module="",
        hostname="",
        submit_python="",
    )


def make_execution(
    *,
    cluster: str,
    scheduler: str,
    partition: str = "",
    time_limit: str = "",
    memory: str = "",
    python_module: str = "",
    venv: str = "",
    hfss_module: str = "",
) -> Execution:
    """Build an execution record from the submit command."""
    return Execution(
        cluster=_execution_text(cluster, "cluster", required=True),
        scheduler=_execution_text(scheduler, "scheduler", required=True),
        partition=_execution_text(partition, "partition", required=False),
        time_limit=_execution_text(time_limit, "time_limit", required=False),
        memory=_execution_text(memory, "memory", required=False),
        python_module=_execution_text(python_module, "python_module", required=False),
        venv=_execution_text(venv, "venv", required=False),
        hfss_module=_execution_text(hfss_module, "hfss_module", required=False),
        hostname=_execution_text(socket.gethostname(), "hostname", required=False),
        submit_python=_execution_text(platform.python_version(), "submit_python", required=False),
    )


def _execution_text(value: str, label: str, *, required: bool) -> str:
    if required and value == "":
        raise WorkflowError(f"{label} must be a non-empty string")
    if "\n" in value or "\r" in value or "," in value:
        raise WorkflowError(f"{label} must not contain commas or newlines")
    return value


@dataclass
class Manifest:
    schema_version: int
    run_id: str
    mode: str
    data_label: str
    concurrency: int
    timing_source: str
    submitted_at: str
    submitted_epoch: float
    source_design_list: str
    design_list: str
    design_list_sha256: str
    n_tasks: int
    slot_widths_mm: list[float]
    settings_sha256: str
    simulation_settings: dict[str, object]
    config_file: str
    execution: Execution
    comparison_time: str
    comparison_time_definition: str

    def to_json(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "run_id": self.run_id,
            "mode": self.mode,
            "data_label": self.data_label,
            "concurrency": self.concurrency,
            "timing_source": self.timing_source,
            "submitted_at": self.submitted_at,
            "submitted_epoch": self.submitted_epoch,
            "source_design_list": self.source_design_list,
            "design_list": self.design_list,
            "design_list_sha256": self.design_list_sha256,
            "n_tasks": self.n_tasks,
            "slot_widths_mm": list(self.slot_widths_mm),
            "settings_sha256": self.settings_sha256,
            "simulation_settings": self.simulation_settings,
            "config_file": self.config_file,
            "execution": self.execution.to_json(),
            "comparison_time": self.comparison_time,
            "comparison_time_definition": self.comparison_time_definition,
        }


@dataclass
class JobView:
    task_id: int
    job_id: str
    slot_width_mm: float
    present: bool
    status: str
    result_status: str
    started_at: str
    ended_at: str
    started_epoch: float | None
    ended_epoch: float | None
    error: str
    slurm_job_id: str
    data_label: str


@dataclass
class RunAssessment:
    run_dir: Path
    manifest: Manifest
    complete: bool
    reasons: list[str]
    rows: list[dict[str, str]]
    jobs: list[JobView]
    n_expected: int
    n_present: int
    n_ok: int
    n_failed: int
    n_missing: int
    n_duplicate: int
    submit_to_last_end_s: float | None
    first_start_to_last_end_s: float | None
    time_reasons: list[str]


@dataclass
class TaskOutcome:
    return_code: int
    message: str
    task_id: int


class ParsedMeta(TypedDict):
    status: str
    started_at: str
    ended_at: str
    started_epoch: float | None
    ended_epoch: float | None
    error: str
    slurm_job_id: str
    data_label: str


def prepare_run(
    *,
    run_id: str,
    mode: str,
    concurrency: int,
    design_list: Path,
    config: Path | None = None,
    runs_root: Path | None = None,
    timing_source: str = "wall_clock",
    submitted_epoch: float | None = None,
    source_label: str | None = None,
    execution: Execution | None = None,
) -> Path:
    """Copy the inputs into a new run directory and write manifest.json.

    An existing run id is left untouched. HFSS mode checks that a config and
    its adapter file exist, then stops if they do not. It does not create a
    fake run instead.
    """
    run_name = check_run_id(run_id)
    mode_name = check_mode(mode)
    workers = check_concurrency(concurrency)
    if timing_source not in {"wall_clock", "synthetic"}:
        raise WorkflowError("timing_source must be wall_clock or synthetic")
    if mode_name == "fake" and config is not None:
        raise WorkflowError("config is only used with hfss mode")
    if mode_name == "hfss" and config is None:
        raise WorkflowError(refuse_fake("hfss mode requires a config file"))

    design_path = design_list.resolve()
    widths = read_slot_widths(design_path)
    _require_unique_widths(widths, design_path)
    config_path = None if config is None else config.resolve()
    if mode_name == "hfss":
        _require_hfss_config(config_path)

    root = (ROOT / "runs" if runs_root is None else runs_root).resolve()
    run_dir = (root / run_name).resolve()
    if run_dir.parent != root:
        raise WorkflowError("run id must not contain a path")
    if run_dir.exists():
        raise WorkflowError(f"run directory already exists: {run_dir}")
    staging = root / f"{run_name}.partial"
    if staging.exists():
        raise WorkflowError(f"partial run directory already exists: {staging}")

    epoch = time.time() if submitted_epoch is None else submitted_epoch
    try:
        staging.mkdir(parents=True)
        (staging / "jobs").mkdir()
        design_copy = staging / "design_list.csv"
        shutil.copyfile(design_path, design_copy)
        copied_widths = read_slot_widths(design_copy)
        config_file = ""
        if mode_name == "hfss":
            if config_path is None:
                raise WorkflowError(refuse_fake("hfss mode requires a config file"))
            shutil.copyfile(config_path, staging / "config.json")
            config_file = "config.json"
            settings = load_settings(staging / "config.json")
        else:
            settings = {"mode": "fake"}
        manifest = _build_manifest(
            run_id=run_name,
            mode=mode_name,
            concurrency=workers,
            timing_source=timing_source,
            submitted_epoch=epoch,
            source_design_list=design_path.as_posix() if source_label is None else source_label,
            design_bytes=design_copy.read_bytes(),
            widths=copied_widths,
            settings=settings,
            config_file=config_file,
            execution=local_execution() if execution is None else execution,
        )
        _write_json(staging / "manifest.json", manifest.to_json())
        staging.rename(run_dir)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return run_dir


def execute_task(run_dir: Path, task_id: int) -> TaskOutcome:
    """Run one design from a prepared directory and always leave a job record."""
    manifest = load_manifest(run_dir / "manifest.json")
    count = len(manifest.slot_widths_mm)
    if task_id < 1 or task_id > count:
        raise WorkflowError(f"task {task_id} is outside 1..{count} for {run_dir}")
    width = manifest.slot_widths_mm[task_id - 1]
    job_dir = job_directory(run_dir, task_id)
    job_dir.mkdir(parents=True, exist_ok=True)
    work_dir = job_dir / "work"
    work_dir.mkdir(parents=True, exist_ok=True)
    started = time.time()
    config_path = _config_path(run_dir, manifest)
    _write_json(
        job_dir / "meta.json",
        _job_payload(
            manifest,
            task_id,
            width,
            status="running",
            result_status="",
            started_epoch=started,
            ended_epoch=None,
            error="",
        ),
    )
    (job_dir / "log.txt").write_text(
        _log_header(manifest, task_id, width, started, config_path, work_dir),
        encoding="utf-8",
    )
    trace = ""
    try:
        row = run_one(width, mode=manifest.mode, config=config_path, work_dir=work_dir)
    except Exception as exc:
        trace = traceback.format_exc()
        message = f"{type(exc).__name__}: {exc}"
        if manifest.mode == "hfss":
            message = refuse_fake(message)
        row = failed_row(width, message)
    ended = time.time()
    write_rows(job_dir / "result.csv", [row])
    status = "error" if row["status"] == "ERROR" else "ok"
    _write_json(
        job_dir / "meta.json",
        _job_payload(
            manifest,
            task_id,
            width,
            status=status,
            result_status=str(row["status"]),
            started_epoch=started,
            ended_epoch=ended,
            error=str(row["error"]),
        ),
    )
    with (job_dir / "log.txt").open("a", encoding="utf-8") as handle:
        handle.write(_log_footer(row, started, ended))
        if trace:
            handle.write(trace)
            if not trace.endswith("\n"):
                handle.write("\n")
    elapsed = ended - started
    message = (
        f"task {task_id}: slot {format_number(width)} mm took {elapsed:.3f} s | {row['status']}"
    )
    if row["error"]:
        message += f" | {row['error']}"
    return TaskOutcome(0 if status == "ok" else 1, message, task_id)


def collect_run(run_dir: Path) -> RunAssessment:
    """Check job records against the design list and refresh the merged table.

    Missing, duplicate, and failed jobs stay visible. A shorter table is not
    treated as a finished experiment. Rows that do exist are kept.
    """
    manifest_path = run_dir / "manifest.json"
    if not manifest_path.is_file():
        raise WorkflowError(f"manifest not found: {manifest_path}")
    manifest = load_manifest(manifest_path)
    reasons: list[str] = []
    rows: list[dict[str, str]] = []
    jobs: list[JobView] = []
    folders, extra_reasons = _scan_job_folders(run_dir, manifest)
    reasons.extend(extra_reasons)
    expected_status = "FAKE" if manifest.mode == "fake" else "OK"

    for task_id, width in enumerate(manifest.slot_widths_mm, start=1):
        folder = folders.get(task_id)
        if folder is None:
            reasons.append(f"missing task {task_id} (slot {format_number(width)} mm)")
            jobs.append(_missing_job(manifest, task_id, width))
            continue
        view, parsed, job_reasons = _read_job(folder, manifest, task_id, width, expected_status)
        jobs.append(view)
        reasons.extend(job_reasons)
        rows.extend(parsed)

    duplicate_widths = _duplicate_widths(rows)
    for width in duplicate_widths:
        reasons.append(f"duplicate results for slot {width} mm")
    n_expected = len(manifest.slot_widths_mm)
    n_missing = sum(1 for job in jobs if not job.present)
    n_ok = sum(1 for job in jobs if job.status == "ok" and job.result_status == expected_status)
    n_present = n_expected - n_missing
    n_failed = n_present - n_ok
    complete = (
        n_ok == n_expected
        and n_missing == 0
        and not duplicate_widths
        and not extra_reasons
        and not any("does not match" in reason for reason in reasons)
        and not any("unexpected" in reason for reason in reasons)
    )
    submit_span, first_span, time_reasons = _spans(manifest, jobs)
    assessment = RunAssessment(
        run_dir=run_dir,
        manifest=manifest,
        complete=complete,
        reasons=reasons,
        rows=rows,
        jobs=jobs,
        n_expected=n_expected,
        n_present=n_present,
        n_ok=n_ok,
        n_failed=n_failed,
        n_missing=n_missing,
        n_duplicate=len(duplicate_widths),
        submit_to_last_end_s=submit_span,
        first_start_to_last_end_s=first_span,
        time_reasons=time_reasons,
    )
    write_rows(run_dir / "sweep.csv", rows)
    _write_json(run_dir / "collection.json", _collection_payload(assessment))
    return assessment


def write_timed_run(
    *,
    runs_root: Path,
    run_id: str,
    concurrency: int,
    widths: list[float],
    job_seconds: float,
    queue_seconds: float,
    submitted_epoch: float,
    skip_tasks: set[int] | None = None,
    fail_tasks: set[int] | None = None,
    drop_start_tasks: set[int] | None = None,
) -> Path:
    """Write a fake run whose clocks follow a known schedule.

    Timing is marked synthetic so it is not mixed with wall-clock runs.
    Field values still come from the placeholder model and stay marked FAKE.
    """
    if job_seconds <= 0:
        raise WorkflowError("job_seconds must be positive")
    if queue_seconds < 0:
        raise WorkflowError("queue_seconds cannot be negative")
    skipped = set[int]() if skip_tasks is None else skip_tasks
    failed = set[int]() if fail_tasks is None else fail_tasks
    drop_start = set[int]() if drop_start_tasks is None else drop_start_tasks
    runs_root.mkdir(parents=True, exist_ok=True)
    staging_list = runs_root / f".{run_id}.widths.csv"
    try:
        _write_width_csv(staging_list, widths)
        run_dir = prepare_run(
            run_id=run_id,
            mode="fake",
            concurrency=concurrency,
            design_list=staging_list,
            runs_root=runs_root,
            timing_source="synthetic",
            submitted_epoch=submitted_epoch,
            source_label="synthetic",
        )
    finally:
        staging_list.unlink(missing_ok=True)

    manifest = load_manifest(run_dir / "manifest.json")
    for task_id, width in enumerate(manifest.slot_widths_mm, start=1):
        if task_id in skipped:
            continue
        wave = (task_id - 1) // manifest.concurrency
        start = submitted_epoch + queue_seconds + wave * job_seconds
        end = start + job_seconds
        started_epoch = None if task_id in drop_start else start
        if task_id in failed:
            row = failed_row(width, "injected failure")
        else:
            row = run_one(width, mode="fake")
        _write_finished_job(
            run_dir,
            manifest,
            task_id,
            width,
            row,
            started_epoch=started_epoch,
            ended_epoch=end,
        )
    return run_dir


def load_manifest(path: Path) -> Manifest:
    if not path.is_file():
        raise WorkflowError(f"manifest not found: {path}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise WorkflowError(f"manifest is not valid JSON: {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise WorkflowError(f"manifest must be a JSON object: {path}")
    manifest_json = cast(dict[str, object], payload)
    schema = _as_int(manifest_json.get("schema_version"), "schema_version")
    if schema != SCHEMA_VERSION:
        raise WorkflowError(f"unsupported manifest schema {schema} in {path}")
    mode = _as_str(manifest_json.get("mode"), "mode")
    check_mode(mode)
    data_label = _as_str(manifest_json.get("data_label"), "data_label")
    if data_label != data_label_for(mode):
        raise WorkflowError(f"manifest data_label {data_label!r} does not match mode {mode}")
    widths = _as_float_list(manifest_json.get("slot_widths_mm"), "slot_widths_mm")
    n_tasks = _as_int(manifest_json.get("n_tasks"), "n_tasks")
    if n_tasks != len(widths):
        raise WorkflowError("manifest task count does not match the design list")
    settings = manifest_json.get("simulation_settings")
    if not isinstance(settings, dict):
        raise WorkflowError("simulation_settings must be a JSON object")
    simulation_settings: dict[str, object] = {}
    for key, value in cast(dict[object, object], settings).items():
        if not isinstance(key, str):
            raise WorkflowError("simulation_settings has a non-string key")
        simulation_settings[key] = value
    return Manifest(
        schema_version=schema,
        run_id=_as_str(manifest_json.get("run_id"), "run_id"),
        mode=mode,
        data_label=data_label,
        concurrency=check_concurrency(_as_int(manifest_json.get("concurrency"), "concurrency")),
        timing_source=_timing_source(manifest_json.get("timing_source")),
        submitted_at=_as_str(manifest_json.get("submitted_at"), "submitted_at"),
        submitted_epoch=_as_float(manifest_json.get("submitted_epoch"), "submitted_epoch"),
        source_design_list=_as_str(manifest_json.get("source_design_list"), "source_design_list"),
        design_list=_as_str(manifest_json.get("design_list"), "design_list"),
        design_list_sha256=_as_str(manifest_json.get("design_list_sha256"), "design_list_sha256"),
        n_tasks=n_tasks,
        slot_widths_mm=widths,
        settings_sha256=_as_str(manifest_json.get("settings_sha256"), "settings_sha256"),
        simulation_settings=simulation_settings,
        config_file=_as_text(manifest_json.get("config_file"), "config_file"),
        execution=_load_execution(manifest_json.get("execution")),
        comparison_time=_as_str(manifest_json.get("comparison_time"), "comparison_time"),
        comparison_time_definition=_as_str(
            manifest_json.get("comparison_time_definition"),
            "comparison_time_definition",
        ),
    )


def job_directory(run_dir: Path, task_id: int) -> Path:
    return run_dir / "jobs" / f"{task_id:04d}"


def check_run_id(run_id: str) -> str:
    if not run_id or len(run_id) > RUN_ID_MAX:
        raise WorkflowError("run id must be 1 to 80 characters")
    allowed = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-")
    if run_id[0] not in set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"):
        raise WorkflowError("run id must start with a letter or digit")
    if any(character not in allowed for character in run_id):
        raise WorkflowError(
            "run id may contain only letters, digits, dots, underscores, and dashes"
        )
    return run_id


def check_mode(mode: str) -> str:
    if mode not in {"fake", "hfss"}:
        raise WorkflowError("mode must be fake or hfss")
    return mode


def check_concurrency(concurrency: int) -> int:
    if type(concurrency) is not int or concurrency < 1:
        raise WorkflowError("concurrency must be a positive integer")
    return concurrency


def format_metric(value: float | None) -> str:
    if value is None:
        return NOT_COMPUTABLE
    return format(value, ".10g")


def format_number(value: float) -> str:
    return format(value, ".10g")


def comparison_group(manifest: Manifest) -> str:
    """Group runs that may be compared.

    Local, Euler, and any other cluster stay apart. So do runs whose
    per-job partition, time limit, memory, or requested environment differ.
    """
    execution = manifest.execution
    raw = "\n".join(
        [
            manifest.mode,
            manifest.design_list_sha256,
            manifest.settings_sha256,
            manifest.timing_source,
            execution.cluster,
            execution.scheduler,
            execution.partition,
            execution.time_limit,
            execution.memory,
            execution.python_module,
            execution.venv,
            execution.hfss_module,
        ]
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def require_hfss_config(config_path: Path) -> None:
    """Stop when an HFSS config or its adapter file cannot be used.

    This does not create a run and does not substitute placeholder fields.
    """
    _require_hfss_config(config_path)


def _require_hfss_config(config_path: Path | None) -> None:
    if config_path is None:
        raise WorkflowError(refuse_fake("hfss mode requires a config file"))
    try:
        settings = load_settings(config_path)
        adapter_path, _function_name = resolve_adapter(settings)
    except HfssError as exc:
        raise WorkflowError(refuse_fake(str(exc))) from exc
    if not adapter_path.is_file():
        raise WorkflowError(refuse_fake(f"hfss adapter file not found: {adapter_path}"))


def _require_unique_widths(widths: list[float], path: Path) -> None:
    seen: set[float] = set()
    for width in widths:
        if width in seen:
            raise WorkflowError(f"design list {path} repeats slot width {format_number(width)} mm")
        seen.add(width)


def _build_manifest(
    *,
    run_id: str,
    mode: str,
    concurrency: int,
    timing_source: str,
    submitted_epoch: float,
    source_design_list: str,
    design_bytes: bytes,
    widths: list[float],
    settings: Mapping[str, object],
    config_file: str,
    execution: Execution,
) -> Manifest:
    canonical = json.dumps(settings, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return Manifest(
        schema_version=SCHEMA_VERSION,
        run_id=run_id,
        mode=mode,
        data_label=data_label_for(mode),
        concurrency=concurrency,
        timing_source=timing_source,
        submitted_at=_isoformat(submitted_epoch),
        submitted_epoch=submitted_epoch,
        source_design_list=source_design_list,
        design_list="design_list.csv",
        design_list_sha256=hashlib.sha256(design_bytes).hexdigest(),
        n_tasks=len(widths),
        slot_widths_mm=list(widths),
        settings_sha256=hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        simulation_settings=dict(settings),
        config_file=config_file,
        execution=execution,
        comparison_time=COMPARISON_TIME,
        comparison_time_definition=COMPARISON_TIME_DEFINITION,
    )


def _config_path(run_dir: Path, manifest: Manifest) -> Path | None:
    if manifest.mode != "hfss":
        return None
    if manifest.config_file == "":
        return None
    return run_dir / manifest.config_file


def _write_finished_job(
    run_dir: Path,
    manifest: Manifest,
    task_id: int,
    width: float,
    row: ResultRow,
    *,
    started_epoch: float | None,
    ended_epoch: float | None,
) -> None:
    job_dir = job_directory(run_dir, task_id)
    job_dir.mkdir(parents=True, exist_ok=True)
    write_rows(job_dir / "result.csv", [row])
    status = "error" if row["status"] == "ERROR" else "ok"
    _write_json(
        job_dir / "meta.json",
        _job_payload(
            manifest,
            task_id,
            width,
            status=status,
            result_status=str(row["status"]),
            started_epoch=started_epoch,
            ended_epoch=ended_epoch,
            error=str(row["error"]),
        ),
    )
    started_text = "" if started_epoch is None else _isoformat(started_epoch)
    ended_text = "" if ended_epoch is None else _isoformat(ended_epoch)
    elapsed = "not_computable"
    if started_epoch is not None and ended_epoch is not None:
        elapsed = format(ended_epoch - started_epoch, ".10g")
    log = (
        f"data_label={manifest.data_label}\n"
        f"mode={manifest.mode}\n"
        f"timing_source={manifest.timing_source}\n"
        f"task_id={task_id}\n"
        f"slot_width_mm={format_number(width)}\n"
        f"started_at={started_text}\n"
        f"ended_at={ended_text}\n"
        f"elapsed_s={elapsed}\n"
        f"status={row['status']}\n"
        f"error={row['error']}\n"
        f"{format_row(row)}\n"
    )
    (job_dir / "log.txt").write_text(log, encoding="utf-8")


def _job_payload(
    manifest: Manifest,
    task_id: int,
    width: float,
    *,
    status: str,
    result_status: str,
    started_epoch: float | None,
    ended_epoch: float | None,
    error: str,
) -> dict[str, object]:
    import os

    return {
        "schema_version": SCHEMA_VERSION,
        "job_id": f"{task_id:04d}",
        "task_id": task_id,
        "slot_width_mm": width,
        "status": status,
        "result_status": result_status,
        "started_at": "" if started_epoch is None else _isoformat(started_epoch),
        "ended_at": "" if ended_epoch is None else _isoformat(ended_epoch),
        "started_epoch": started_epoch,
        "ended_epoch": ended_epoch,
        "error": error,
        "slurm_job_id": os.environ.get("SLURM_JOB_ID", ""),
        "slurm_array_job_id": os.environ.get("SLURM_ARRAY_JOB_ID", ""),
        "slurm_array_task_id": os.environ.get("SLURM_ARRAY_TASK_ID", ""),
        "data_label": manifest.data_label,
    }


def _load_execution(value: object) -> Execution:
    if value is None:
        return unspecified_execution()
    if not isinstance(value, dict):
        raise WorkflowError("execution must be a JSON object")
    raw = cast(dict[object, object], value)
    loaded = {
        name: _stored_execution_text(raw, name)
        for name in (
            "cluster",
            "scheduler",
            "partition",
            "time_limit",
            "memory",
            "python_module",
            "venv",
            "hfss_module",
            "hostname",
            "submit_python",
        )
    }
    return Execution(
        cluster=_execution_text(loaded["cluster"], "execution.cluster", required=True),
        scheduler=_execution_text(loaded["scheduler"], "execution.scheduler", required=True),
        partition=loaded["partition"],
        time_limit=loaded["time_limit"],
        memory=loaded["memory"],
        python_module=loaded["python_module"],
        venv=loaded["venv"],
        hfss_module=loaded["hfss_module"],
        hostname=loaded["hostname"],
        submit_python=loaded["submit_python"],
    )


def _stored_execution_text(raw: dict[object, object], name: str) -> str:
    if name not in raw:
        raise WorkflowError(f"execution.{name} is missing")
    return _execution_text(
        _as_text(raw[name], f"execution.{name}"),
        f"execution.{name}",
        required=False,
    )


def _log_header(
    manifest: Manifest,
    task_id: int,
    width: float,
    started_epoch: float,
    config_path: Path | None,
    work_dir: Path,
) -> str:
    import os
    import sys

    config_text = "" if config_path is None else str(config_path)
    execution = manifest.execution
    return (
        f"data_label={manifest.data_label}\n"
        f"mode={manifest.mode}\n"
        f"timing_source={manifest.timing_source}\n"
        f"run_id={manifest.run_id}\n"
        f"task_id={task_id}\n"
        f"job_id={task_id:04d}\n"
        f"slot_width_mm={format_number(width)}\n"
        f"started_at={_isoformat(started_epoch)}\n"
        f"python={sys.executable}\n"
        f"cluster={execution.cluster}\n"
        f"scheduler={execution.scheduler}\n"
        f"partition={execution.partition}\n"
        f"time_limit={execution.time_limit}\n"
        f"memory={execution.memory}\n"
        f"work_dir={work_dir.resolve()}\n"
        f"config={config_text}\n"
        f"slurm_job_id={os.environ.get('SLURM_JOB_ID', '')}\n"
        f"slurm_array_job_id={os.environ.get('SLURM_ARRAY_JOB_ID', '')}\n"
        f"slurm_array_task_id={os.environ.get('SLURM_ARRAY_TASK_ID', '')}\n"
    )


def _log_footer(row: ResultRow, started_epoch: float, ended_epoch: float) -> str:
    return (
        f"ended_at={_isoformat(ended_epoch)}\n"
        f"elapsed_s={ended_epoch - started_epoch:.6f}\n"
        f"status={row['status']}\n"
        f"error={row['error']}\n"
        f"{format_row(row)}\n"
    )


def _scan_job_folders(
    run_dir: Path,
    manifest: Manifest,
) -> tuple[dict[int, Path], list[str]]:
    reasons: list[str] = []
    folders: dict[int, Path] = {}
    jobs_dir = run_dir / "jobs"
    if not jobs_dir.is_dir():
        return folders, ["jobs directory is missing"]
    expected = set(range(1, len(manifest.slot_widths_mm) + 1))
    for path in sorted(jobs_dir.iterdir()):
        if path.name.startswith("."):
            continue
        if not path.is_dir() or not path.name.isdigit():
            reasons.append(f"unexpected entry in jobs/: {path.name}")
            continue
        task_id = int(path.name)
        if f"{task_id:04d}" != path.name:
            reasons.append(f"unexpected job directory name {path.name}")
            continue
        if task_id not in expected:
            reasons.append(f"unexpected job directory {path.name}")
            continue
        if task_id in folders:
            reasons.append(f"duplicate job directory for task {task_id}")
            continue
        folders[task_id] = path
    return folders, reasons


def _read_job(
    folder: Path,
    manifest: Manifest,
    task_id: int,
    width: float,
    expected_status: str,
) -> tuple[JobView, list[dict[str, str]], list[str]]:
    reasons: list[str] = []
    meta_path = folder / "meta.json"
    result_path = folder / "result.csv"
    meta, meta_problem = _read_meta(meta_path, task_id)
    if meta_problem:
        reasons.append(meta_problem)
    parsed, result_problem = _read_result_file(result_path, task_id)
    if result_problem:
        reasons.append(result_problem)
    for row in parsed:
        try:
            reported = float(row["slot_width_mm"])
        except ValueError:
            reasons.append(f"task {task_id} result slot width is not a number")
            continue
        if not math.isclose(reported, width, rel_tol=0.0, abs_tol=1e-9):
            reasons.append(
                f"task {task_id} result slot width {row['slot_width_mm']} "
                f"does not match design list {format_number(width)} mm"
            )
    status = meta["status"] if meta is not None else "error"
    result_status = ""
    error = "" if meta is None else meta["error"]
    if len(parsed) == 1:
        result_status = parsed[0]["status"]
        if parsed[0]["error"]:
            error = parsed[0]["error"]
    if status == "running":
        reasons.append(f"task {task_id} did not finish (status running)")
    if result_status == "FAKE" and manifest.mode != "fake":
        reasons.append(f"task {task_id} is marked FAKE in hfss mode; fake fallback is not allowed")
    if result_status == "ERROR":
        detail = f": {error}" if error else ""
        reasons.append(f"failed task {task_id} (slot {format_number(width)} mm){detail}")
    elif result_status not in {"", expected_status}:
        reasons.append(f"task {task_id} result status {result_status!r} is not {expected_status}")

    success = (
        meta is not None
        and status == "ok"
        and len(parsed) == 1
        and result_status == expected_status
        and not any("does not match" in reason for reason in reasons)
    )
    view = JobView(
        task_id=task_id,
        job_id=f"{task_id:04d}",
        slot_width_mm=width,
        present=True,
        status="ok" if success else "error",
        result_status=result_status,
        started_at="" if meta is None else meta["started_at"],
        ended_at="" if meta is None else meta["ended_at"],
        started_epoch=None if meta is None else meta["started_epoch"],
        ended_epoch=None if meta is None else meta["ended_epoch"],
        error=error,
        slurm_job_id="" if meta is None else meta["slurm_job_id"],
        data_label=manifest.data_label if meta is None else meta["data_label"],
    )
    return view, parsed, reasons


def _read_meta(path: Path, task_id: int) -> tuple[ParsedMeta | None, str]:
    if not path.is_file():
        return None, f"task {task_id} is missing meta.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return None, f"task {task_id} meta.json is not valid JSON: {exc}"
    if not isinstance(payload, dict):
        return None, f"task {task_id} meta.json must be a JSON object"
    meta_json = cast(dict[str, object], payload)
    try:
        status = _as_str(meta_json.get("status"), "status")
        started = _as_optional_float(meta_json.get("started_epoch"), "started_epoch")
        ended = _as_optional_float(meta_json.get("ended_epoch"), "ended_epoch")
        error = meta_json.get("error", "")
        slurm_job_id = meta_json.get("slurm_job_id", "")
        data_label = meta_json.get("data_label", "")
        if not isinstance(error, str) or not isinstance(slurm_job_id, str):
            raise WorkflowError("job metadata fields have the wrong type")
        if not isinstance(data_label, str):
            raise WorkflowError("job metadata data_label has the wrong type")
        parsed = ParsedMeta(
            status=status,
            started_at=_as_optional_str(meta_json.get("started_at")),
            ended_at=_as_optional_str(meta_json.get("ended_at")),
            started_epoch=started,
            ended_epoch=ended,
            error=error,
            slurm_job_id=slurm_job_id,
            data_label=data_label,
        )
    except WorkflowError as exc:
        return None, f"task {task_id} meta.json is invalid: {exc}"
    return parsed, ""


def _read_result_file(path: Path, task_id: int) -> tuple[list[dict[str, str]], str]:
    if not path.is_file():
        return [], f"task {task_id} is missing result.csv"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        return [], f"task {task_id} result.csv could not be read: {exc}"
    import csv

    rows: list[dict[str, str]] = []
    reader = csv.DictReader(text.splitlines())
    if reader.fieldnames != COLUMNS:
        return [], f"task {task_id} result has unexpected columns {reader.fieldnames}"
    for record in reader:
        row: dict[str, str] = {}
        for column in COLUMNS:
            value = record.get(column)
            row[column] = "" if value is None else value
        rows.append(row)
    if len(rows) != 1:
        return rows, f"task {task_id} result has {len(rows)} rows; expected one"
    return rows, ""


def _missing_job(manifest: Manifest, task_id: int, width: float) -> JobView:
    return JobView(
        task_id=task_id,
        job_id=f"{task_id:04d}",
        slot_width_mm=width,
        present=False,
        status="missing",
        result_status="",
        started_at="",
        ended_at="",
        started_epoch=None,
        ended_epoch=None,
        error="missing",
        slurm_job_id="",
        data_label=manifest.data_label,
    )


def _duplicate_widths(rows: list[dict[str, str]]) -> list[str]:
    counts: dict[str, int] = {}
    for row in rows:
        key = row["slot_width_mm"]
        counts[key] = counts.get(key, 0) + 1
    return [key for key, count in counts.items() if count > 1]


def _spans(
    manifest: Manifest,
    jobs: list[JobView],
) -> tuple[float | None, float | None, list[str]]:
    reasons: list[str] = []
    starts: list[float] = []
    ends: list[float] = []
    missing_start = False
    missing_end = False
    for job in jobs:
        if not job.present:
            missing_start = True
            missing_end = True
            reasons.append(f"task {job.task_id} has no timing record")
            continue
        if job.started_epoch is None:
            missing_start = True
            reasons.append(f"task {job.task_id} is missing a start time")
        else:
            starts.append(job.started_epoch)
        if job.ended_epoch is None:
            missing_end = True
            reasons.append(f"task {job.task_id} is missing an end time")
        else:
            ends.append(job.ended_epoch)
        if (
            job.started_epoch is not None
            and job.ended_epoch is not None
            and job.ended_epoch < job.started_epoch
        ):
            reasons.append(f"task {job.task_id} ended before it started")
            missing_start = True
            missing_end = True
    submit_span: float | None = None
    first_span: float | None = None
    if not missing_end and ends:
        submit_span = max(ends) - manifest.submitted_epoch
        if submit_span <= 0:
            reasons.append("submission-to-last-end duration is not positive")
            submit_span = None
    if not missing_start and not missing_end and starts and ends and len(starts) == len(jobs):
        first_span = max(ends) - min(starts)
        if first_span <= 0:
            reasons.append("first-start-to-last-end duration is not positive")
            first_span = None
    return submit_span, first_span, reasons


def _collection_payload(assessment: RunAssessment) -> dict[str, object]:
    return {
        "schema_version": SCHEMA_VERSION,
        "run_id": assessment.manifest.run_id,
        "mode": assessment.manifest.mode,
        "data_label": assessment.manifest.data_label,
        "complete": assessment.complete,
        "expected_tasks": assessment.n_expected,
        "n_ok": assessment.n_ok,
        "n_failed": assessment.n_failed,
        "n_missing": assessment.n_missing,
        "n_duplicate": assessment.n_duplicate,
        "reasons": assessment.reasons,
        "comparison_time": COMPARISON_TIME,
        "comparison_time_definition": COMPARISON_TIME_DEFINITION,
        "submit_to_last_end_s": assessment.submit_to_last_end_s,
        "first_start_to_last_end_s": assessment.first_start_to_last_end_s,
        "time_reasons": assessment.time_reasons,
    }


def _write_width_csv(path: Path, widths: list[float]) -> None:
    lines = ["slot_width_mm", *[format_number(width) for width in widths]]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _write_json(path: Path, payload: Mapping[str, object]) -> None:
    path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=True) + "\n",
        encoding="utf-8",
    )


def _isoformat(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, UTC).isoformat()


def _timing_source(value: object) -> str:
    text = _as_str(value, "timing_source")
    if text not in {"wall_clock", "synthetic"}:
        raise WorkflowError("timing_source must be wall_clock or synthetic")
    return text


def _as_str(value: object, label: str) -> str:
    text = _as_text(value, label)
    if text == "":
        raise WorkflowError(f"{label} must be a non-empty string")
    return text


def _as_text(value: object, label: str) -> str:
    if not isinstance(value, str):
        raise WorkflowError(f"{label} must be a string")
    return value


def _as_optional_str(value: object) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise WorkflowError("expected a string")
    return value


def _as_int(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise WorkflowError(f"{label} must be an integer")
    return value


def _as_float(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise WorkflowError(f"{label} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise WorkflowError(f"{label} must be finite")
    return number


def _as_optional_float(value: object, label: str) -> float | None:
    if value is None:
        return None
    return _as_float(value, label)


def _as_float_list(value: object, label: str) -> list[float]:
    if not isinstance(value, list):
        raise WorkflowError(f"{label} must be a list")
    return [_as_float(item, label) for item in cast(list[object], value)]
