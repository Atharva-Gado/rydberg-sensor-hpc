"""Command implementations for python3 scripts/sweep.py.

demo runs on this computer. smoke and benchmark submit through Slurm and
never replace a failed HFSS run with placeholder fields. report reads run
directories that were handed back.
"""

from __future__ import annotations

import argparse
import csv
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from analyze_runs import main as analyze_main
from run_one import ROOT, TOTAL_WIDTH_MM, read_slot_widths
from workflow import (
    WorkflowError,
    collect_run,
    comparison_group,
    execute_task,
    format_number,
    load_manifest,
    make_execution,
    prepare_run,
    require_hfss_config,
)

_TIME = re.compile(r"^(?:\d+-)?\d+:\d{2}:\d{2}$")
_MEMORY = re.compile(r"^\d+[KMGT]?$")
_NAME = re.compile(r"^[A-Za-z0-9_.-]+$")
_MODULE = re.compile(r"^[A-Za-z0-9_./:+-]+$")
_EXAMPLES = (
    "examples:\n"
    "  python3 scripts/sweep.py demo\n"
    "  python3 scripts/sweep.py smoke --mode fake --cluster euler "
    "--partition instruction --time 00:30:00 --mem 2G\n"
    "  python3 scripts/sweep.py benchmark --mode fake --caps 1 2 4 "
    "--cluster euler --partition instruction --time 00:30:00 --mem 2G\n"
    "  python3 scripts/sweep.py smoke --mode fake --cluster euler "
    "--partition instruction --time 00:30:00 --mem 2G --dry-run\n"
    "  python3 scripts/sweep.py smoke --mode hfss --cluster chtc "
    "--partition LAB_PARTITION --time 01:00:00 --mem 8G "
    "--config simulations/hfss_config.json\n"
    "  python3 scripts/sweep.py benchmark --mode hfss --caps 1 2 4 "
    "--cluster chtc --partition LAB_PARTITION --time 04:00:00 --mem 8G "
    "--config simulations/hfss_config.json\n"
    "  python3 scripts/sweep.py report runs/<chtc-run-a> runs/<chtc-run-b>\n"
)


class CommandError(Exception):
    """A user-facing command failure that should stop the campaign."""

    def __init__(self, message: str, code: int = 1) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class SlurmRequest:
    mode: str
    cluster: str
    partition: str
    time_limit: str
    memory: str
    python_module: str
    venv: str
    hfss_module: str
    config: Path | None
    runs_root: Path | None


class _HelpFormatter(argparse.ArgumentDefaultsHelpFormatter, argparse.RawDescriptionHelpFormatter):
    """Show defaults, and keep the example block as written."""


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    namespace = parser.parse_args(argv)
    command = namespace.command
    if not isinstance(command, str):
        print("error: missing command", file=sys.stderr)
        return 1
    try:
        if command == "demo":
            return cmd_demo(namespace)
        if command == "smoke":
            return cmd_smoke(namespace)
        if command == "benchmark":
            return cmd_benchmark(namespace)
        if command == "report":
            return cmd_report(namespace)
    except CommandError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return exc.code
    print(f"error: unknown command {command}", file=sys.stderr)
    return 1


def cmd_demo(namespace: argparse.Namespace) -> int:
    """Run eight fake widths at caps 1, 2, and 4 without deleting older runs."""
    if not _matplotlib():
        return 1
    runs_root = _optional_path(namespace, "runs_root")
    stamp = _stamp()
    design_list = ROOT / "simulations" / "slot_widths.csv"
    run_dirs: list[Path] = []
    print("note=placeholder fields on this computer; not an Euler or HFSS measurement")
    for cap in (1, 2, 4):
        run_id = f"demo-{stamp}-c{cap}"
        try:
            run_dir = prepare_run(
                run_id=run_id,
                mode="fake",
                concurrency=cap,
                design_list=design_list,
                runs_root=runs_root,
            )
        except (WorkflowError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            print("no further local caps were started", file=sys.stderr)
            return 1
        _execute_local(run_dir)
        try:
            assessment = collect_run(run_dir)
        except WorkflowError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print(f"RUN_DIR={run_dir.resolve()}")
        if not assessment.complete:
            _stop_incomplete(run_dir, assessment.reasons, job_id=None, follow_up="local")
            return 2
        print("complete=yes")
        print(f"data_label={assessment.manifest.data_label}")
        run_dirs.append(run_dir)
    output = ROOT / "analysis" / f"demo-{stamp}"
    code = _analyze(run_dirs, output)
    if code != 0:
        return code
    _print_banner(output, run_dirs)
    return 0


def cmd_smoke(namespace: argparse.Namespace) -> int:
    """Submit one design. HFSS failures stay errors and do not start a fake run."""
    request = _slurm_request(namespace)
    slot = _float_value(namespace, "slot")
    dry_run = _bool_value(namespace, "dry_run")
    if not 0 < slot < TOTAL_WIDTH_MM:
        raise CommandError(f"--slot must be between 0 and {TOTAL_WIDTH_MM:g} mm")
    _check_mode_files(request)
    stamp = _stamp()
    run_id = f"smoke-{stamp}-{request.mode}"
    if dry_run:
        _print_plan(
            command="smoke",
            request=request,
            designs=1,
            design_list=f"one slot {format_number(slot)} mm",
            caps=[1],
            run_ids=[run_id],
            slot=slot,
        )
        return 0
    _require_sbatch()
    fd, name = tempfile.mkstemp(prefix="rydberg-slot-", suffix=".csv")
    os.close(fd)
    design_list = Path(name)
    design_list.write_text(
        f"slot_width_mm\n{format_number(slot)}\n",
        encoding="utf-8",
    )
    try:
        return _submit_caps(
            request=request,
            design_list=design_list,
            caps=[1],
            run_ids=[run_id],
        )
    finally:
        design_list.unlink(missing_ok=True)


def cmd_benchmark(namespace: argparse.Namespace) -> int:
    """Submit each cap only after the previous run is complete."""
    request = _slurm_request(namespace)
    caps = _caps(namespace)
    dry_run = _bool_value(namespace, "dry_run")
    design_list = _required_path(namespace, "list")
    _check_mode_files(request)
    widths = _design_widths(design_list)
    _warn_if_no_baseline(caps)
    stamp = _stamp()
    run_ids = [f"bench-{stamp}-c{cap}" for cap in caps]
    if dry_run:
        _print_plan(
            command="benchmark",
            request=request,
            designs=len(widths),
            design_list=str(design_list.resolve()),
            caps=caps,
            run_ids=run_ids,
            slot=None,
        )
        return 0
    _require_sbatch()
    return _submit_caps(
        request=request,
        design_list=design_list,
        caps=caps,
        run_ids=run_ids,
    )


def cmd_report(namespace: argparse.Namespace) -> int:
    """Write the comparison and list every run that was left out of it."""
    if not _matplotlib():
        return 1
    run_dirs = _path_list(namespace, "runs")
    output = _optional_path(namespace, "output")
    if output is None:
        output = ROOT / "analysis" / f"report-{_stamp()}"
    code = _analyze(run_dirs, output)
    if code != 0:
        return code
    _print_banner(output, run_dirs)
    return 0


def _submit_caps(
    *,
    request: SlurmRequest,
    design_list: Path,
    caps: list[int],
    run_ids: list[str],
) -> int:
    kept: list[Path] = []
    for cap, run_id in zip(caps, run_ids, strict=True):
        try:
            run_dir = prepare_run(
                run_id=run_id,
                mode=request.mode,
                concurrency=cap,
                design_list=design_list,
                config=request.config if request.mode == "hfss" else None,
                runs_root=request.runs_root,
                execution=make_execution(
                    cluster=request.cluster,
                    scheduler="slurm",
                    partition=request.partition,
                    time_limit=request.time_limit,
                    memory=request.memory,
                    python_module=request.python_module,
                    venv=request.venv,
                    hfss_module=request.hfss_module,
                ),
            )
        except (WorkflowError, ValueError) as exc:
            _announce_kept(kept)
            print(f"error: {exc}", file=sys.stderr)
            print("no further jobs were submitted", file=sys.stderr)
            return 1
        print(f"RUN_DIR={run_dir.resolve()}")
        task_count = load_manifest(run_dir / "manifest.json").n_tasks
        try:
            job_id = _sbatch(run_dir, task_count, cap, request)
        except CommandError as exc:
            _announce_kept(kept)
            print(f"error: {exc}", file=sys.stderr)
            return exc.code
        print(f"SLURM_JOB_ID={job_id}")
        if not _wait_for_job(job_id, run_dir):
            _announce_kept(kept)
            return 2
        try:
            assessment = collect_run(run_dir)
        except WorkflowError as exc:
            _announce_kept(kept)
            print(f"error: {exc}", file=sys.stderr)
            print("no further jobs were submitted", file=sys.stderr)
            return 1
        if not assessment.complete:
            _stop_incomplete(run_dir, assessment.reasons, job_id=job_id, follow_up="slurm")
            _announce_kept(kept)
            return 2
        print("complete=yes")
        print(f"data_label={assessment.manifest.data_label}")
        kept.append(run_dir)
    if kept:
        print("campaign_complete=yes")
        print("next: python3 scripts/sweep.py report " + " ".join(str(path) for path in kept))
    return 0


def _execute_local(run_dir: Path) -> None:
    manifest = load_manifest(run_dir / "manifest.json")
    with ThreadPoolExecutor(max_workers=manifest.concurrency) as pool:
        futures = [
            pool.submit(execute_task, run_dir, task_id)
            for task_id in range(1, manifest.n_tasks + 1)
        ]
        outcomes = [future.result() for future in futures]
    for outcome in outcomes:
        print(outcome.message)


def _sbatch(run_dir: Path, designs: int, cap: int, request: SlurmRequest) -> str:
    program = _sbatch_program()
    if program is None:
        raise CommandError(_missing_sbatch_message())
    (ROOT / "slurm" / "logs").mkdir(parents=True, exist_ok=True)
    parts = [
        "ALL",
        f"RUN_DIR={run_dir.resolve()}",
        f"RYDBERG_MODE={request.mode}",
    ]
    if request.python_module:
        parts.append(f"RYDBERG_PYTHON_MODULE={request.python_module}")
    if request.venv:
        parts.append(f"RYDBERG_VENV={request.venv}")
    if request.hfss_module:
        parts.append(f"RYDBERG_HFSS_MODULE={request.hfss_module}")
    export = ",".join(parts)
    command = [
        program,
        f"--chdir={ROOT}",
        "--job-name=rydberg_sweep",
        f"--array=1-{designs}%{cap}",
        f"--time={request.time_limit}",
        f"--mem={request.memory}",
        f"--partition={request.partition}",
        "--output=slurm/logs/sweep_%A_%a.out",
        "--error=slurm/logs/sweep_%A_%a.out",
        f"--export={export}",
        "slurm/sweep_array.sh",
    ]
    result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=False)
    match = re.search(r"Submitted batch job (\d+)", result.stdout)
    if result.returncode != 0 or match is None:
        detail = result.stderr.strip() or result.stdout.strip() or "sbatch produced no job id"
        raise CommandError(
            "sbatch failed, so this run was not collected and no further jobs were submitted. "
            f"The run directory was left in place: {run_dir.resolve()}. sbatch said: {detail}"
        )
    return match.group(1)


def _wait_for_job(job_id: str, run_dir: Path) -> bool:
    program = _squeue_program()
    if program is None:
        print(
            "error: squeue was not found, so this command cannot see the queue and "
            "no further jobs were submitted. "
            f"SLURM_JOB_ID={job_id}. After the job finishes, read the job log under "
            f"{run_dir / 'jobs'} and run: python3 scripts/collect.py --run {run_dir.resolve()}",
            file=sys.stderr,
        )
        print("STOPPED=1")
        return False
    while True:
        result = subprocess.run(
            [program, "-h", "-j", job_id],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0 and result.stderr.strip():
            print(
                "error: squeue failed, so no further jobs were submitted. "
                f"SLURM_JOB_ID={job_id}. Read the job log under {run_dir / 'jobs'}. "
                f"squeue said: {result.stderr.strip()}",
                file=sys.stderr,
            )
            print("STOPPED=1")
            return False
        if result.stdout.strip() == "":
            return True
        time.sleep(5)


def _print_plan(
    *,
    command: str,
    request: SlurmRequest,
    designs: int,
    design_list: str,
    caps: Sequence[int],
    run_ids: Sequence[str],
    slot: float | None,
) -> None:
    root = _runs_root(request.runs_root)
    planned = [root / run_id for run_id in run_ids]
    existing = [path for path in planned if path.exists()]
    if existing:
        raise CommandError(
            "planned run directory already exists, so this was not submitted: "
            + ", ".join(str(path) for path in existing)
        )
    print("DRY_RUN=1")
    print(f"command={command}")
    print(f"mode={request.mode}")
    print(f"designs={designs}")
    print(f"design_list={design_list}")
    if slot is not None:
        print(f"slot_width_mm={format_number(slot)}")
    print("caps=" + ",".join(str(cap) for cap in caps))
    print(f"cluster={request.cluster}")
    print("scheduler=slurm")
    print(f"partition={request.partition}")
    print(f"time_limit={request.time_limit}")
    print(f"memory={request.memory}")
    print(f"python_module={request.python_module}")
    print(f"venv={request.venv}")
    print(f"hfss_module={request.hfss_module}")
    for cap, path in zip(caps, planned, strict=True):
        print(f"planned_run_dir={path}")
        print(f"planned_array=1-{designs}%{cap}")
    slurm_log = ROOT / "slurm" / "logs" / "sweep_%A_%a.out"
    print(f"planned_slurm_log={slurm_log}")
    print("submitted=no")


def _stop_incomplete(
    run_dir: Path,
    reasons: list[str],
    *,
    job_id: str | None,
    follow_up: str,
) -> None:
    print("STOPPED=1")
    print("complete=no")
    jobs = run_dir / "jobs"
    logs = sorted(jobs.glob("*/log.txt")) if jobs.is_dir() else []
    log_text = ", ".join(str(path.resolve()) for path in logs) if logs else str(jobs)
    slurm_text = ""
    if job_id is not None:
        slurm_text = f" Slurm logs: {ROOT / 'slurm' / 'logs' / f'sweep_{job_id}_*.out'}."
    where = (
        "No further local caps were started."
        if follow_up == "local"
        else ("No further jobs were submitted.")
    )
    print(
        "error: the run is incomplete, so the campaign stopped. "
        f"{where} See {run_dir / 'collection.json'} and the job log {log_text}.{slurm_text}",
        file=sys.stderr,
    )
    for reason in reasons:
        print(f"reason: {reason}", file=sys.stderr)


def _announce_kept(kept: list[Path]) -> None:
    for path in kept:
        print(f"KEPT={path.resolve()}")


def _print_banner(output: Path, run_dirs: list[Path]) -> None:
    print(f"TABLE={(output / 'comparison.csv').resolve()}")
    charts = sorted(output.glob("comparison*.png"))
    if not charts:
        print(f"CHART={(output / 'comparison.png').resolve()}")
    for chart in charts:
        print(f"CHART={chart.resolve()}")
    excluded_path = output / "excluded.csv"
    excluded = _excluded_lines(excluded_path)
    if not excluded:
        print("EXCLUDED=none")
    for line in excluded:
        print(f"EXCLUDED={line}")
    print(f"EXCLUDED_TABLE={excluded_path.resolve()}")
    groups: set[str] = set()
    for run_dir in run_dirs:
        manifest = load_manifest(run_dir / "manifest.json")
        execution = manifest.execution
        print(
            f"ENVIRONMENT {manifest.run_id} cluster={execution.cluster} "
            f"scheduler={execution.scheduler} partition={execution.partition} "
            f"time_limit={execution.time_limit} memory={execution.memory}"
        )
        groups.add(comparison_group(manifest))
    print(f"GROUPS={len(groups)}")
    if len(groups) > 1:
        print(
            "warning: these runs are more than one comparison. "
            "Do not mix Euler fake runs with CHTC results, or with local placeholder times."
        )


def _excluded_lines(path: Path) -> list[str]:
    if not path.is_file():
        return []
    with path.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    lines: list[str] = []
    for row in rows:
        run_id = row.get("run_id", "")
        reason = row.get("exclude_reason", "")
        lines.append(f"{run_id}: {reason}")
    return lines


def _analyze(run_dirs: list[Path], output: Path) -> int:
    return analyze_main(["--runs", *[str(path) for path in run_dirs], "--output", str(output)])


def _matplotlib() -> bool:
    try:
        import matplotlib
    except ImportError:
        print(
            "error: matplotlib is required to draw the comparison chart. "
            "Install it with: python3 -m pip install -r requirements-analysis.txt",
            file=sys.stderr,
        )
        return False
    return "backend" in matplotlib.rcParams


def _check_mode_files(request: SlurmRequest) -> None:
    if request.mode == "hfss":
        config = request.config
        if config is None or not config.is_file():
            shown = ROOT / "simulations" / "hfss_config.json" if config is None else config
            raise CommandError(_missing_config_message(shown))
        try:
            require_hfss_config(config)
        except WorkflowError as exc:
            raise CommandError(str(exc)) from exc
        return
    if request.config is not None:
        raise CommandError("config is only used with --mode hfss")


def _design_widths(path: Path) -> list[float]:
    if not path.is_file():
        raise CommandError(
            f"design list not found: {path}. "
            "Pass --list with a CSV that has a slot_width_mm column."
        )
    try:
        widths = read_slot_widths(path)
    except ValueError as exc:
        raise CommandError(str(exc)) from exc
    seen: set[float] = set()
    for width in widths:
        if width in seen:
            raise CommandError(f"design list {path} repeats slot width {format_number(width)} mm")
        seen.add(width)
    return widths


def _warn_if_no_baseline(caps: list[int]) -> None:
    if 1 not in caps:
        print(
            "warning: concurrency 1 is not in --caps, so this campaign has no baseline. "
            "Speedup stays not_computable until a matching concurrency-1 run is included.",
            file=sys.stderr,
        )


def _runs_root(path: Path | None) -> Path:
    return (ROOT / "runs" if path is None else path).resolve()


def _require_sbatch() -> None:
    if _sbatch_program() is None:
        raise CommandError(_missing_sbatch_message())


def _sbatch_program() -> str | None:
    override = os.environ.get("RYDBERG_SBATCH", "").strip()
    if override:
        return override
    return shutil.which("sbatch")


def _squeue_program() -> str | None:
    override = os.environ.get("RYDBERG_SQUEUE", "").strip()
    if override:
        return override
    return shutil.which("squeue")


def _missing_sbatch_message() -> str:
    return (
        "sbatch was not found, so nothing was submitted and no run directory was created. "
        "From your own computer, SSH to the Euler login host in the course instructions "
        "and run this command there. Confirm the partition with sinfo first. "
        "instruction is only an example for a course account. "
        "A local placeholder check that does not use Slurm is: python3 scripts/sweep.py demo"
    )


def _missing_config_message(path: Path) -> str:
    return (
        f"hfss mode requires {path}; refusing to fall back to fake results. "
        "Copy the example and fill in the lab adapter: "
        "cp simulations/hfss_config.example.json simulations/hfss_config.json "
        "and cp simulations/hfss_adapter_template.py simulations/lab_hfss.py. "
        "Fill the TODO(lab) markers, set adapter to simulations/lab_hfss.py:run_slot, "
        "and pass that config with --config."
    )


def _slurm_request(namespace: argparse.Namespace) -> SlurmRequest:
    mode = _choice(namespace, "mode")
    cluster = _cluster_for_mode(namespace.cluster, mode)
    partition = _token(_text(namespace, "partition"), "--partition", _NAME)
    time_limit = _token(_text(namespace, "time"), "--time", _TIME)
    memory = _token(_text(namespace, "memory"), "--mem", _MEMORY)
    python_module = _optional_token(_text(namespace, "python_module"), "--python-module", _MODULE)
    hfss_module = _optional_token(_text(namespace, "hfss_module"), "--hfss-module", _MODULE)
    venv = _text(namespace, "venv")
    config = _optional_path(namespace, "config")
    runs_root = _optional_path(namespace, "runs_root")
    if mode == "fake" and hfss_module:
        raise CommandError(
            "--hfss-module is only used with --mode hfss. "
            "The shared Euler test must stay on fake results and must not load HFSS."
        )
    if mode == "hfss" and config is None:
        config = ROOT / "simulations" / "hfss_config.json"
    if venv:
        _execution_text_ok(venv, "--venv")
        if not Path(venv).is_dir():
            raise CommandError(
                f"--venv does not exist: {venv}. Create that virtualenv on the cluster, "
                "or omit --venv and pass --python-module after you confirm the module name."
            )
    return SlurmRequest(
        mode=mode,
        cluster=cluster,
        partition=partition,
        time_limit=time_limit,
        memory=memory,
        python_module=python_module,
        venv=venv,
        hfss_module=hfss_module,
        config=config,
        runs_root=runs_root,
    )


def _cluster_for_mode(raw: object, mode: str) -> str:
    """Record the execution site. Do not move the job to that site.

    fake omits to euler. hfss must name chtc. Euler, or a missing cluster,
    stops the command before a run directory or a submission exists.
    """
    if raw is None:
        if mode == "hfss":
            raise _hfss_cluster_error(None)
        return "euler"
    if not isinstance(raw, str):
        raise CommandError("--cluster must be a string")
    cluster = _token(raw, "--cluster", _NAME)
    if mode == "hfss" and cluster != "chtc":
        raise _hfss_cluster_error(cluster)
    return cluster


def _hfss_cluster_error(cluster: str | None) -> CommandError:
    if cluster is None:
        given = "omitted --cluster"
    else:
        given = f"--cluster {cluster}"
    return CommandError(
        f"hfss mode requires --cluster chtc ({given}). "
        "Euler is the shared development and analysis environment. "
        "Real HFSS smoke tests and benchmarks run on CHTC. "
        "This command did not create a run directory and did not submit a job. "
        "--cluster only records the execution site. "
        "The scheduler on the machine where you are logged in still submits the job. "
        "Labeling a run chtc does not send an Euler job to CHTC."
    )


def _caps(namespace: argparse.Namespace) -> list[int]:
    value = namespace.caps
    if not isinstance(value, list) or not value:
        raise CommandError("--caps requires at least one positive integer")
    caps: list[int] = []
    for item in cast(list[object], value):
        if isinstance(item, bool) or not isinstance(item, int) or item < 1:
            raise CommandError("--caps must be positive integers")
        caps.append(item)
    if len(caps) != len(set(caps)):
        raise CommandError("--caps repeats a concurrency")
    return caps


def _token(value: str, label: str, pattern: re.Pattern[str]) -> str:
    if pattern.fullmatch(value):
        return value
    if label == "--time":
        hint = "Use a Slurm time such as 00:30:00. There is no Euler default."
    elif label == "--mem":
        hint = "Use a Slurm size such as 2G or 8G. There is no Euler default."
    else:
        hint = (
            "Confirm the name with sinfo. instruction is only an example "
            "partition for a course account, not a default."
        )
    raise CommandError(f"{label} has an unsupported value {value!r}. {hint}")


def _optional_token(value: str, label: str, pattern: re.Pattern[str]) -> str:
    if value == "":
        return ""
    if not pattern.fullmatch(value):
        raise CommandError(
            f"{label} has an unsupported value {value!r}. "
            "Confirm the module name on this cluster. Do not assume one."
        )
    return value


def _execution_text_ok(value: str, label: str) -> None:
    if "\n" in value or "\r" in value or "," in value:
        raise CommandError(f"{label} must not contain commas or newlines")


def _choice(namespace: argparse.Namespace, name: str) -> str:
    value = _text(namespace, name)
    if value not in {"fake", "hfss"}:
        raise CommandError("--mode must be fake or hfss")
    return value


def _text(namespace: argparse.Namespace, name: str) -> str:
    value = getattr(namespace, name)
    if not isinstance(value, str):
        raise CommandError(f"{name} must be a string")
    return value


def _bool_value(namespace: argparse.Namespace, name: str) -> bool:
    value = getattr(namespace, name)
    if not isinstance(value, bool):
        raise CommandError(f"{name} must be true or false")
    return value


def _float_value(namespace: argparse.Namespace, name: str) -> float:
    value = getattr(namespace, name)
    if isinstance(value, bool) or not isinstance(value, float):
        raise CommandError(f"--{name} must be a number")
    return value


def _optional_path(namespace: argparse.Namespace, name: str) -> Path | None:
    value = getattr(namespace, name)
    if value is None:
        return None
    if not isinstance(value, Path):
        raise CommandError(f"{name} must be a path")
    return value


def _required_path(namespace: argparse.Namespace, name: str) -> Path:
    value = _optional_path(namespace, name)
    if value is None:
        raise CommandError(f"--{name} is required")
    return value


def _path_list(namespace: argparse.Namespace, name: str) -> list[Path]:
    value = getattr(namespace, name)
    if not isinstance(value, list) or not value:
        raise CommandError("report requires at least one run directory")
    paths: list[Path] = []
    for item in cast(list[object], value):
        if not isinstance(item, Path):
            raise CommandError("report requires run directories")
        paths.append(item)
    return paths


def _stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 scripts/sweep.py",
        description=textwrap.dedent(
            """\
            User entry for the ECE 759 batch workflow.

            HFSS computes the electric field. Python passes each slot width, collects
            the field values, and draws the comparison. Slurm runs different designs
            at the same time.

            Euler is where the group develops, runs fake Slurm tests, and analyzes
            returned runs. CHTC is where real HFSS runs. --cluster records that site.
            It does not send an Euler job to CHTC. The scheduler of the machine you
            are logged in to still submits the job. fake defaults to euler. hfss
            requires --cluster chtc. Confirm the Slurm partition with sinfo.
            instruction is only an example for an Euler course account.
            """
        ),
        formatter_class=_HelpFormatter,
        epilog=_EXAMPLES,
    )
    commands = parser.add_subparsers(dest="command", required=True)
    demo = commands.add_parser(
        "demo",
        help="Run the eight-width fake campaign on this computer.",
        description=textwrap.dedent(
            """\
            Run simulations/slot_widths.csv locally in fake mode at concurrency
            1, 2, and 4. Every plot and row is labeled FAKE. A second run keeps
            the previous run directories and writes a new one.

            No required arguments.
            """
        ),
        formatter_class=_HelpFormatter,
        epilog="examples:\n  python3 scripts/sweep.py demo\n",
    )
    demo.add_argument("--runs-root", type=Path, help="Override the runs/ directory.")
    _add_slurm_parent(commands)
    report = commands.add_parser(
        "report",
        help="Compare run directories a teammate returned.",
        description=textwrap.dedent(
            """\
            Read one or more run directories and write comparison.csv,
            excluded.csv, and the comparison chart. The command prints the
            output paths and every run that was left out of the speedup table.

            Required arguments: one or more run directories.
            """
        ),
        formatter_class=_HelpFormatter,
        epilog=("examples:\n  python3 scripts/sweep.py report runs/<run-a> runs/<run-b>\n"),
    )
    report.add_argument("runs", nargs="+", type=Path, help="Run directories to compare.")
    report.add_argument("--output", type=Path, help="Directory for the table and chart.")
    return parser


def _add_slurm_parent(
    commands: argparse._SubParsersAction[argparse.ArgumentParser],  # pyright: ignore[reportPrivateUsage]
) -> None:
    smoke = commands.add_parser(
        "smoke",
        help="Submit one design through Slurm.",
        description=textwrap.dedent(
            """\
            fake checks submit, the compute-node Python, the result file, and
            collection for one design. On Euler this is --mode fake --cluster euler.
            hfss runs one real design, default 0.5 mm, and requires --cluster chtc.
            Run that command from the CHTC login environment. A failure stays ERROR
            and does not switch to fake.

            Required arguments: --mode, --partition, --time, --mem.
            hfss also needs --cluster chtc and a config file. Omitting --cluster,
            or passing Euler, stops before a run directory is created and before
            any job is submitted. --dry-run prints the plan without submitting.
            """
        ),
        formatter_class=_HelpFormatter,
        epilog=(
            "examples:\n"
            "  python3 scripts/sweep.py smoke --mode fake --cluster euler "
            "--partition instruction --time 00:30:00 --mem 2G\n"
            "  python3 scripts/sweep.py smoke --mode hfss --cluster chtc "
            "--partition LAB_PARTITION --time 01:00:00 --mem 8G "
            "--config simulations/hfss_config.json\n"
            "  python3 scripts/sweep.py smoke --mode fake --cluster euler "
            "--partition instruction --time 00:30:00 --mem 2G --dry-run\n"
        ),
    )
    benchmark = commands.add_parser(
        "benchmark",
        help="Submit each concurrency cap only after the previous one is complete.",
        description=textwrap.dedent(
            """\
            Run the same design list at each concurrency cap. The next cap is
            submitted only after the previous run has finished and collection
            says it is complete. The first incomplete cap stops the campaign
            and leaves the run directories already written. HFSS caps are
            chosen from the license; 1 and 2 alone are allowed. Include 1 if
            you want a speedup.

            Required arguments: --mode, --caps, --partition, --time, --mem.
            hfss also needs --cluster chtc and a config file. Euler is rejected
            before submission. Use the same flags for every cap; this command
            does that. --dry-run does not submit or create a run.
            """
        ),
        formatter_class=_HelpFormatter,
        epilog=(
            "examples:\n"
            "  python3 scripts/sweep.py benchmark --mode fake --caps 1 2 4 "
            "--cluster euler --partition instruction --time 00:30:00 --mem 2G\n"
            "  python3 scripts/sweep.py benchmark --mode hfss --caps 1 2 4 "
            "--cluster chtc --partition LAB_PARTITION --time 04:00:00 --mem 8G "
            "--config simulations/hfss_config.json\n"
            "  python3 scripts/sweep.py benchmark --mode fake --caps 1 2 4 "
            "--cluster euler --partition instruction --time 00:30:00 --mem 2G "
            "--dry-run\n"
        ),
    )
    for sub in (smoke, benchmark):
        sub.add_argument("--mode", required=True, choices=["fake", "hfss"])
        sub.add_argument("--partition", required=True, help="Slurm partition. Confirm with sinfo.")
        sub.add_argument("--time", required=True, help="Per-job Slurm time, such as 00:30:00.")
        sub.add_argument(
            "--mem", required=True, dest="memory", help="Per-job Slurm memory, such as 2G."
        )
        sub.add_argument(
            "--cluster",
            default=None,
            help=(
                "Site recorded in the run. fake defaults to euler. hfss requires chtc. "
                "This does not send the job there; the current login environment submits it."
            ),
        )
        sub.add_argument(
            "--python-module", default="", help="Compute-node Python module, if confirmed."
        )
        sub.add_argument("--venv", default="", help="Virtualenv directory on the cluster.")
        sub.add_argument(
            "--hfss-module",
            default="",
            help="HFSS module, only for --mode hfss, and only after you confirm the name.",
        )
        sub.add_argument("--config", type=Path, help="HFSS config. Required for --mode hfss.")
        sub.add_argument("--runs-root", type=Path, help="Override the runs/ directory.")
        sub.add_argument(
            "--dry-run",
            action="store_true",
            help="Print the plan. Do not submit and do not create a run directory.",
        )
    smoke.add_argument(
        "--slot",
        type=float,
        default=0.5,
        help="The one slot width to run, in millimeters.",
    )
    benchmark.add_argument(
        "--caps",
        required=True,
        nargs="+",
        type=int,
        help="Concurrency caps, in the order they should run. Example: 1 2 4.",
    )
    benchmark.add_argument(
        "--list",
        type=Path,
        default=ROOT / "simulations" / "slot_widths.csv",
        help="CSV with a slot_width_mm column. The same file is used for every cap.",
    )
