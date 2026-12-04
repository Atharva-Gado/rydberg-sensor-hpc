"""Connect ask/tell to the existing campaign controller.

The controller still owns worker state. This module owns the request ledger
and is the only writer that calls tell. Fixed-workload campaigns do not use it.
"""

from __future__ import annotations

import fcntl
import hashlib
import importlib
import json
import re
import sys
import time
import uuid
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Protocol, TextIO, cast

from adaptive.docker_gateway import (
    EVALUATOR_PIPELINE,
    DockerGateway,
    DockerPaused,
    aggregate_source_digest,
    load_execution_identity,
    snapshot_evaluator_source,
    snapshot_fixture_source,
    source_manifest,
    write_execution_identity,
)
from adaptive.errors import PreflightError, ResultRejected
from adaptive.evaluator_bridge import (
    artifact_problem,
    fidelity_token,
    freeze_input,
    parse_evaluator_result,
    tell_envelope,
)
from adaptive.execution_epochs import execution_epochs, take_execution_lock
from adaptive.serialize import dumps, sha256_file, sha256_json
from adaptive.state import (
    ask,
    create_campaign,
    memory_bytes,
    normalize_config,
    open_campaign,
    status,
    tell,
)

Starter = Callable[[Path, list[str], list[int]], dict[str, Any]]
PINNED_OPENEMS_IMAGE = (
    "sha256:f12cefed2424eba22f157b68eb0891cd930bb419e6167aa1a313b84496da2d57"
)


class SchedulerController(Protocol):
    state: dict[str, Any]
    root: Path

    def poll(self) -> None: ...

    def launch(
        self,
        task: dict[str, Any],
        slot: int,
        starter: Starter | None = None,
    ) -> None: ...

    def active(self) -> list[dict[str, Any]]: ...

    def ready(self) -> list[dict[str, Any]]: ...

    def save(self) -> None: ...

    def dispatch_once(self, provider: Any | None = None) -> str: ...

    def run(self, provider: Any | None = None) -> int: ...


class InjectedGateway:
    """In-process worker used where Linux affinity is unavailable."""

    def __init__(self) -> None:
        self.live: dict[str, bool] = {}
        self.starts = 0
        self._pid = 1000

    def starter(self, directory: Path, command: list[str], cpus: list[int]) -> dict[str, Any]:
        del command
        task_id = directory.parent.name
        self.starts += 1
        self._pid += 1
        self.live[task_id] = True
        _write(
            directory / "claim.json",
            {"phase": "started", "task_id": task_id, "pid": self._pid},
        )
        _write(
            directory / "attempt.json",
            {
                "cpus": list(cpus),
                "objective": None,
                "started_at": time.time(),
                "status": "running",
                "worker_pid": self._pid,
                "worker_token": "injected",
            },
        )
        return {"pid": self._pid, "token": "injected"}

    def alive(self, task: Mapping[str, Any], attempt: Mapping[str, Any]) -> bool:
        if attempt.get("worker_token") == "injected":
            task_id = task.get("id")
            return bool(self.live.get(task_id if isinstance(task_id, str) else "", False))
        scripts = Path(__file__).resolve().parents[2] / "scripts"
        if str(scripts) not in sys.path:
            sys.path.insert(0, str(scripts))
        common = cast(Any, importlib.import_module("campaign_common"))
        return bool(common.alive(attempt.get("worker_pid"), attempt.get("worker_token")))

    def finish(
        self,
        task: Mapping[str, Any],
        document: Mapping[str, object] | None,
        *,
        attempt_status: str = "completed",
        error: str = "",
    ) -> None:
        attempts = task.get("attempts")
        if not isinstance(attempts, list) or not attempts:
            raise ValueError("task has no attempt to finish")
        latest = cast(dict[str, Any], attempts[-1])
        directory = Path(str(latest["directory"]))
        if document is not None:
            target = directory / "evaluation"
            target.mkdir(parents=True, exist_ok=True)
            _write(target / "result.json", dict(document))
        objective = None
        if isinstance(document, Mapping):
            raw_objective = document.get("objective")
            if isinstance(raw_objective, dict):
                objective = cast(dict[str, object], raw_objective).get("value")
        _write(
            directory / "attempt.json",
            {
                "cpus": latest.get("cpus", []),
                "ended_at": time.time(),
                "slot": latest.get("slot", 0),
                "error": error,
                "objective": objective,
                "dispatched_at": latest.get("dispatched_at", latest.get("started_at", time.time())),
                "started_at": latest.get("started_at", latest.get("dispatched_at", time.time())),
                "status": attempt_status,
                "wall_seconds": None
                if latest.get("dispatched_at") is None
                else max(0.0, time.time() - float(latest["dispatched_at"])),
                "worker_pid": latest.get("worker_pid"),
                "worker_token": "injected",
            },
        )
        task_id = task.get("id")
        if isinstance(task_id, str):
            self.live[task_id] = False

    def refresh(self, task: Mapping[str, Any], attempt: Mapping[str, Any]) -> str:
        del attempt
        return "running" if self.alive(task, {"worker_token": "injected"}) else "terminal"

    def adopt(self, task_id: str, running: bool) -> None:
        self.live[task_id] = running

    def cancel(self, task: Mapping[str, Any], attempt: Mapping[str, Any]) -> str:
        del attempt
        task_id = task.get("id")
        if isinstance(task_id, str):
            self.live[task_id] = False
        return "cancelled"


class AdaptiveSession:
    """One adaptive campaign bound to one controller directory."""

    def __init__(
        self,
        campaign_root: Path,
        execution_root: Path,
        baseline: Mapping[str, object],
        *,
        data_origin: str,
        gateway: InjectedGateway | DockerGateway | None = None,
        execution_lock: TextIO | None = None,
    ) -> None:
        if gateway is None and data_origin != "injected":
            raise RuntimeError(
                "Refusing to default a real execution to InjectedGateway; pass an explicit backend."
            )
        self.campaign_root = campaign_root
        self.execution_root = execution_root
        self.baseline = dict(baseline)
        self.data_origin = data_origin
        self.gateway = gateway if gateway is not None else InjectedGateway()
        if isinstance(self.gateway, DockerGateway):
            problem = self._identity_problem()
            if problem is not None:
                raise RuntimeError(problem)
        self.paused = False
        self.pause_reason = ""
        self.block_new_starts = False
        self.starter: Starter = self.gateway.starter
        singularity = (
            isinstance(self.gateway, DockerGateway) and self.gateway.backend == "singularity"
        )
        run = campaign_root.parent
        managed = singularity and (run / "epochs").exists()
        lock_path = (run / "execution" if managed else execution_root) / ".lock"
        self._lock = execution_lock or take_execution_lock(lock_path)
        try:
            if (singularity and (run / "epochs").exists()
                    and execution_root.resolve() != execution_epochs(run)[-1].resolve()):
                raise DockerPaused("execution is archived; select the active continuation epoch")
            identity = (
                load_execution_identity(execution_root) if singularity else {}
            )
            continuation = identity.get("continuation", {})
            if continuation:
                with (campaign_root / "events.jsonl").open("rb") as journal:
                    prefix = journal.read(continuation["journal_prefix_bytes"])
                if hashlib.sha256(prefix).hexdigest() != continuation["journal_prefix_sha256"]:
                    raise DockerPaused("campaign journal prefix differs from continuation evidence")
            self.prior_issued = int(continuation.get("prior_issued", 0))
            self.preemption_exemptions = frozenset(continuation.get("failure_guard_exemptions", []))
            self.ledger = _load_ledger(execution_root / "bridge.json")
            self.controller = _controller(execution_root, _load_state(execution_root))
        except BaseException:
            self.close()
            raise

    def worker_alive(self, task: Mapping[str, Any], attempt: Mapping[str, Any]) -> bool:
        return self.gateway.alive(task, attempt)

    def refresh(self, task: Mapping[str, Any], attempt: Mapping[str, Any]) -> str:
        try:
            return self.gateway.refresh(task, attempt)
        except DockerPaused as exc:
            self.paused = True
            self.pause_reason = str(exc)
            return "unknown"

    def cancel_running(self) -> str:
        self.block_new_starts = True
        self.settle_cancelled()
        active = self.controller.active()
        if not active:
            self.cancel_settlement = "no-active-work"
            return "no-active-work"
        outcomes: list[str] = []
        for task in active:
            attempts = task.get("attempts")
            if not isinstance(attempts, list) or not attempts:
                outcomes.append("unknown")
                continue
            outcomes.append(self.gateway.cancel(task, cast(Mapping[str, Any], attempts[-1])))
        self.settle_cancelled()
        if all(item == "cancelled" for item in outcomes):
            self.cancel_settlement = "confirmed"
            return "confirmed"
        self.cancel_settlement = "unconfirmed"
        return "unconfirmed"

    def settle_cancelled(self) -> None:
        """Deliver only persisted, confirmed cancellations; never ask, retry or start."""
        for task in _tasks(self.controller):
            attempts = task.get("attempts")
            if not isinstance(attempts, list) or not attempts:
                continue
            latest = cast(dict[str, Any], attempts[-1])
            directory = Path(str(latest["directory"]))
            terminal_path = directory / "daemon_terminal.json"
            attempt_path = directory / "attempt.json"
            if not terminal_path.is_file() or not attempt_path.is_file():
                continue
            try:
                terminal = json.loads(terminal_path.read_text(encoding="utf-8"))
                attempt = json.loads(attempt_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(terminal, dict) or not isinstance(attempt, dict):
                continue
            terminal = cast(dict[str, Any], terminal)
            attempt = cast(dict[str, Any], attempt)
            if terminal.get("status") != "cancelled":
                continue
            identity = load_execution_identity(self.execution_root)
            if (terminal.get("execution_id") != identity.get("execution_id")
                    or terminal.get("request_id") != task["id"]
                    or terminal.get("attempt") != directory.name
                    or not terminal.get("container_id")
                    or terminal.get("container_id") != latest.get("container_id")
                    or terminal.get("container_id") != attempt.get("container_id")
                    or type(terminal.get("container_exit")) is not int
                    or terminal.get("container_exit") != attempt.get("container_exit")
                    or terminal.get("log_status") != "collected"
                    or attempt.get("log_status") != "collected"
                    or attempt.get("status") != "cancelled"
                    or attempt.get("cleanup_complete") is not True):
                continue
            self.block_new_starts = True
            latest.update(attempt)
            task["status"] = "cancelled"
            record = _record_for_task(self.ledger, str(task["id"]))
            if record is not None and record["phase"] != "told":
                self._deliver(task, record)
        self.controller.save()
        self._save_ledger()

    def wants_dispatch(self) -> bool:
        if self.paused or self.block_new_starts:
            return False
        viewed = status(open_campaign(self.campaign_root))
        if viewed["state"] in {"paused", "complete", "search_space_exhausted"}:
            return False
        issued = viewed["issued"]
        budget = viewed["budget"]
        pending = viewed["pending"]
        return isinstance(issued, int) and isinstance(budget, int) and issued < budget and (
            not isinstance(pending, int) or pending < _workers(self.controller)
        )

    def sync(self, controller: SchedulerController) -> None:
        problem = self._identity_problem()
        if problem is not None:
            self.paused = True
            self.pause_reason = problem
            self._isolate_untold(problem)
            return
        self.settle_cancelled()
        self._retry_log_collection(controller)
        self._recover_journal()
        self._adopt(controller)
        self._consume(controller)
        limit = self._limit_problem(controller)
        if limit is not None:
            self._halt_for_limit(limit)
            return
        self._enqueue_reserved(controller)
        if not self.paused:
            self._refill(controller)

    def reserve_without_queue(self, max_new: int) -> list[dict[str, object]]:
        """Ask and persist the intent without placing tasks. Used to test restart."""
        requests = ask(open_campaign(self.campaign_root), max_new)
        for request in requests:
            self._remember(request, phase="reserved")
        self._save_ledger()
        return requests

    def set_request_phase(self, request_id: str, phase: str) -> None:
        requests = cast(dict[str, Any], self.ledger["requests"])
        record = cast(dict[str, Any], requests[request_id])
        record["phase"] = phase
        self._save_ledger()

    def close(self) -> None:
        fcntl.flock(self._lock, fcntl.LOCK_UN)
        self._lock.close()

    def _identity_problem(self) -> str | None:
        if not isinstance(self.gateway, DockerGateway):
            return None
        try:
            identity = load_execution_identity(self.execution_root)
        except DockerPaused as exc:
            return str(exc)
        if identity.get("identity_version") != 2:
            return (
                "execution identity has no frozen baseline or source manifest "
                "and will not be backfilled"
            )
        gateway = self.gateway
        if identity.get("backend") != gateway.backend:
            return "execution backend does not match this controller."
        if identity.get("image_id") != gateway.image_id:
            return "Docker image does not match this execution."
        if identity.get("execution_kind") != gateway.execution_kind:
            return "Execution kind does not match this backend."
        if identity.get("memory") != gateway.memory or identity.get("cpus") != gateway.cpus:
            return "Docker resources do not match this execution."
        recorded_origin = identity.get("data_origin")
        if isinstance(recorded_origin, str) and recorded_origin != self.data_origin:
            return "data origin does not match this execution."
        recorded_omp = identity.get("omp_threads")
        if (
            isinstance(recorded_omp, int)
            and not isinstance(recorded_omp, bool)
            and recorded_omp != gateway.omp_threads
        ):
            return "omp_threads does not match this execution."
        recorded_origin = identity.get("data_origin")
        if isinstance(recorded_origin, str) and recorded_origin != self.data_origin:
            return "data origin does not match this execution."
        recorded_omp = identity.get("omp_threads")
        if (
            isinstance(recorded_omp, int)
            and not isinstance(recorded_omp, bool)
            and recorded_omp != gateway.omp_threads
        ):
            return "omp_threads does not match this execution."
        for key, current in (
            ("case_timeout", gateway.case_timeout),
            ("reference_timeout", gateway.reference_timeout),
            ("silicon_timeout", gateway.silicon_timeout),
        ):
            if not _same_number(identity.get(key), float(current)):
                return f"{key} does not match this execution."
        settings = _settings_of(self.execution_root)
        for key in ("cpu_budget", "threads", "workers"):
            if not _same_number(identity.get(key), settings.get(key)):
                return f"{key} does not match this execution."
        if not _same_number(identity.get("budget"), _campaign_budget(self.campaign_root)):
            return "campaign budget does not match this execution."
        recorded_config = identity.get("config_digest")
        if (
            not isinstance(recorded_config, str)
            or _config_digest(self.campaign_root) != recorded_config
        ):
            return "campaign config changed"
        if gateway.backend == "singularity":
            from adaptive.singularity_gateway import transport_problem

            problem = transport_problem(gateway, identity)
            if problem:
                return problem
        source_problem = _source_problem(identity, gateway)
        if source_problem is not None:
            return source_problem
        return self._baseline_problem(identity)

    def _limit_problem(self, controller: SchedulerController) -> str | None:
        """Stop new work at a stored wall or failure limit. Absent limits do nothing."""
        if not isinstance(self.gateway, DockerGateway):
            return None
        try:
            identity = load_execution_identity(self.execution_root)
        except DockerPaused:
            return None
        wall = identity.get("max_wall_seconds")
        if isinstance(wall, (int, float)) and not isinstance(wall, bool):
            started = _state_started_at(self.execution_root)
            if started is not None and time.time() - started >= float(wall):
                if controller.active() or self.wants_dispatch():
                    return "wall-clock limit reached; new evaluations were not started"
        failed_limit = identity.get("max_failed_evaluations")
        if isinstance(failed_limit, int) and not isinstance(failed_limit, bool):
            count = unqualified_failure_count(
                self.campaign_root, exclude=self.preemption_exemptions
            )
            if count >= failed_limit and (controller.active() or self.wants_dispatch()):
                return (
                    f"{count} terminated unqualified evaluations reached "
                    "max_failed_evaluations; new evaluations were not started"
                )
        return None

    def _drop_unstarted(self, controller_state: Any) -> None:
        raw_state = controller_state.state
        if not isinstance(raw_state, dict):
            return
        state = cast(dict[str, Any], raw_state)
        tasks = state.get("tasks")
        if not isinstance(tasks, list):
            return
        kept: list[object] = []
        for item in cast(list[object], tasks):
            if not isinstance(item, dict):
                kept.append(item)
                continue
            task = cast(dict[str, Any], item)
            attempts = task.get("attempts")
            if task.get("status") == "pending" and not attempts:
                continue
            kept.append(task)
        state["tasks"] = kept

    def _halt_for_limit(self, reason: str) -> None:
        self.paused = True
        self.pause_reason = reason
        self.block_new_starts = True
        controller_state = cast(Any, self.controller)
        controller_state.stop = True
        self._drop_unstarted(controller_state)
        path = self.execution_root / "stop.json"
        if path.exists():
            return
        _write(path, {
            "failed_evaluations": unqualified_failure_count(self.campaign_root),
            **(
                {"failure_guard_count": unqualified_failure_count(
                    self.campaign_root, exclude=self.preemption_exemptions
                )}
                if self.preemption_exemptions else {}
            ),
            "max_failed_evaluations": _stored_limit(self.execution_root, "max_failed_evaluations"),
            "max_wall_seconds": _stored_limit(self.execution_root, "max_wall_seconds"),
            "reason": reason,
            "started_at": _state_started_at(self.execution_root),
            "stopped_at": time.time(),
        })

    def _baseline_problem(self, identity: Mapping[str, Any]) -> str | None:
        recorded = identity.get("baseline_sha256")
        if not isinstance(recorded, str) or not recorded:
            return "frozen baseline is missing and will not be reconstructed"
        path = self.execution_root / "baseline.json"
        if not path.is_file():
            return "frozen baseline is missing and will not be reconstructed"
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return "frozen baseline is not readable"
        if not isinstance(saved, dict):
            return "frozen baseline file changed"
        if sha256_json(cast(dict[str, object], saved)) != recorded:
            return "frozen baseline file changed"
        threads = identity.get("threads")
        if isinstance(threads, bool) or not isinstance(threads, int) or threads < 1:
            return "execution thread count is missing"
        try:
            current = freeze_input(self.baseline, {}, threads)
        except ValueError as exc:
            return str(exc)
        if sha256_json(current) != recorded:
            return "resume baseline does not match the frozen baseline"
        return None

    def _isolate_untold(self, reason: str) -> None:
        requests = cast(dict[str, Any], self.ledger["requests"])
        for record in requests.values():
            item = cast(dict[str, Any], record)
            if item.get("phase") not in {"isolated", "told"}:
                item["phase"] = "isolated"
                item["diagnostic"] = reason
        self._save_ledger()

    def _reservation_digest_problem(
        self,
        record: dict[str, Any],
        input_path: Path,
        directory: Path,
    ) -> str | None:
        recorded = record.get("input_sha256")
        try:
            current = sha256_file(input_path)
        except OSError:
            current = ""
        reason: str | None = None
        if not isinstance(recorded, str) or current != recorded:
            reason = "frozen input digest changed"
        intent_path = directory / "dispatch.json"
        if reason is None and intent_path.is_file():
            parsed = json.loads(intent_path.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                intent = cast(dict[str, object], parsed)
                if intent.get("input_sha256") not in {None, recorded}:
                    reason = "dispatch intent digest does not match the reservation"
        if reason is None:
            reason = self._identity_problem()
        if reason is None:
            return None
        self.paused = True
        self.pause_reason = reason
        record["phase"] = "isolated"
        record["diagnostic"] = reason
        return reason

    def _remember(self, request: Mapping[str, object], phase: str) -> dict[str, Any]:
        request_id = str(request["request_id"])
        frozen = freeze_input(
            self.baseline,
            _numbers(request.get("parameters")),
            _threads(self.controller),
        )
        path = self.execution_root / "inputs" / f"{request_id}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        _write(path, frozen)
        record: dict[str, Any] = {
            "attempt_dirs": [],
            "candidate_id": request["candidate_id"],
            "input_path": str(path),
            "input_sha256": sha256_file(path),
            "phase": phase,
            "request": dict(request),
            "request_id": request_id,
            "task_id": request_id,
        }
        requests = cast(dict[str, Any], self.ledger["requests"])
        requests[request_id] = record
        return record

    def _adopt(self, controller: SchedulerController) -> None:
        cases = controller.root / "cases"
        if not cases.is_dir():
            return
        known = {str(task["id"]) for task in _tasks(controller)}
        for claim in cases.glob("*/attempt-*/claim.json"):
            task_id = claim.parent.parent.name
            if task_id in known:
                continue
            attempt_path = claim.parent / "attempt.json"
            if not attempt_path.is_file():
                continue
            attempt = cast(dict[str, Any], json.loads(attempt_path.read_text(encoding="utf-8")))
            record = _record_for_task(self.ledger, task_id)
            if record is None:
                continue
            status_name = str(attempt.get("status", "running"))
            task_status = "running" if status_name == "running" else status_name
            if task_status not in {"running", "completed", "failed", "interrupted"}:
                task_status = "running"
            task = _task_from_record(record, queued_at=time.time())
            task["status"] = task_status
            if "dispatched_at" not in attempt:
                attempt["dispatched_at"] = attempt.get("started_at", time.time())
            attempt.setdefault("slot", 0)
            attempt.setdefault("cpus", [])
            task["attempts"] = [attempt | {"directory": str(claim.parent)}]
            _tasks(controller).append(task)
            known.add(task_id)
            self.gateway.adopt(task_id, task_status == "running")
            if task_status == "running":
                record["phase"] = "running"
        controller.save()

    def _enqueue_reserved(self, controller: SchedulerController) -> None:
        known = {str(task["id"]) for task in _tasks(controller)}
        for record in cast(dict[str, Any], self.ledger["requests"]).values():
            item = cast(dict[str, Any], record)
            if item["phase"] == "reserved" and item["task_id"] not in known:
                _tasks(controller).append(_task_from_record(item, queued_at=time.time()))
                item["phase"] = "queued"
        self._save_ledger()
        controller.save()

    def _retry_log_collection(self, controller: SchedulerController) -> None:
        """Retry logs for a daemon that already exited. Do not start another container."""
        gateway = self.gateway
        if not isinstance(gateway, DockerGateway):
            return
        changed = False
        for task in list(_tasks(controller)):
            if task.get("status") != "awaiting_logs":
                continue
            raw_attempts = task.get("attempts")
            if not isinstance(raw_attempts, list) or not raw_attempts:
                continue
            attempt_list = cast(list[object], raw_attempts)
            raw_attempt = attempt_list[-1]
            if not isinstance(raw_attempt, dict):
                continue
            attempt = cast(dict[str, Any], raw_attempt)
            gateway.refresh(task, attempt)
            raw_directory = attempt.get("directory")
            if not isinstance(raw_directory, str):
                continue
            path = Path(raw_directory) / "attempt.json"
            if not path.is_file():
                continue
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(loaded, dict):
                continue
            record = cast(dict[str, Any], loaded)
            attempt.update(record)
            status_name = record.get("status")
            if isinstance(status_name, str):
                task["status"] = status_name
                changed = True
        if changed:
            controller.save()

    def _consume(self, controller: SchedulerController) -> None:
        for task in list(_tasks(controller)):
            if task["status"] not in {"cancelled", "completed", "failed", "interrupted", "timeout"}:
                continue
            record = _record_for_task(self.ledger, str(task["id"]))
            if record is None or record["phase"] == "told":
                continue
            if record.get("sif_rejected"):
                self.paused = True
                self.pause_reason = str(record["diagnostic"])
                break
            if (task["status"] == "cancelled"
                    and task["attempts"][-1].get("backend") in {"docker", "singularity"}):
                continue  # settle_cancelled requires daemon/log/cleanup evidence.
            self._deliver(task, record)
            if self.paused:
                break
        self._save_ledger()

    def _deliver(self, task: dict[str, Any], record: dict[str, Any]) -> None:
        attempts = cast(list[dict[str, Any]], task["attempts"])
        latest = attempts[-1]
        directory = Path(str(latest["directory"]))
        record["attempt_dirs"] = [*cast(list[str], record["attempt_dirs"]), str(directory)]
        result_path = directory / "evaluation" / "result.json"
        input_path = Path(str(record["input_path"]))
        if self._reservation_digest_problem(record, input_path, directory) is not None:
            return
        expected = cast(dict[str, object], json.loads(input_path.read_text(encoding="utf-8")))
        parsed = parse_evaluator_result(result_path, expected, _threads(self.controller))
        problem = _execution_problem(latest)
        if problem is not None:
            parsed = _execution_failure(problem)
        elif latest.get("backend") in {"docker", "singularity"} and parsed.get("kind") == "success":
            artifact = artifact_problem(result_path, directory / "evaluation")
            if artifact is not None:
                parsed = _execution_failure(artifact)
        if latest.get("backend") == "singularity" and parsed.get("kind") == "success":
            from adaptive.singularity_gateway import frozen_sif_problem

            identity = load_execution_identity(self.execution_root)
            sif_problem = frozen_sif_problem(identity)
            if sif_problem is not None:
                self.paused = True
                self.pause_reason = sif_problem
                record["phase"] = "isolated"
                record["sif_rejected"] = True
                record["diagnostic"] = sif_problem
                return
        code = str(parsed.get("code", ""))
        if code in {"input_mismatch", "fidelity_mismatch", "objective_mismatch"}:
            self.paused = True
            self.pause_reason = str(parsed["reason"])
            record["phase"] = "isolated"
            record["diagnostic"] = self.pause_reason
            return
        if (
            parsed["kind"] != "success"
            and latest.get("status") != "cancelled"
            and code not in {"input_mismatch", "fidelity_mismatch", "objective_mismatch"}
            and self._retry(task, record)
        ):
            return
        timestamps = _timestamps(latest)
        envelope = tell_envelope(
            cast(Mapping[str, object], record["request"]),
            parsed,
            timestamps=timestamps,
            attempt_id=directory.name,
            data_origin=self.data_origin,
        )
        record["phase"] = "telling"
        self._save_ledger()
        try:
            outcome = tell(open_campaign(self.campaign_root), envelope)
        except ResultRejected as exc:
            self.paused = True
            self.pause_reason = str(exc)
            record["phase"] = "isolated"
            record["diagnostic"] = self.pause_reason
            return
        record["phase"] = "told"
        record["tell_status"] = outcome["status"]
        record["tell_kind"] = outcome.get("kind", outcome["status"])

    def _retry(self, task: dict[str, Any], record: dict[str, Any]) -> bool:
        limit = _optional_int(self.controller.state["settings"].get("max_solver_attempts"), 1)
        if len(task["attempts"]) >= limit:
            return False
        task["status"] = "pending"
        record["phase"] = "retrying"
        return True

    def _refill(self, controller: SchedulerController) -> None:
        free = _workers(controller) - len(controller.active())
        if free < 1 or not self.wants_dispatch():
            return
        try:
            requests = ask(open_campaign(self.campaign_root), free)
        except ResultRejected as exc:
            self.paused = True
            self.pause_reason = str(exc)
            return
        for request in requests:
            record = self._remember(request, phase="queued")
            _tasks(controller).append(_task_from_record(record, queued_at=time.time()))
        self._save_ledger()
        controller.save()

    def _save_ledger(self) -> None:
        _write(self.execution_root / "bridge.json", self.ledger)

    def _recover_journal(self) -> None:
        """Restore a reserved request whose bridge row was not saved."""
        events = self.campaign_root / "events.jsonl"
        if not events.is_file():
            return
        requests = cast(dict[str, Any], self.ledger["requests"])
        for line in events.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            parsed = json.loads(line)
            if not isinstance(parsed, dict):
                continue
            event = cast(dict[str, object], parsed)
            if event.get("type") != "reserved":
                continue
            payload = event.get("payload")
            if not isinstance(payload, dict):
                continue
            payload_map = cast(dict[str, object], payload)
            request = payload_map.get("request")
            if not isinstance(request, dict):
                continue
            request_map = cast(dict[str, object], request)
            request_id = request_map.get("request_id")
            issued_index = request_map.get("issued_index")
            if isinstance(issued_index, int) and issued_index < self.prior_issued:
                continue
            if not isinstance(request_id, str) or request_id in requests:
                continue
            self._remember(request_map, phase="reserved")
        self._save_ledger()


def prepare_execution(
    campaign_root: Path,
    execution_root: Path,
    baseline: Mapping[str, object],
    *,
    data_origin: str,
    gateway: InjectedGateway | DockerGateway | None = None,
    max_wall_seconds: float | None = None,
    max_failed_evaluations: int | None = None,
    continuation: Mapping[str, object] | None = None,
    execution_lock: TextIO | None = None,
) -> AdaptiveSession:
    """Create the controller directory for a campaign that already exists."""
    if gateway is None and data_origin != "injected":
        raise RuntimeError(
            "Refusing to default a real execution to InjectedGateway; pass an explicit backend."
        )
    if execution_root.exists():
        raise FileExistsError(f"{execution_root} already exists")
    campaign = open_campaign(campaign_root)
    viewed = status(campaign)
    frozen = freeze_input(baseline, {}, _resource_threads(campaign_root))
    settings = _settings(campaign_root, frozen)
    docker_record: dict[str, object] | None = None
    canonical: dict[str, object] | None = None
    if isinstance(gateway, DockerGateway):
        settings["binding"] = "docker_quota"
        settings["cpus"] = []
        settings["execution_kind"] = gateway.execution_kind
        settings["image_id"] = gateway.image_id
        settings["memory"] = gateway.memory
        if max_wall_seconds is not None:
            settings["max_wall_seconds"] = max_wall_seconds
        if max_failed_evaluations is not None:
            settings["max_failed_evaluations"] = max_failed_evaluations
        docker_record, canonical = _freeze_docker_contract(
            gateway,
            settings,
            viewed,
            baseline,
            campaign_root,
            data_origin,
            max_wall_seconds=max_wall_seconds,
            max_failed_evaluations=max_failed_evaluations,
        )
    execution_root.mkdir(parents=True)
    (execution_root / "inputs").mkdir()
    if docker_record is not None and canonical is not None:
        _write(execution_root / "baseline.json", canonical)
        if continuation is not None:
            docker_record["continuation"] = dict(continuation)
        write_execution_identity(execution_root, docker_record)
    identity = {
        "backend": gateway.backend if isinstance(gateway, DockerGateway) else "injected",
        "campaign_id": viewed["campaign_id"],
        "config_digest": _config_digest(campaign_root),
        "execution_kind": settings.get("execution_kind", "injected"),
        "fidelity": fidelity_token(frozen),
        "image_id": settings.get("image_id"),
        "settings": {key: value for key, value in settings.items() if key != "cpus"},
    }
    state: dict[str, object] = {
        "boot_id": "injected" if data_origin == "injected" else "",
        "comparison_key": _search_key(identity),
        "finished_at": None,
        "host": "injected" if data_origin == "injected" else "",
        "identity": _search_key(identity),
        "label": f"adaptive-{viewed['campaign_id']}",
        "resume_count": 0,
        "schema_version": 1,
        "settings": cast(object, settings),
        "started_at": time.time(),
        "status": "pending",
        "tasks": cast(object, []),
        "workload_mode": "adaptive",
    }
    _write(execution_root / "state.json", state)
    _write(execution_root / "bridge.json", {"requests": {}, "schema_version": 1})
    return AdaptiveSession(
        campaign_root,
        execution_root,
        baseline,
        data_origin=data_origin,
        gateway=gateway,
        execution_lock=execution_lock,
    )


def reopen_execution(
    campaign_root: Path,
    execution_root: Path,
    baseline: Mapping[str, object],
    *,
    data_origin: str,
    gateway: InjectedGateway | DockerGateway | None = None,
) -> AdaptiveSession:
    return AdaptiveSession(
        campaign_root,
        execution_root,
        baseline,
        data_origin=data_origin,
        gateway=gateway,
    )


def run_injected_search(
    out_dir: Path,
    *,
    concurrency: int = 2,
) -> dict[str, object]:
    """Drive a labeled injected search until one refill is chosen by qLogNEI."""
    out_dir.mkdir(parents=True, exist_ok=False)
    baseline = _demo_baseline()
    campaign_root = out_dir / "campaign"
    create_campaign(_demo_config(concurrency), campaign_root)
    session = prepare_execution(
        campaign_root,
        out_dir / "execution",
        baseline,
        data_origin="injected",
    )
    evidence: dict[str, object] | None = None
    injected = session.gateway
    if not isinstance(injected, InjectedGateway):
        raise RuntimeError("injected search was given another backend")
    try:
        for _ in range(40):
            if session.controller.dispatch_once(session) == "idle" and evidence is not None:
                break
            running = [task for task in _tasks(session.controller) if task["status"] == "running"]
            accepted = status(open_campaign(campaign_root))["accepted"]
            if (
                isinstance(accepted, int)
                and accepted >= 4
                and len(running) >= 2
                and evidence is None
            ):
                slow = running[0]
                fast = running[1]
                before = {str(task["id"]) for task in _tasks(session.controller)}
                injected.finish(
                    fast,
                    _result(cast(dict[str, object], fast["parameters"]), 2.5),
                )
                session.controller.dispatch_once(session)
                evidence = _qlognei_evidence(session, str(slow["id"]), before)
                break
            for index, task in enumerate(running):
                injected.finish(
                    task,
                    _result(cast(dict[str, object], task["parameters"]), 1.0 + index),
                )
        if evidence is None:
            raise RuntimeError("injected search did not reach a qLogNEI refill")
        report = integration_report(session, evidence)
        _write(out_dir / "integration_report.json", report)
        return report
    finally:
        session.close()


def run_docker_fixture_search(out_dir: Path, *, docker: Any | None = None) -> dict[str, object]:
    """Run the shared controller against short Docker fixture containers."""
    out_dir.mkdir(parents=True, exist_ok=False)
    snapshot_fixture_source(out_dir / "source")
    runtime = docker if docker is not None else _real_docker()
    image_id = _pinned_image(runtime)
    _require_fixture_resources(runtime)
    baseline = _demo_baseline()
    campaign_root = out_dir / "campaign"
    config = _demo_config(2)
    config["campaign_id"] = "injected-docker-fixture"
    config["notes"] = "TEST FIXTURE Docker demo. Scores are injected and solver_ran is false."
    create_campaign(config, campaign_root)
    gateway = DockerGateway(
        runtime,
        image_id=image_id,
        campaign_id="injected-docker-fixture",
        source_dir=out_dir / "source",
        memory="256m",
        cpus=1,
        case_timeout=90,
    )
    gateway.slow_budget = 1
    session = prepare_execution(
        campaign_root,
        out_dir / "execution",
        baseline,
        data_origin="INJECTED_DOCKER",
        gateway=gateway,
    )
    if isinstance(session.gateway, DockerGateway):
        session.controller.state["settings"]["source_sha256"] = session.gateway.source_sha256
    session.controller.save()
    evidence: dict[str, object] | None = None
    try:
        deadline = time.monotonic() + 55
        while time.monotonic() < deadline and evidence is None:
            session.controller.dispatch_once(session)
            evidence = _docker_qlognei(session)
            if evidence is None:
                time.sleep(0.2)
        if evidence is None:
            raise RuntimeError("Docker fixture did not reach a qLogNEI refill")
        session.paused = True
        gateway.release_slow()
        drain = time.monotonic() + 25
        while time.monotonic() < drain and session.controller.active():
            session.controller.poll()
            time.sleep(0.2)
        report = integration_report(session, evidence)
        recorded = recorded_execution_status(session.execution_root)
        report["label"] = "INJECTED_DOCKER"
        report["solver_ran"] = recorded["solver_ran"]
        report["execution_kind"] = "fixture"
        report["image_id"] = image_id
        report["source_sha256"] = gateway.source_sha256
        _write(out_dir / "integration_report.json", report)
        return report
    finally:
        _stop_owned(gateway)
        session.close()


def integration_report(
    session: AdaptiveSession,
    evidence: Mapping[str, object],
) -> dict[str, object]:
    viewed = status(open_campaign(session.campaign_root))
    state = session.controller.state
    started = state.get("started_at")
    finished = state.get("finished_at")
    elapsed: float | None = None
    if isinstance(started, (int, float)) and isinstance(finished, (int, float)):
        elapsed = float(finished) - float(started)
    return {
        "accepted": viewed["accepted"],
        "best_objective": viewed["best_objective"],
        "campaign_elapsed_seconds": elapsed,
        "data_origin": session.data_origin,
        "failed": viewed["failed"],
        "issued": viewed["issued"],
        "label": "INJECTED" if session.data_origin == "injected" else session.data_origin.upper(),
        "pending": viewed["pending"],
        "pending_candidate_during_refill": evidence.get("pending_candidate"),
        "physical_optimum": None,
        "physically_validated": 0,
        "qlognei_candidate": evidence.get("candidate_id"),
        "qlognei_observations": evidence.get("observations"),
        "selection_reason": evidence.get("selection_reason"),
        "state": viewed["state"],
    }


def environment_report() -> dict[str, object]:
    """Describe the machine without creating a run or starting a solver."""
    import shutil

    tools = {
        "apptainer": shutil.which("apptainer") or shutil.which("singularity"),
        "octave": shutil.which("octave"),
        "openEMS": shutil.which("openEMS"),
        "sbatch": shutil.which("sbatch"),
    }
    missing = [name for name, path in tools.items() if name in {"octave", "openEMS"} and not path]
    if sys.platform != "linux":
        missing.append("linux")
    return {
        "execution_mode": "local" if sys.platform == "linux" else "unavailable",
        "missing": missing,
        "physically_validated": 0,
        "platform": sys.platform,
        "solver_started": False,
        "tools": tools,
    }


def _qlognei_evidence(
    session: AdaptiveSession,
    slow_task: str,
    before: set[str],
) -> dict[str, object]:
    records = cast(dict[str, Any], session.ledger["requests"])
    slow = cast(dict[str, Any], records[slow_task])
    created = [key for key in records if key not in before]
    if not created:
        raise RuntimeError("refill did not create a candidate while a task was still running")
    request = _reserved_request(session.campaign_root, created[-1])
    metadata = request.get("selection_metadata")
    if not isinstance(metadata, dict):
        raise RuntimeError("qLogNEI decision did not record selection metadata")
    meta = cast(dict[str, Any], metadata)
    pending_ids = meta.get("pending_ids", [])
    return {
        "candidate_id": request.get("candidate_id"),
        "observations": meta.get("observations"),
        "pending_candidate": slow["candidate_id"],
        "pending_ids": pending_ids,
        "selection_reason": request.get("selection_reason"),
        "slow_still_running": any(
            task["id"] == slow_task and task["status"] == "running"
            for task in _tasks(session.controller)
        ),
    }


def _reserved_request(campaign_root: Path, request_id: str) -> dict[str, Any]:
    chosen: dict[str, Any] = {}
    for line in (campaign_root / "events.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        event = cast(dict[str, Any], json.loads(line))
        if event.get("type") != "reserved":
            continue
        payload = cast(dict[str, Any], event["payload"])
        request = cast(dict[str, Any], payload["request"])
        if request.get("request_id") == request_id:
            chosen = request
    if not chosen:
        raise RuntimeError(f"reserved request {request_id} is missing from the journal")
    return chosen


def _demo_baseline() -> dict[str, object]:
    return {
        "excitation": {"center_frequency_hz": 37_400_000_000, "cutoff_frequency_hz": 5_000_000_000},
        "geometry": {
            "height_mm": 1.5,
            "rail_width_mm": 2.0,
            "slot_gap_mm": 0.5,
            "slot_length_mm": 20.0,
        },
        "material": {"silicon_conductivity_S_per_m": 0.0, "silicon_relative_permittivity": 11.7},
        "numerics": {
            "air_clearance_mm": 3.0,
            "end_criteria": 1e-05,
            "max_timesteps": 30000,
            "mesh_step_mm": 0.125,
            "pml_cells": 8,
            "slot_mesh_step_mm": 0.0625,
            "source_clearance_mm": 1.5,
            "threads": 1,
        },
        "sampling": {
            "x_edge_margin_mm": 0.125,
            "y_edge_margin_mm": 0.0625,
            "z_fraction_of_height": 0.5,
        },
        "schema_version": 1,
    }


def _demo_config(concurrency: int) -> dict[str, object]:
    return {
        "allow_preliminary_optimization": True,
        "approved": True,
        "bo": {"chunk_size": 4, "fit_maxiter": 20, "mc_samples": 8, "torch_threads": 1},
        "budget": 8,
        "campaign_id": "injected-preliminary",
        "concurrency": concurrency,
        "data_class": "OPENEMS_PRELIMINARY",
        "domain": {
            "approved": True,
            "variables": [
                {
                    "lower": 1.5,
                    "name": "rail_width_mm",
                    "step": 0.1,
                    "unit": "mm",
                    "upper": 3.0,
                }
            ],
        },
        "evaluator": "manual",
        "notes": "TEST FIXTURE domain, not a team-approved physical range.",
        "objective_definition": (
            "Maximize mean_field_enhancement. "
            "Accepted scores are exploratory and are not physically validated."
        ),
        "objective_name": "mean_field_enhancement",
        "on_model_error": "pause",
        "policy": "bo_async",
        "pool_size": 12,
        "resources": {
            "case_timeout_seconds": 9600,
            "cpu_budget": concurrency,
            "reference_timeout_seconds": 1800,
            "silicon_timeout_seconds": 7200,
            "threads_per_evaluation": 1,
            "timeout_seconds": 9600,
            "workers": concurrency,
        },
        "schema_version": 1,
        "seed": 0,
        "warmup": concurrency,
    }


def _result(frozen: Mapping[str, object], value: float) -> dict[str, object]:
    return {
        "cases": {
            "reference": {
                "logged_stopping_check_passed": True,
                "solver_exit_code": 0,
                "threads": 1,
            },
            "silicon": {"logged_stopping_check_passed": True, "solver_exit_code": 0, "threads": 1},
        },
        "evaluation_wall_seconds": None,
        "input": dict(frozen),
        "objective": {
            "direction": "maximize",
            "name": "mean_field_enhancement",
            "units": "dimensionless",
            "value": value,
        },
        "optimization_ready": False,
        "schema_version": 1,
        "status": "completed_preliminary",
    }


def _settings(campaign_root: Path, frozen: Mapping[str, object]) -> dict[str, Any]:
    resources = _resources(campaign_root)
    workers = _optional_int(resources.get("workers"), 1)
    threads = _optional_int(resources.get("threads_per_evaluation"), 1)
    evaluator = Path(__file__).resolve().parents[2] / "scripts" / "evaluate_slot.py"
    return {
        "case_timeout": _optional_int(resources.get("case_timeout_seconds"), 9600),
        "cpu_budget": _optional_int(resources.get("cpu_budget"), workers * threads),
        "cpus": list(range(workers * threads)),
        "evaluator": str(evaluator),
        "evaluator_sha256": sha256_file(evaluator),
        "execution_mode": "local",
        "fidelity": fidelity_token(frozen),
        "max_solver_attempts": 1,
        "reference_timeout": _optional_int(resources.get("reference_timeout_seconds"), 1800),
        "silicon_timeout": _optional_int(resources.get("silicon_timeout_seconds"), 7200),
        "strategy": "dynamic",
        "threads": threads,
        "workers": workers,
    }


def _task_from_record(record: Mapping[str, Any], queued_at: float) -> dict[str, Any]:
    path = Path(str(record["input_path"]))
    parameters = cast(dict[str, Any], json.loads(path.read_text(encoding="utf-8")))
    scripts = Path(__file__).resolve().parents[2] / "scripts"
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    common = cast(Any, importlib.import_module("campaign_common"))
    return {
        "attempts": [],
        "batch": 0,
        "config_path": str(path),
        "config_sha256": common.digest(parameters),
        "id": record["task_id"],
        "parameters": parameters,
        "queued_at": queued_at,
        "request_id": record["request_id"],
        "status": "pending",
    }


def _controller(root: Path, state: dict[str, Any]) -> SchedulerController:
    scripts = Path(__file__).resolve().parents[2] / "scripts"
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    module = cast(Any, importlib.import_module("campaign"))
    return cast(SchedulerController, module.Controller(root, state))


def _load_state(root: Path) -> dict[str, Any]:
    return cast(dict[str, Any], json.loads((root / "state.json").read_text(encoding="utf-8")))


def _load_ledger(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"requests": {}, "schema_version": 1}
    return cast(dict[str, Any], json.loads(path.read_text(encoding="utf-8")))


def _tasks(controller: SchedulerController) -> list[dict[str, Any]]:
    tasks = controller.state.get("tasks")
    if not isinstance(tasks, list):
        raise TypeError("controller tasks are missing")
    return cast(list[dict[str, Any]], tasks)


def _record_for_task(ledger: Mapping[str, Any], task_id: str) -> dict[str, Any] | None:
    requests = cast(dict[str, Any], ledger["requests"])
    for record in requests.values():
        item = cast(dict[str, Any], record)
        if item.get("task_id") == task_id:
            return item
    return None


def _workers(controller: SchedulerController) -> int:
    return _optional_int(controller.state["settings"].get("workers"), 1)


def _threads(controller: SchedulerController) -> int:
    return _optional_int(controller.state["settings"].get("threads"), 1)


def _resources(campaign_root: Path) -> dict[str, Any]:
    config = cast(dict[str, Any], json.loads((campaign_root / "config.json").read_text()))
    resources = config.get("resources")
    if not isinstance(resources, dict):
        return {}
    return cast(dict[str, Any], resources)


def _resource_threads(campaign_root: Path) -> int:
    return _optional_int(_resources(campaign_root).get("threads_per_evaluation"), 1)


def _config_digest(campaign_root: Path) -> str:
    provenance = cast(
        dict[str, Any],
        json.loads((campaign_root / "provenance.json").read_text(encoding="utf-8")),
    )
    return str(provenance["config_digest"])


def _search_key(identity: Mapping[str, object]) -> str:
    scripts = Path(__file__).resolve().parents[2] / "scripts"
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    common = cast(Any, importlib.import_module("campaign_common"))
    return str(common.digest(json.loads(dumps(dict(identity)))))


def _numbers(value: object) -> dict[str, float]:
    if not isinstance(value, dict):
        raise ValueError("candidate parameters are missing")
    updates: dict[str, float] = {}
    for key, item in cast(dict[str, object], value).items():
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise ValueError(f"{key} is not a numeric geometry update")
        updates[key] = float(item)
    return updates


def _execution_problem(attempt: Mapping[str, Any]) -> str | None:
    if attempt.get("backend") not in {"docker", "singularity"}:
        return None
    status_name = str(attempt.get("status", ""))
    if status_name in {"cancelled", "failed", "interrupted", "timeout"}:
        return str(attempt.get("error") or status_name)
    exit_code = attempt.get("container_exit")
    if type(exit_code) is not int:
        return "container exit is unknown"
    if exit_code != 0:
        return f"container exit {exit_code}"
    if attempt.get("log_status") not in {None, "collected"}:
        return "container logs were not collected"
    if attempt.get("infrastructure_error"):
        return str(attempt["infrastructure_error"])
    return None


def _execution_failure(reason: str) -> dict[str, object]:
    return {
        "code": "execution_rejected",
        "diagnostics": {"optimization_ready": False},
        "kind": "failure",
        "objective_value": None,
        "reason": reason,
        "status": "failed",
    }


def _docker_qlognei(session: AdaptiveSession) -> dict[str, object] | None:
    if not isinstance(session.gateway, DockerGateway) or session.gateway.slow_directory is None:
        return None
    slow_id = session.gateway.slow_directory.parent.name
    running = [task for task in _tasks(session.controller) if task["status"] == "running"]
    if not any(task["id"] == slow_id for task in running):
        return None
    records = cast(dict[str, Any], session.ledger["requests"])
    if slow_id not in records:
        return None
    slow = cast(dict[str, Any], records[slow_id])
    slow_candidate = slow.get("candidate_id")
    for request_id in records:
        try:
            request = _reserved_request(session.campaign_root, str(request_id))
        except RuntimeError:
            continue
        if request.get("selection_reason") != "qlognei":
            continue
        metadata = request.get("selection_metadata")
        if not isinstance(metadata, dict):
            continue
        pending = cast(dict[str, Any], metadata).get("pending_ids")
        if not isinstance(pending, list) or slow_candidate not in pending:
            continue
        return {
            "candidate_id": request.get("candidate_id"),
            "observations": cast(dict[str, Any], metadata).get("observations"),
            "pending_candidate": slow["candidate_id"],
            "pending_ids": pending,
            "selection_reason": "qlognei",
            "slow_still_running": True,
        }
    return None


def _real_docker() -> Any:
    from adaptive.docker_gateway import real_runtime

    return real_runtime()


def _pinned_image(docker: Any) -> str:
    raw_image = docker.image("rydberg-openems:arm64")
    if not isinstance(raw_image, dict):
        raise RuntimeError("Docker image id is not pinned.")
    image = cast(dict[str, object], raw_image)
    image_id = image.get("Id")
    if not isinstance(image_id, str) or image_id != PINNED_OPENEMS_IMAGE:
        raise RuntimeError("Docker image id does not match the reviewed pin.")
    if image.get("Architecture") != "arm64":
        raise RuntimeError("Docker fixture requires the linux/arm64 image.")
    return image_id


def _require_fixture_resources(docker: Any) -> None:
    raw_resources = docker.engine_resources()
    if not isinstance(raw_resources, dict):
        raise RuntimeError("Docker engine resources are unavailable.")
    resources = cast(dict[str, object], raw_resources)
    cpus = resources.get("cpus")
    memory = resources.get("memory_bytes")
    if not isinstance(cpus, int) or cpus < 2:
        raise RuntimeError("Docker fixture needs two CPUs and does not start a solver.")
    if not isinstance(memory, int) or memory < 512 * 1024 * 1024:
        raise RuntimeError("Docker fixture needs 512 MiB and does not start a solver.")


def _freeze_docker_contract(
    gateway: DockerGateway,
    settings: Mapping[str, Any],
    viewed: Mapping[str, object],
    baseline: Mapping[str, object],
    campaign_root: Path,
    data_origin: str,
    max_wall_seconds: float | None = None,
    max_failed_evaluations: int | None = None,
) -> tuple[dict[str, object], dict[str, object]]:
    manifest = _ensure_source(gateway)
    aggregate = aggregate_source_digest(manifest)
    if gateway.source_sha256 not in {None, aggregate}:
        raise DockerPaused("source digest does not match the full pipeline manifest")
    gateway.source_sha256 = aggregate
    for key in ("reference_timeout", "silicon_timeout"):
        if not _same_number(getattr(gateway, key), settings.get(key)):
            raise DockerPaused(f"{key} does not match the campaign resources")
    threads = _optional_int(settings.get("threads"), 1)
    canonical = freeze_input(baseline, {}, threads)
    record: dict[str, object] = {
        "backend": gateway.backend,
        "baseline_sha256": sha256_json(canonical),
        "budget": _campaign_budget(campaign_root),
        "campaign_id": str(viewed["campaign_id"]),
        "case_timeout": gateway.case_timeout,
        "config_digest": _config_digest(campaign_root),
        "cpu_budget": _optional_int(settings.get("cpu_budget"), 1),
        "cpus": gateway.cpus,
        "data_origin": data_origin,
        "execution_id": uuid.uuid4().hex,
        "execution_kind": gateway.execution_kind,
        "identity_version": 2,
        "image_id": gateway.image_id,
        "memory": gateway.memory,
        "omp_threads": gateway.omp_threads,
        "reference_timeout": gateway.reference_timeout,
        "silicon_timeout": gateway.silicon_timeout,
        "source_manifest": manifest,
        "source_sha256": aggregate,
        "threads": threads,
        "workers": _optional_int(settings.get("workers"), 1),
    }
    if gateway.backend == "singularity":
        from adaptive.singularity_gateway import freeze_transport

        record.update(freeze_transport(gateway))
    if max_wall_seconds is not None:
        record["max_wall_seconds"] = max_wall_seconds
    if max_failed_evaluations is not None:
        record["max_failed_evaluations"] = max_failed_evaluations
    return record, canonical


def _ensure_source(gateway: DockerGateway) -> dict[str, str]:
    try:
        return source_manifest(gateway.source_dir, gateway.execution_kind)
    except DockerPaused:
        if gateway.execution_kind == "fixture":
            snapshot_fixture_source(gateway.source_dir)
        else:
            snapshot_evaluator_source(gateway.source_dir)
        return source_manifest(gateway.source_dir, gateway.execution_kind)


def _source_problem(identity: Mapping[str, Any], gateway: DockerGateway) -> str | None:
    recorded = identity.get("source_sha256")
    raw_manifest = identity.get("source_manifest")
    if not isinstance(recorded, str) or not recorded or not isinstance(raw_manifest, dict):
        return "source manifest is missing and will not be invented"
    kind = identity.get("execution_kind")
    if not isinstance(kind, str):
        return "execution kind is missing"
    try:
        current = source_manifest(gateway.source_dir, kind)
    except DockerPaused as exc:
        return str(exc)
    if aggregate_source_digest(current) != recorded:
        return "source snapshot changed"
    if gateway.source_sha256 not in {None, recorded}:
        return "source snapshot digest does not match this execution."
    saved = cast(dict[str, object], raw_manifest)
    if set(saved) != set(current) or any(saved.get(key) != value for key, value in current.items()):
        return "source snapshot changed"
    return None


def _campaign_budget(campaign_root: Path) -> int:
    path = campaign_root / "config.json"
    if not path.is_file():
        return 0
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return 0
    if not isinstance(config, dict):
        return 0
    return _optional_int(cast(dict[str, object], config).get("budget"), 0)


def _settings_of(execution_root: Path) -> dict[str, Any]:
    path = execution_root / "state.json"
    if not path.is_file():
        return {}
    state = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(state, dict):
        return {}
    settings = cast(dict[str, object], state).get("settings")
    if not isinstance(settings, dict):
        return {}
    return cast(dict[str, Any], settings)


def _same_number(recorded: object, current: object) -> bool:
    if isinstance(recorded, bool) or isinstance(current, bool):
        return False
    if not isinstance(recorded, (int, float)) or not isinstance(current, (int, float)):
        return False
    return float(recorded) == float(current)


def real_evaluator_gaps(document: Mapping[str, object]) -> list[str]:
    """Gaps that keep a Docker campaign from being treated as an approved solver run."""
    missing: list[str] = []
    if document.get("approved") is not True:
        missing.append("approved is false")
    if document.get("allow_preliminary_optimization") is not True:
        missing.append("explicit preliminary opt-in is missing")
    if document.get("search_started") is True:
        missing.append("this draft must not already say search_started")
    raw_domain = document.get("domain")
    domain = cast(dict[str, object], raw_domain) if isinstance(raw_domain, dict) else {}
    if domain.get("approved") is not True:
        missing.append(
            "Nick-approved parameter names, units, bounds, and fixed inputs are missing"
        )
    resources = document.get("resources")
    if not isinstance(document.get("objective_name"), str) or not isinstance(resources, dict):
        missing.append("a team-confirmed objective and a real Docker executor budget are missing")
    try:
        normalized = normalize_config(document)
    except PreflightError as exc:
        missing.append(str(exc))
        normalized = None
    chosen = normalized if normalized is not None else document
    evaluator = chosen.get("evaluator")
    data_class = chosen.get("data_class")
    if evaluator != "openems":
        missing.append("real evaluator command evaluate_slot.py is not selected")
    if data_class != "OPENEMS_PRELIMINARY":
        missing.append("this route is limited to an OPENEMS_PRELIMINARY campaign")
    resource_map = cast(dict[str, object], resources) if isinstance(resources, dict) else {}
    for name in (
        "case_timeout_seconds",
        "cpu_budget",
        "reference_timeout_seconds",
        "silicon_timeout_seconds",
        "memory",
        "memory_budget",
        "threads_per_evaluation",
        "workers",
    ):
        if name not in resource_map:
            missing.append(f"resources.{name} is missing")
    fit = _memory_budget_problem(resource_map)
    if fit is not None:
        missing.append(fit)
    return missing


def plan_real_evaluator(document: Mapping[str, object], *, image_id: str) -> dict[str, object]:
    """Describe the evaluator command. This does not create a container or a directory."""
    resources = document.get("resources")
    resource_map = cast(dict[str, object], resources) if isinstance(resources, dict) else {}
    command = [
        "python3",
        "/repo/scripts/evaluate_slot.py",
        "/inputs/<request>.json",
        "/work/evaluation",
        "--execution-mode",
        "local",
        "--reference-timeout",
        str(resource_map.get("reference_timeout_seconds", "")),
        "--silicon-timeout",
        str(resource_map.get("silicon_timeout_seconds", "")),
        "--cpu-budget",
        str(resource_map.get("threads_per_evaluation", "")),
    ]
    profile = document.get("environment_profile")
    if isinstance(profile, Mapping) and "docker_image" in profile:
        if resolve_docker_image(document) != image_id:
            raise PreflightError("configured Docker image differs from the execution image")
    missing = real_evaluator_gaps(document)
    if not image_id.startswith("sha256:") or len(image_id) <= 7:
        missing.append("image identity is missing")
    return {
        "command": command,
        "container_cpus": resource_map.get("threads_per_evaluation"),
        "container_memory": resource_map.get("memory"),
        "containers_started": False,
        "cpu_budget": resource_map.get("cpu_budget"),
        "execution_kind": "evaluator",
        "image_id": image_id,
        "missing": missing,
        "omp_threads": resource_map.get("threads_per_evaluation"),
        "ready": not missing,
        "solver_ran": False,
        "source_files": list(EVALUATOR_PIPELINE),
    }


def open_evaluator_execution(
    out_dir: Path,
    document: Mapping[str, object],
    *,
    runtime: Any,
    image_id: str,
    baseline: Mapping[str, object],
    gateway_type: type[DockerGateway] = DockerGateway,
    max_wall_seconds: float | None = None,
    max_failed_evaluations: int | None = None,
) -> AdaptiveSession:
    """Create one evaluator campaign and bind it to the existing controller."""
    plan = plan_real_evaluator(document, image_id=image_id)
    raw_missing = plan["missing"]
    gaps: list[str] = []
    if isinstance(raw_missing, list):
        gaps.extend(str(item) for item in cast(list[object], raw_missing))
    if gaps:
        raise PreflightError("; ".join(gaps))
    mode_problem = execution_mode_problem(
        runtime,
        execution_kind="evaluator",
        data_origin=None,
        document=document,
    )
    if mode_problem is not None:
        raise PreflightError(mode_problem)
    if out_dir.exists():
        raise FileExistsError(f"{out_dir} already exists")
    normalized = normalize_config(document)
    out_dir.mkdir(parents=True)
    snapshot_evaluator_source(out_dir / "source")
    campaign_root = out_dir / "campaign"
    create_campaign(dict(document), campaign_root)
    resources = cast(dict[str, object], normalized["resources"])
    memory = resources.get("memory")
    threads = resources.get("threads_per_evaluation")
    if not isinstance(memory, str) or isinstance(threads, bool) or not isinstance(threads, int):
        raise PreflightError("evaluator CPU and memory resources are incomplete")
    gateway = gateway_type(
        runtime,
        image_id=image_id,
        campaign_id=str(normalized["campaign_id"]),
        source_dir=out_dir / "source",
        execution_kind="evaluator",
        memory=memory,
        cpus=threads,
        omp_threads=threads,
        case_timeout=float(_optional_int(resources.get("case_timeout_seconds"), 1)),
        reference_timeout=float(_optional_int(resources.get("reference_timeout_seconds"), 1)),
        silicon_timeout=float(_optional_int(resources.get("silicon_timeout_seconds"), 1)),
    )
    return prepare_execution(
        campaign_root,
        out_dir / "execution",
        baseline,
        data_origin=_execution_origin(runtime),
        gateway=gateway,
        max_wall_seconds=max_wall_seconds,
        max_failed_evaluations=max_failed_evaluations,
    )


def _execution_origin(runtime: object) -> str:
    """Choose the origin when the execution is created. Resume reuses the stored value."""
    if _executes_solver(runtime):
        return "OPENEMS_PRELIMINARY"
    return "INJECTED_SOFTWARE_TEST"


def _executes_solver(runtime: object) -> bool:
    return getattr(runtime, "executes_solver", False) is True


def _real_execution_enabled(document: Mapping[str, object] | None) -> bool:
    if document is None:
        return False
    profile = document.get("environment_profile")
    if not isinstance(profile, dict):
        return False
    return cast(dict[str, object], profile).get("real_execution_enabled") is True


def execution_mode_problem(
    runtime: object,
    *,
    execution_kind: str,
    data_origin: str | None,
    document: Mapping[str, object] | None,
) -> str | None:
    """Refuse a solver-capable evaluator unless the existing flag and origin agree.

    A fixture may use the real Docker transport. Status and cancel do not call this.
    An old identity is not rewritten here.
    """
    if execution_kind == "fixture":
        return None
    if execution_kind != "evaluator":
        return None
    solver = _executes_solver(runtime)
    if not solver:
        if data_origin == "OPENEMS_PRELIMINARY":
            return "a recorded solver execution cannot resume on a software runtime"
        return None
    if data_origin not in {None, "OPENEMS_PRELIMINARY"}:
        return "injected evaluator execution cannot resume on a solver-capable runtime"
    if not _real_execution_enabled(document):
        return (
            "environment_profile.real_execution_enabled is not true; "
            "a solver-capable runtime was not started"
        )
    return None


def _memory_budget_problem(resources: Mapping[str, object]) -> str | None:
    per_text = resources.get("memory")
    total_text = resources.get("memory_budget")
    workers = resources.get("workers")
    if not isinstance(per_text, str) or not isinstance(total_text, str):
        return None
    if isinstance(workers, bool) or not isinstance(workers, int):
        return None
    try:
        per_job = memory_bytes(per_text)
        total = memory_bytes(total_text)
    except PreflightError:
        return None
    if workers * per_job > total:
        return "container memory does not fit the memory budget"
    return None


def recorded_execution_status(execution: Path) -> dict[str, object]:
    """Read solver activity from the execution record. A Docker backend is not evidence."""
    origin = "unknown"
    kind = "unknown"
    identity_path = execution / "identity.json"
    if identity_path.is_file():
        try:
            raw = json.loads(identity_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            raw = None
        if isinstance(raw, dict):
            identity = cast(dict[str, object], raw)
            recorded_origin = identity.get("data_origin")
            recorded_kind = identity.get("execution_kind")
            if isinstance(recorded_origin, str):
                origin = recorded_origin
            if isinstance(recorded_kind, str):
                kind = recorded_kind
    return {
        "data_origin": origin,
        "physically_validated": False,
        "solver_ran": _recorded_solver_ran(execution, origin, kind),
    }


def _recorded_solver_ran(execution: Path, origin: str, kind: str) -> bool:
    if kind == "fixture" or origin in {"INJECTED_DOCKER", "INJECTED_SOFTWARE_TEST", "injected"}:
        return False
    if origin != "OPENEMS_PRELIMINARY" or kind != "evaluator":
        return False
    for path in sorted(execution.glob("cases/*/attempt-*/attempt.json")):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(raw, dict):
            continue
        attempt = cast(dict[str, object], raw)
        if attempt.get("status") != "completed" or attempt.get("log_status") != "collected":
            continue
        if attempt.get("container_exit") != 0:
            continue
        result_path = path.parent / "evaluation" / "result.json"
        try:
            result_raw = json.loads(result_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(result_raw, dict):
            result = cast(dict[str, object], result_raw)
            if result.get("solver_ran") is False:
                continue
        return True
    return False


def preliminary_fixture_config(concurrency: int) -> dict[str, object]:
    """Short approved fixture config. It is not the team search draft."""
    return _demo_config(concurrency)


def preliminary_fixture_baseline() -> dict[str, object]:
    """Frozen baseline document used only by the fixture."""
    return _demo_baseline()


def _stop_owned(gateway: DockerGateway) -> None:
    for container_id in list(gateway.owned):
        try:
            gateway.docker.stop(container_id)
            gateway.docker.remove(container_id)
        except (OSError, RuntimeError):
            continue


def _timestamps(attempt: Mapping[str, Any]) -> dict[str, object]:
    started = attempt.get("started_at", attempt.get("dispatched_at"))
    completed = attempt.get("ended_at")
    if isinstance(started, (int, float)) and isinstance(completed, (int, float)):
        return {"clock": "wall_utc", "completed": float(completed), "started": float(started)}
    return {"clock": "unknown", "completed": None, "started": None}


def unqualified_failure_count(
    campaign_root: Path, *, exclude: frozenset[str] = frozenset()
) -> int:
    """Count told failure or ineligible results. Logs and unknown daemons are not scores."""
    from adaptive.state import read_events

    if not (campaign_root / "events.jsonl").is_file():
        return 0
    seen: set[str] = set()
    count = 0
    for event in read_events(campaign_root):
        if event.get("type") != "result":
            continue
        payload = event.get("payload")
        if not isinstance(payload, dict):
            continue
        body = cast(dict[str, object], payload)
        request_id = body.get("request_id")
        if body.get("kind") not in {"failure", "ineligible"} or not isinstance(request_id, str):
            continue
        if request_id in seen or request_id in exclude:
            continue
        seen.add(request_id)
        count += 1
    return count


def _state_started_at(execution_root: Path) -> float | None:
    path = execution_root / "state.json"
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict):
        return None
    started = cast(dict[str, object], raw).get("started_at")
    if isinstance(started, bool) or not isinstance(started, (int, float)):
        return None
    return float(started)


def _stored_limit(execution_root: Path, key: str) -> object:
    try:
        identity = load_execution_identity(execution_root)
    except DockerPaused:
        return None
    return identity.get(key)


def _optional_int(value: object, default: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return value


def _write(path: Path, value: Mapping[str, object] | dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def resolve_docker_image(document: Mapping[str, object] | None = None) -> str:
    """Resolve a new campaign's immutable image; historical defaults keep their pin."""
    profile = document.get("environment_profile") if document is not None else None
    if profile is None:
        return PINNED_OPENEMS_IMAGE
    if not isinstance(profile, Mapping):
        raise PreflightError("environment_profile must be an object")
    profile = cast(Mapping[str, object], profile)
    image = profile.get("docker_image", PINNED_OPENEMS_IMAGE)
    if not isinstance(image, str) or re.fullmatch(r"sha256:[0-9a-f]{64}", image) is None:
        raise PreflightError(
            "environment_profile.docker_image must be sha256: plus 64 lowercase hex digits"
        )
    return image
