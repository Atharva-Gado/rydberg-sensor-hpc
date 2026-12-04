"""Docker execution backend for the existing campaign controller.

This module starts and observes containers. It does not ask, tell, or keep a
second worker pool. A fixture container never runs Octave or openEMS.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import time
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol, cast

ROOT = Path(__file__).resolve().parents[2]
TERMINAL = {"cancelled", "completed", "failed", "interrupted", "timeout"}


class DockerPaused(RuntimeError):
    """The container identity cannot be reconciled, so refill stays paused."""


class DockerRuntime(Protocol):
    def create(self, argv: list[str]) -> str: ...

    def start_container(self, container_id: str) -> None: ...

    def inspect_container(self, container_id: str) -> dict[str, object]: ...

    def container_logs(self, container_id: str) -> str: ...

    def stop(self, container_id: str) -> str: ...

    def remove(self, container_id: str) -> str: ...

    def find_containers(
        self,
        name: str,
        labels: Mapping[str, str],
    ) -> list[dict[str, object]]: ...


class DockerGateway:
    """One container per attempt. The campaign controller decides when to ask."""

    backend = "docker"
    binding = "docker_quota"

    def __init__(
        self,
        docker: DockerRuntime,
        *,
        image_id: str,
        campaign_id: str,
        source_dir: Path,
        memory: str = "256m",
        cpus: int = 1,
        execution_kind: str = "fixture",
        case_timeout: float = 90,
        source_sha256: str | None = None,
        reference_timeout: float = 1800,
        silicon_timeout: float = 7200,
        omp_threads: int = 1,
    ) -> None:
        if execution_kind not in {"fixture", "evaluator"}:
            raise DockerPaused(f"Unknown Docker execution kind: {execution_kind}")
        if cpus < 1:
            raise ValueError("Docker quota must be at least one CPU.")
        if omp_threads < 1:
            raise ValueError("OpenMP threads must be at least one.")
        self.docker = docker
        self.image_id = image_id
        self.campaign_id = campaign_id
        self.source_dir = source_dir
        self.memory = memory
        self.cpus = cpus
        self.execution_kind = execution_kind
        self.case_timeout = case_timeout
        self.source_sha256 = source_sha256
        self.reference_timeout = reference_timeout
        self.silicon_timeout = silicon_timeout
        self.omp_threads = omp_threads
        self.creates = 0
        self.starts = 0
        self.slow_budget = 0
        self.slow_directory: Path | None = None
        self.drop_id_once = False
        self.crash_before_create = False
        self.crash_before_terminal = False
        self.crash_before_remove = False
        self.crash_after_remove = False
        self.crash_after_cleanup = False
        self.owned: list[str] = []
        self._seen: dict[str, str] = {}
        self._score = 1.0

    def starter(self, directory: Path, command: list[str], cpus: list[int]) -> dict[str, Any]:
        del command, cpus
        execution_root = directory.parents[2]
        identity = load_execution_identity(execution_root)
        self._require_gateway_matches(identity)
        task_id = directory.parent.name
        attempt = directory.name
        input_sha = frozen_input_sha(execution_root, task_id)
        execution_id = str(identity["execution_id"])
        name = container_name(execution_id, task_id, attempt)
        labels = execution_labels(identity, task_id, attempt, input_sha)
        intent_path = directory / "dispatch.json"
        if intent_path.is_file():
            intent = _read_json(intent_path)
            recorded_execution = intent.get("execution_id")
            if recorded_execution != execution_id:
                raise DockerPaused("dispatch intent belongs to another execution")
            recorded_input = intent.get("input_sha256")
            if recorded_input != input_sha:
                raise DockerPaused("frozen input no longer matches the dispatch intent")
        else:
            intent = {
                "attempt": attempt,
                "campaign_id": self.campaign_id,
                "container_id": None,
                "execution_id": execution_id,
                "image_id": self.image_id,
                "input_sha256": input_sha,
                "labels": labels,
                "name": name,
                "request_id": task_id,
                "started": False,
            }
            _write_json(intent_path, intent)
        if self.crash_before_create:
            self.crash_before_create = False
            raise RuntimeError("injected crash before create")
        container_id = intent.get("container_id")
        if not isinstance(container_id, str) or not container_id:
            found = self.docker.find_containers(name, labels)
            if len(found) > 1:
                raise DockerPaused(f"More than one container matches {name}.")
            if len(found) == 1:
                found_id = found[0].get("id")
                if not isinstance(found_id, str) or not found_id:
                    raise DockerPaused(f"Container {name} has no id.")
                container_id = found_id
                if container_id not in self.owned:
                    self.owned.append(container_id)
            else:
                kind = str(identity["execution_kind"])
                container_id = self._create(directory, name, labels, kind, identity)
            intent["container_id"] = container_id
            intent["execution_id"] = execution_id
            intent["input_sha256"] = input_sha
            _write_json(intent_path, intent)
        if (
            identity["execution_kind"] == "fixture"
            and not (directory / "fixture_control.json").is_file()
        ):
            self._control(directory)
        if intent.get("started") is not True:
            self._start_once(container_id)
            intent["started"] = True
            _write_json(intent_path, intent)
        now = time.time()
        _write_json(
            directory / "claim.json",
            {"container_id": container_id, "phase": "started", "task_id": task_id},
        )
        _write_json(
            directory / "attempt.json",
            {
                "backend": self.backend,
                "container_exit": None,
                "container_id": container_id,
                "container_name": name,
                "cpus": [f"quota-{directory.parent.name}"],
                "memory": self.memory,
                "resource_binding": "docker_quota",
                "started_at": now,
                "status": "running",
                "worker_pid": None,
                "worker_token": "docker",
            },
        )
        self.starts += 1
        self._seen[task_id] = "running"
        return {
            "backend": self.backend,
            "container_id": container_id,
            "container_name": name,
            "memory": self.memory,
            "pid": None,
            "resource_binding": "docker_quota",
            "token": "docker",
        }

    def refresh(self, task: Mapping[str, Any], attempt: Mapping[str, Any]) -> str:
        task_id = str(task.get("id", ""))
        directory = Path(str(attempt["directory"]))
        attempt_path = directory / "attempt.json"
        existing = _read_json(attempt_path) if attempt_path.is_file() else {}
        durable = directory / "daemon_terminal.json"
        if durable.is_file() and str(existing.get("status", "")) not in TERMINAL:
            stored = _read_json(durable)
            stored_id = existing.get("container_id") or stored.get("container_id")
            if not isinstance(stored_id, str) or not stored_id:
                self._seen[task_id] = "unknown"
                return "unknown"
            stored_status = stored.get("status")
            stored_reason = stored.get("error")
            return self._finish(
                task_id,
                directory,
                stored_id,
                {},
                stored_status if isinstance(stored_status, str) else "failed",
                stored_reason if isinstance(stored_reason, str) else "",
            )
        if str(existing.get("status", "")) in TERMINAL:
            recorded_id = existing.get("container_id")
            if existing.get("cleanup_complete") is not True and isinstance(recorded_id, str):
                self._retry_cleanup(directory, recorded_id)
            self._seen[task_id] = "terminal"
            return "terminal"
        container_id = attempt.get("container_id") or existing.get("container_id")
        if not isinstance(container_id, str) or not container_id:
            self._seen[task_id] = "unknown"
            return "unknown"
        try:
            view = self.docker.inspect_container(container_id)
        except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError, RuntimeError):
            self._seen[task_id] = "unknown"
            return "unknown"
        if view.get("running") is True:
            overdue = _past_deadline(attempt, self.case_timeout)
            if overdue is None:
                self._seen[task_id] = "unknown"
                return "unknown"
            if overdue:
                view = self._stopped_terminal(directory, container_id)
                if view is None:
                    self._seen[task_id] = "unknown"
                    return "unknown"
                return self._finish(
                    task_id, directory, container_id, view, "timeout", "case timeout"
                )
            self._seen[task_id] = "running"
            return "running"
        if (directory / "cancel_requested").is_file():
            return self._finish(task_id, directory, container_id, view, "cancelled", "cancelled")
        exit_code = view.get("exit_code")
        if type(exit_code) is not int:
            self._seen[task_id] = "unknown"
            return "unknown"
        status = "completed" if exit_code == 0 else "failed"
        reason = "" if exit_code == 0 else f"container exit {exit_code}"
        return self._finish(task_id, directory, container_id, view, status, reason)

    def alive(self, task: Mapping[str, Any], attempt: Mapping[str, Any]) -> bool:
        del attempt
        task_id = str(task.get("id", ""))
        return self._seen.get(task_id, "running") == "running"

    def adopt(self, task_id: str, running: bool) -> None:
        self._seen[task_id] = "running" if running else "terminal"

    def cancel(self, task: Mapping[str, Any], attempt: Mapping[str, Any]) -> str:
        directory = Path(str(attempt["directory"]))
        container_id = attempt.get("container_id")
        name = attempt.get("container_name")
        if not isinstance(container_id, str) or not isinstance(name, str):
            self._seen[str(task.get("id", ""))] = "unknown"
            return "unknown"
        try:
            identity = load_execution_identity(directory.parents[2])
            self._require_cancel_identity(identity)
            input_sha = frozen_input_sha(directory.parents[2], str(task.get("id", "")))
        except DockerPaused:
            self._seen[str(task.get("id", ""))] = "unknown"
            return "unknown"
        labels = execution_labels(identity, str(task.get("id", "")), directory.name, input_sha)
        try:
            found = self.docker.find_containers(name, labels)
        except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError, RuntimeError):
            self._seen[str(task.get("id", ""))] = "unknown"
            return "unknown"
        if self.backend == "singularity":
            owned = len(found) == 1 and found[0].get("id") == container_id
        else:
            owned = any(_same_id(container_id, item.get("id")) for item in found)
        if not owned:
            self._seen[str(task.get("id", ""))] = "unknown"
            return "unknown"
        _write_json(directory / "cancel_requested", {"container_id": container_id})
        view = self._stopped_terminal(directory, container_id)
        if view is None:
            self._seen[str(task.get("id", ""))] = "unknown"
            return "unknown"
        finished = self._finish(
            str(task.get("id", "")), directory, container_id, view, "cancelled", "cancelled"
        )
        if finished != "terminal":
            return "unknown"
        return "cancelled"

    def release_slow(self) -> None:
        if self.slow_directory is not None:
            (self.slow_directory / "release").write_text("release\n", encoding="utf-8")

    def _require_cancel_identity(self, identity: Mapping[str, Any]) -> None:
        self._require_gateway_matches(identity)

    def _require_gateway_matches(self, identity: Mapping[str, Any]) -> None:
        if identity.get("image_id") != self.image_id:
            raise DockerPaused("Docker image does not match this execution.")
        if identity.get("execution_kind") != self.execution_kind:
            raise DockerPaused("Execution kind does not match this backend.")
        if identity.get("memory") != self.memory or identity.get("cpus") != self.cpus:
            raise DockerPaused("Docker resources do not match this execution.")
        if _number(identity.get("case_timeout")) != float(self.case_timeout):
            raise DockerPaused("Case timeout does not match this execution.")
        if identity.get("identity_version") != 2:
            return
        recorded_omp = identity.get("omp_threads")
        if (
            isinstance(recorded_omp, int)
            and not isinstance(recorded_omp, bool)
            and recorded_omp != self.omp_threads
        ):
            raise DockerPaused("omp_threads does not match this execution.")
        for key, current in (
            ("reference_timeout", self.reference_timeout),
            ("silicon_timeout", self.silicon_timeout),
        ):
            if _number(identity.get(key)) != float(current):
                raise DockerPaused(f"{key} does not match this execution.")
        recorded_source = identity.get("source_sha256")
        if not isinstance(recorded_source, str) or not recorded_source:
            raise DockerPaused("source manifest is missing and will not be invented")
        if self.source_sha256 not in {None, recorded_source}:
            raise DockerPaused("source snapshot digest does not match this execution.")

    def _stopped_terminal(self, directory: Path, container_id: str) -> dict[str, object] | None:
        """Stop, then accept a view only when the daemon says it is not running."""
        try:
            stopped = self.docker.stop(container_id)
        except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError, RuntimeError):
            _write_json(directory / "cleanup.json", {
                "cleanup_error": "stop was not confirmed",
                "container_id": container_id,
            })
            return None
        if stopped == "unconfirmed":
            return None
        try:
            view = self.docker.inspect_container(container_id)
        except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError, RuntimeError) as exc:
            _write_json(directory / "cleanup.json", {
                "cleanup_error": "inspect after stop failed",
                "container_id": container_id,
                "error": str(exc),
            })
            return None
        if view.get("running") is True:
            _write_json(directory / "cleanup.json", {
                "cleanup_error": "daemon still reports running after stop",
                "container_id": container_id,
            })
            return None
        return view

    def _create(
        self,
        directory: Path,
        name: str,
        labels: Mapping[str, str],
        kind: str,
        identity: Mapping[str, Any],
    ) -> str:
        reference = _frozen_timeout(identity, "reference_timeout", self.reference_timeout)
        silicon = _frozen_timeout(identity, "silicon_timeout", self.silicon_timeout)
        job_cpus = _frozen_int(identity, "cpus", self.cpus)
        memory = _frozen_text(identity, "memory", self.memory)
        omp = _frozen_int(identity, "omp_threads", self.omp_threads)
        if kind == "fixture":
            command = [
                "python3", "/repo/scripts/docker_fixture_eval.py",
                f"/inputs/{directory.parent.name}.json",
                "/work/evaluation",
            ]
        elif kind == "evaluator":
            command = [
                "python3", "/repo/scripts/evaluate_slot.py",
                f"/inputs/{directory.parent.name}.json",
                "/work/evaluation",
                "--execution-mode", "local",
                "--reference-timeout", str(reference),
                "--silicon-timeout", str(silicon),
                "--cpu-budget", str(job_cpus),
            ]
        else:
            raise DockerPaused(f"Unknown Docker execution kind: {kind}")
        argv = [
            "docker", "create",
            "--name", name,
            "--cpus", str(job_cpus),
            "--memory", memory,
            "-v", f"{self.source_dir.resolve()}:/repo:ro",
            "-v", f"{(directory.parents[2] / 'inputs').resolve()}:/inputs:ro",
            "-v", f"{directory.resolve()}:/work",
            "-e", f"OMP_NUM_THREADS={omp}",
            "-e", f"OPENBLAS_NUM_THREADS={omp}",
            self.image_id,
            *command,
        ]
        for key, value in labels.items():
            argv[4:4] = ["--label", f"{key}={value}"]
        container_id = self.docker.create(argv)
        self.creates += 1
        self.owned.append(container_id)
        if self.drop_id_once:
            self.drop_id_once = False
            raise RuntimeError("injected crash after create")
        return container_id

    def _start_once(self, container_id: str) -> None:
        try:
            view = self.docker.inspect_container(container_id)
        except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError, RuntimeError) as exc:
            raise DockerPaused(
                "container state is unknown; not creating or starting another"
            ) from exc
        status = view.get("status")
        if view.get("running") is True or status not in {None, "created"}:
            return
        self.docker.start_container(container_id)

    def _control(self, directory: Path) -> None:
        self._score += 0.25
        if self.slow_budget > 0 and self.slow_directory is None:
            self.slow_budget -= 1
            self.slow_directory = directory
            control: dict[str, object] = {
                "max_wait": 40,
                "value": self._score,
                "wait_for": "/work/release",
            }
        else:
            control = {"max_wait": 0, "value": self._score}
        _write_json(directory / "fixture_control.json", control)

    def _finish(
        self,
        task_id: str,
        directory: Path,
        container_id: str,
        view: Mapping[str, object],
        status: str,
        reason: str,
    ) -> str:
        """Persist the daemon terminal before remove, then record cleanup separately."""
        terminal_path = directory / "daemon_terminal.json"
        if terminal_path.is_file():
            stored = _read_json(terminal_path)
            stored_status = stored.get("status")
            stored_reason = stored.get("error")
            if isinstance(stored_status, str):
                status = stored_status
            if isinstance(stored_reason, str):
                reason = stored_reason
            exit_code = stored.get("container_exit")
            started_at = stored.get("container_started_at")
            finished_at = stored.get("container_finished_at")
            log_status = stored.get("log_status")
            if not isinstance(log_status, str):
                log_status = "unknown"
            recorded_error = stored.get("log_error")
            log_error = recorded_error if isinstance(recorded_error, str) else ""
            if log_status != "collected":
                log_status, log_error = self._collect_logs(directory, container_id)
                stored["cleanup_pending"] = True
                stored["log_error"] = log_error
                stored["log_status"] = log_status
                _write_json(terminal_path, stored)
        else:
            if self.crash_before_terminal:
                self.crash_before_terminal = False
                raise RuntimeError("injected crash before terminal record")
            log_status, log_error = self._collect_logs(directory, container_id)
            exit_code = view.get("exit_code")
            started_at = view.get("started_at")
            finished_at = view.get("finished_at")
            _write_json(terminal_path, {
                "attempt": directory.name,
                "cleanup_pending": True,
                "container_exit": exit_code if type(exit_code) is int else None,
                "container_finished_at": finished_at,
                "container_id": container_id,
                "container_started_at": started_at,
                "error": reason,
                "execution_id": _execution_id(directory),
                "log_error": log_error,
                "log_status": log_status,
                "request_id": task_id,
                "status": status,
            })
        if log_status != "collected":
            return self._hold_for_logs(
                task_id,
                directory,
                container_id,
                view,
                exit_code,
                started_at,
                finished_at,
                log_error,
            )
        if self.crash_before_remove:
            self.crash_before_remove = False
            raise RuntimeError("injected crash before remove")
        removed = self._remove_quietly(container_id)
        if self.crash_after_remove:
            self.crash_after_remove = False
            raise RuntimeError("injected crash after remove")
        cleanup_complete = removed == "removed"
        cleanup: dict[str, object] = {
            "cleanup_complete": cleanup_complete,
            "cleanup_status": "removed" if cleanup_complete else "unconfirmed",
            "container_id": container_id,
            "log_status": log_status,
        }
        if not cleanup_complete:
            cleanup["cleanup_error"] = "container removal was not confirmed"
        _write_json(directory / "cleanup.json", cleanup)
        if self.crash_after_cleanup:
            self.crash_after_cleanup = False
            raise RuntimeError("injected crash after cleanup ack")
        _write_json(directory / "attempt.json", {
            "backend": self.backend,
            "cleanup_complete": cleanup_complete,
            "cleanup_status": cleanup["cleanup_status"],
            "container_exit": exit_code if type(exit_code) is int else None,
            "container_finished_at": finished_at,
            "container_id": container_id,
            "container_started_at": started_at,
            "cpu_seconds": None,
            "error": reason,
            "log_status": log_status,
            "max_rss_kib": None,
            "measurement": "incomplete",
            "memory": self.memory,
            "resource_binding": "docker_quota",
            "status": status,
            "wall_seconds": _wall(view) if view else _wall_pair(started_at, finished_at),
            "worker_pid": None,
            "worker_token": "docker",
        })
        self._seen[task_id] = "terminal"
        return "terminal"

    def _hold_for_logs(
        self,
        task_id: str,
        directory: Path,
        container_id: str,
        view: Mapping[str, object],
        exit_code: object,
        started_at: object,
        finished_at: object,
        log_error: str,
    ) -> str:
        """Keep the exited container until its logs are durable. Do not tell."""
        _write_json(directory / "attempt.json", {
            "backend": self.backend,
            "cleanup_complete": False,
            "cleanup_status": "pending",
            "container_exit": exit_code if type(exit_code) is int else None,
            "container_finished_at": finished_at,
            "container_id": container_id,
            "container_started_at": started_at,
            "cpu_seconds": None,
            "error": log_error or "container logs were not collected",
            "log_status": "failed",
            "max_rss_kib": None,
            "measurement": "incomplete",
            "memory": self.memory,
            "resource_binding": "docker_quota",
            "status": "awaiting_logs",
            "wall_seconds": _wall(view) if view else _wall_pair(started_at, finished_at),
            "worker_pid": None,
            "worker_token": "docker",
        })
        self._seen[task_id] = "terminal"
        return "terminal"

    def _collect_logs(self, directory: Path, container_id: str) -> tuple[str, str]:
        try:
            logs = self.docker.container_logs(container_id)
        except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError, RuntimeError) as exc:
            return "failed", str(exc)
        try:
            (directory / "container.log").write_text(logs, encoding="utf-8")
        except OSError as exc:
            return "failed", str(exc)
        return "collected", ""

    def _remove_quietly(self, container_id: str) -> str:
        try:
            removed = self.docker.remove(container_id)
        except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError, RuntimeError):
            return "unconfirmed"
        return removed if removed == "removed" else "unconfirmed"

    def _retry_cleanup(self, directory: Path, container_id: str) -> None:
        removed = self._remove_quietly(container_id)
        complete = removed == "removed"
        cleanup_path = directory / "cleanup.json"
        cleanup = _read_json(cleanup_path) if cleanup_path.is_file() else {}
        cleanup["cleanup_complete"] = complete
        cleanup["cleanup_status"] = "removed" if complete else "unconfirmed"
        cleanup["container_id"] = container_id
        if not complete:
            cleanup["cleanup_error"] = "container removal was not confirmed"
        _write_json(cleanup_path, cleanup)
        attempt_path = directory / "attempt.json"
        if not attempt_path.is_file():
            return
        attempt = _read_json(attempt_path)
        attempt["cleanup_complete"] = complete
        attempt["cleanup_status"] = cleanup["cleanup_status"]
        _write_json(attempt_path, attempt)


EVALUATOR_PIPELINE = (
    "build_slot.m",
    "compare_slot.m",
    "evaluate_slot.py",
    "execution_resources.py",
    "load_openems.m",
    "prepare_slot.py",
    "run_slot.py",
)


def load_execution_identity(execution_root: Path) -> dict[str, Any]:
    """Read the immutable execution identity. Missing identity is not invented."""
    path = execution_root / "identity.json"
    if not path.is_file():
        raise DockerPaused(
            "execution identity is missing; refusing to adopt, cancel, or create"
        )
    document = _read_json(path)
    execution_id = document.get("execution_id")
    if not isinstance(execution_id, str) or len(execution_id) < 8:
        raise DockerPaused("execution identity is incomplete")
    for key in ("campaign_id", "config_digest", "execution_kind", "image_id"):
        if not isinstance(document.get(key), str) or not document.get(key):
            raise DockerPaused(f"execution identity is missing {key}")
    return document


def write_execution_identity(execution_root: Path, document: Mapping[str, object]) -> None:
    path = execution_root / "identity.json"
    if path.exists():
        raise DockerPaused("execution identity already exists and will not be rewritten")
    _write_json(path, document)


def execution_labels(
    identity: Mapping[str, Any],
    task_id: str,
    attempt: str,
    input_sha: str,
) -> dict[str, str]:
    source = identity.get("source_sha256")
    return {
        "rydberg.attempt": attempt,
        "rydberg.campaign": str(identity["campaign_id"]),
        "rydberg.config": str(identity["config_digest"]),
        "rydberg.execution": str(identity["execution_id"]),
        "rydberg.image": str(identity["image_id"]),
        "rydberg.input": input_sha,
        "rydberg.kind": str(identity["execution_kind"]),
        "rydberg.request": task_id,
        "rydberg.role": str(identity["execution_kind"]),
        "rydberg.source": source if isinstance(source, str) else "",
    }


def frozen_input_sha(execution_root: Path, task_id: str) -> str:
    """Return the persisted digest. A changed file does not replace that digest."""
    bridge_path = execution_root / "bridge.json"
    if not bridge_path.is_file():
        raise DockerPaused("bridge ledger is missing")
    bridge = _read_json(bridge_path)
    raw_requests = bridge.get("requests")
    if not isinstance(raw_requests, dict) or task_id not in raw_requests:
        raise DockerPaused(f"request {task_id} has no frozen input record")
    requests = cast(dict[str, object], raw_requests)
    raw_record = requests[task_id]
    if not isinstance(raw_record, dict):
        raise DockerPaused("request record is not an object")
    record = cast(dict[str, object], raw_record)
    recorded = record.get("input_sha256")
    raw_path = record.get("input_path")
    if not isinstance(recorded, str) or not isinstance(raw_path, str):
        raise DockerPaused("frozen input digest was not persisted")
    try:
        current = hashlib.sha256(Path(raw_path).read_bytes()).hexdigest()
    except OSError as exc:
        raise DockerPaused("frozen input is not readable") from exc
    if current != recorded:
        raise DockerPaused("frozen input changed before dispatch")
    return recorded


def pipeline_names(kind: str) -> tuple[str, ...]:
    if kind == "fixture":
        return ("docker_fixture_eval.py",)
    if kind == "evaluator":
        return EVALUATOR_PIPELINE
    raise DockerPaused(f"Unknown Docker execution kind: {kind}")


def source_manifest(source_dir: Path, kind: str) -> dict[str, str]:
    """Hash every file the selected execution kind actually runs."""
    manifest: dict[str, str] = {}
    for name in pipeline_names(kind):
        relative = f"scripts/{name}"
        path = source_dir / relative
        if not path.is_file():
            raise DockerPaused(f"source snapshot is missing {relative}")
        manifest[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    return manifest


def aggregate_source_digest(manifest: Mapping[str, str]) -> str:
    payload = json.dumps(dict(sorted(manifest.items())), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _execution_id(directory: Path) -> str:
    try:
        return str(load_execution_identity(directory.parents[2])["execution_id"])
    except DockerPaused:
        return ""


def _frozen_int(identity: Mapping[str, Any], key: str, fallback: int) -> int:
    if key not in identity:
        return fallback
    value = identity[key]
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise DockerPaused(f"{key} is not a positive integer")
    return value


def _frozen_text(identity: Mapping[str, Any], key: str, fallback: str) -> str:
    if key not in identity:
        return fallback
    value = identity[key]
    if not isinstance(value, str) or not value:
        raise DockerPaused(f"{key} is not text")
    return value


def _frozen_timeout(identity: Mapping[str, Any], key: str, fallback: float) -> int:
    value = identity.get(key, fallback)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DockerPaused(f"{key} is not a number")
    return int(value)


def _wall_pair(started: object, finished: object) -> float | None:
    return _wall({"finished_at": finished, "started_at": started})


def _same_id(recorded: str, observed: object) -> bool:
    if not isinstance(observed, str) or not recorded or not observed:
        return False
    return recorded == observed or recorded.startswith(observed) or observed.startswith(recorded)


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def snapshot_fixture_source(destination: Path) -> str:
    """Copy the fixture entry point and return its sha256."""
    import hashlib

    source = ROOT / "scripts" / "docker_fixture_eval.py"
    target = destination / "scripts" / "docker_fixture_eval.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    return hashlib.sha256(target.read_bytes()).hexdigest()


def snapshot_evaluator_source(destination: Path) -> dict[str, str]:
    """Freeze the real evaluator entry and its Octave helpers. Does not run them."""
    hashes: dict[str, str] = {}
    for name in EVALUATOR_PIPELINE:
        source = ROOT / "scripts" / name
        target = destination / "scripts" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        hashes[name] = hashlib.sha256(target.read_bytes()).hexdigest()
    return hashes


def real_runtime() -> Any:
    import sys

    scripts = ROOT / "scripts"
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    from openems_local import RealDocker

    return RealDocker()


def container_name(campaign_id: str, task_id: str, attempt: str) -> str:
    return f"rydberg-{_safe(campaign_id)}-{_safe(task_id)}-{_safe(attempt)}"


def _safe(text: str) -> str:
    cleaned = "".join(_name_character(character) for character in text)
    return cleaned[:48] or "x"


def _name_character(character: str) -> str:
    if character.isalnum() or character in ".-":
        return character
    return "-"


def _past_deadline(attempt: Mapping[str, Any], limit: float) -> bool | None:
    anchor = attempt.get("dispatched_at", attempt.get("started_at"))
    if isinstance(anchor, bool) or not isinstance(anchor, (int, float)):
        return None
    return time.time() - float(anchor) > limit


def _wall(view: Mapping[str, object]) -> float | None:
    started = _unix(view.get("started_at"))
    finished = _unix(view.get("finished_at"))
    if started is None or finished is None:
        return None
    return max(0.0, finished - started)


def _unix(value: object) -> float | None:
    if not isinstance(value, str) or not value or value.startswith("0001"):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise DockerPaused(f"{path} is not an object")
    return cast(dict[str, Any], value)


def _write_json(path: Path, value: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, path)
