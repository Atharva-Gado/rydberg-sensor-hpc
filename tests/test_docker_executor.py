"""Docker backend boundaries. Fixture scores are injected; openEMS is not run."""

from __future__ import annotations

import hashlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

from adaptive.docker_gateway import (
    DockerGateway,
    DockerPaused,
    snapshot_evaluator_source,
    snapshot_fixture_source,
    write_execution_identity,
)
from adaptive.scheduler_loop import (
    AdaptiveSession,
    execution_mode_problem,
    plan_real_evaluator,
    preliminary_fixture_baseline,
    preliminary_fixture_config,
    prepare_execution,
    reopen_execution,
)
from adaptive.state import create_campaign, open_campaign, status

ROOT = Path(__file__).resolve().parents[1]
TRIAL_CONFIG = ROOT / "configs" / "adaptive" / "mac_real_trial.json"
TRIAL_DRAFT = ROOT / "configs" / "adaptive" / "mac_preliminary_draft.json"
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))


class FakeRuntime:
    """Software transport. Tests opt into executes_solver only for the flag contract."""

    executes_solver = False

    def __init__(self) -> None:
        self.containers: dict[str, dict[str, object]] = {}
        self.created: list[str] = []
        self.stopped: list[str] = []
        self.removed: list[str] = []

    def create(self, argv: list[str]) -> str:
        name = argv[argv.index("--name") + 1]
        labels: dict[str, str] = {}
        for index, item in enumerate(argv):
            if item == "--label":
                key, value = argv[index + 1].split("=", 1)
                labels[key] = value
        container_id = f"c{len(self.containers) + 1}"
        self.containers[container_id] = {
            "argv": argv,
            "exit_code": None,
            "labels": labels,
            "name": name,
            "running": False,
            "status": "created",
        }
        self.created.append(container_id)
        return container_id

    def start_container(self, container_id: str) -> None:
        self.containers[container_id]["running"] = True
        self.containers[container_id]["status"] = "running"

    def inspect_container(self, container_id: str) -> dict[str, object]:
        item = self.containers[container_id]
        if item.get("fail_inspect") is True:
            raise subprocess.TimeoutExpired(["docker", "inspect", container_id], 20)
        return {
            "exit_code": item.get("exit_code"),
            "finished_at": None,
            "running": item.get("running") is True,
            "started_at": None,
            "status": item.get("status"),
        }

    def container_logs(self, container_id: str) -> str:
        del container_id
        return "INJECTED Docker fixture\nsolver_ran=false\n"

    def stop(self, container_id: str) -> str:
        self.stopped.append(container_id)
        item = self.containers[container_id]
        item["running"] = False
        item["status"] = "exited"
        item["exit_code"] = 137
        return "stopped"

    def remove(self, container_id: str) -> str:
        self.removed.append(container_id)
        return "removed"

    def find_containers(
        self, name: str, labels: Mapping[str, str]
    ) -> list[dict[str, object]]:
        found: list[dict[str, object]] = []
        for container_id, item in self.containers.items():
            if item.get("name") != name:
                continue
            observed = cast(dict[str, str], item.get("labels", {}))
            if any(observed.get(key) != value for key, value in labels.items()):
                continue
            view = self.inspect_container(container_id)
            view["id"] = container_id
            view["name"] = name
            found.append(view)
        return found


def fixture_session(
    root: Path, runtime: FakeRuntime, concurrency: int = 1,
) -> AdaptiveSession:
    """Public software fixture; never starts Docker or a solver."""
    config = preliminary_fixture_config(concurrency)
    config["budget"] = 1
    campaign = create_campaign(config, root / "campaign")
    gateway = DockerGateway(
        runtime,
        image_id="sha256:fixture",
        campaign_id=str(config["campaign_id"]),
        source_dir=root / "source",
    )
    return prepare_execution(
        campaign.root,
        root / "execution",
        preliminary_fixture_baseline(),
        data_origin="INJECTED_DOCKER",
        gateway=gateway,
    )


class GatewayTests(unittest.TestCase):
    def test_real_origin_does_not_default_to_injected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            campaign = create_campaign(preliminary_fixture_config(1), root / "campaign")
            with self.assertRaises(RuntimeError):
                prepare_execution(
                    campaign.root,
                    root / "execution",
                    preliminary_fixture_baseline(),
                    data_origin="mac-docker",
                )
            self.assertFalse((root / "execution").exists())

    def test_journal_reservation_is_restored_without_another_ask(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            campaign = create_campaign(preliminary_fixture_config(1), root / "campaign")
            session = prepare_execution(
                campaign.root,
                root / "execution",
                preliminary_fixture_baseline(),
                data_origin="injected",
            )
            session.reserve_without_queue(1)
            session.ledger["requests"] = {}
            session.controller.state["tasks"] = []
            session.sync(session.controller)
            tasks = cast(list[object], session.controller.state["tasks"])
            self.assertEqual(len(tasks), 1)
            self.assertEqual(status(open_campaign(campaign.root))["issued"], 1)
            gateway = cast(object, session.gateway)
            self.assertEqual(getattr(gateway, "starts", None), 0)
            session.close()

    def test_create_crash_adopts_the_same_container(self) -> None:
        runtime = FakeRuntime()
        gateway = DockerGateway(
            runtime,
            image_id="sha256:fixture",
            campaign_id="fixture",
            source_dir=Path("/tmp/source"),
        )
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "execution" / "cases" / "req-0001" / "attempt-001"
            directory.mkdir(parents=True)
            _arm_attempt(directory)
            gateway.drop_id_once = True
            with self.assertRaises(RuntimeError):
                gateway.starter(directory, ["python"], [0])
            self.assertEqual(runtime.created, ["c1"])
            started = gateway.starter(directory, ["python"], [0])
            self.assertEqual(runtime.created, ["c1"])
            self.assertEqual(started["container_id"], "c1")
            self.assertEqual(started["token"], "docker")
            argv = cast(list[str], runtime.containers["c1"]["argv"])
            self.assertNotIn("--rm", argv)
            self.assertIn("python3", argv)

    def test_ambiguous_container_pauses(self) -> None:
        runtime = FakeRuntime()
        gateway = DockerGateway(
            runtime,
            image_id="sha256:fixture",
            campaign_id="fixture",
            source_dir=Path("/tmp/source"),
        )
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "execution" / "cases" / "req-0001" / "attempt-001"
            directory.mkdir(parents=True)
            _arm_attempt(directory)
            gateway.starter(directory, ["python"], [0])
            raw_dispatch = json.loads((directory / "dispatch.json").read_text(encoding="utf-8"))
            dispatch = cast(dict[str, object], raw_dispatch)
            name = dispatch["name"]
            labels = dispatch["labels"]
            runtime.containers["c-extra"] = {
                "exit_code": None,
                "fail_inspect": False,
                "labels": labels,
                "name": name,
                "running": True,
                "status": "running",
            }
            (directory / "dispatch.json").unlink()
            with self.assertRaises(DockerPaused):
                gateway.starter(directory, ["python"], [0])

    def test_success_json_with_nonzero_exit_is_not_trained(self) -> None:
        report = self._run_one(exit_code=1, write_success=True)
        self.assertEqual(report["accepted"], 0)
        self.assertGreaterEqual(int(str(report["failed"])), 1)

    def test_matching_success_is_told_once(self) -> None:
        report = self._run_one(exit_code=0, write_success=True)
        self.assertEqual(report["accepted"], 1)
        self.assertEqual(report["tell_status"], "noop")

    def test_unknown_inspect_keeps_the_slot(self) -> None:
        runtime = FakeRuntime()
        with tempfile.TemporaryDirectory() as tmp:
            session = self._session(Path(tmp), runtime, concurrency=1)
            session.controller.dispatch_once(session)
            self.assertEqual(runtime.created, ["c1"])
            runtime.containers["c1"]["fail_inspect"] = True
            session.controller.dispatch_once(session)
            self.assertEqual(runtime.created, ["c1"])
            self.assertEqual(session.controller.state["tasks"][0]["status"], "running")
            self.assertEqual(runtime.stopped, [])
            session.close()

    def test_cancel_stops_only_the_owned_container(self) -> None:
        runtime = FakeRuntime()
        with tempfile.TemporaryDirectory() as tmp:
            session = self._session(Path(tmp), runtime, concurrency=1)
            session.controller.dispatch_once(session)
            runtime.containers["other"] = {
                "exit_code": None,
                "labels": {},
                "name": "someone-else",
                "running": True,
                "status": "running",
            }
            controller = cast(Any, session.controller)
            controller.provider = session
            with patch("os.killpg") as kill:
                controller.cancel()
                kill.assert_not_called()
            self.assertEqual(runtime.stopped, ["c1"])
            self.assertNotIn("other", runtime.stopped)
            self.assertEqual(session.controller.state["tasks"][0]["status"], "cancelled")
            session.close()

    def _session(self, root: Path, runtime: FakeRuntime, concurrency: int = 1) -> AdaptiveSession:
        return fixture_session(root, runtime, concurrency)

    def _run_one(self, *, exit_code: int, write_success: bool) -> dict[str, object]:
        runtime = FakeRuntime()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            session = self._session(root, runtime)
            session.controller.dispatch_once(session)
            task = session.controller.state["tasks"][0]
            attempt = task["attempts"][-1]
            directory = Path(str(attempt["directory"]))
            if write_success:
                parameters = cast(dict[str, object], task["parameters"])
                _write_success(directory / "evaluation", parameters)
            runtime.containers["c1"]["running"] = False
            runtime.containers["c1"]["status"] = "exited"
            runtime.containers["c1"]["exit_code"] = exit_code
            session.controller.dispatch_once(session)
            viewed = status(open_campaign(root / "campaign"))
            request_id = str(task["id"])
            if exit_code == 0:
                session.set_request_phase(request_id, "telling")
                session.sync(session.controller)
            record = cast(dict[str, object], session.ledger["requests"][request_id])
            session.close()
            return {
                "accepted": viewed["accepted"],
                "failed": viewed["failed"],
                "tell_status": record.get("tell_status"),
            }


def _write_success(output: Path, frozen: dict[str, object]) -> None:
    output.mkdir(parents=True)
    for mode in ("reference", "silicon"):
        case = output / mode
        case.mkdir()
        (case / "E_slot.h5").write_bytes(b"INJECTED fixture field\n")
        (case / "solver.log").write_text("INJECTED\n", encoding="utf-8")
    score = 1.25
    (output / "metrics.json").write_text(
        json.dumps({"metrics": {"mean_field_enhancement": score}}),
        encoding="utf-8",
    )
    (output / "result.json").write_text(json.dumps({
        "cases": {
            mode: {"logged_stopping_check_passed": True, "solver_exit_code": 0, "threads": 1}
            for mode in ("reference", "silicon")
        },
        "input": frozen,
        "metrics": {"mean_field_enhancement": score},
        "objective": {
            "direction": "maximize",
            "name": "mean_field_enhancement",
            "units": "dimensionless",
            "value": score,
        },
        "optimization_ready": False,
        "schema_version": 1,
        "status": "completed_preliminary",
    }), encoding="utf-8")


def _work_mount(argv: list[str]) -> Path:
    for index, item in enumerate(argv):
        if item == "-v" and index + 1 < len(argv) and argv[index + 1].endswith(":/work"):
            return Path(argv[index + 1][: -len(":/work")])
    raise AssertionError("container argv has no /work mount")


def score_container(item: dict[str, object], value: float) -> None:
    argv = [str(part) for part in cast(list[object], item["argv"])]
    work = _work_mount(argv)
    frozen_path = work.parents[2] / "inputs" / f"{work.parent.name}.json"
    frozen = cast(dict[str, object], json.loads(frozen_path.read_text(encoding="utf-8")))
    _write_scored(work / "evaluation", frozen, value)


def _write_scored(output: Path, frozen: dict[str, object], value: float) -> None:
    output.mkdir(parents=True)
    threads = 1
    numerics = frozen.get("numerics")
    if isinstance(numerics, dict):
        raw_threads = cast(dict[str, object], numerics).get("threads")
        if isinstance(raw_threads, int) and not isinstance(raw_threads, bool):
            threads = raw_threads
    for mode in ("reference", "silicon"):
        case = output / mode
        case.mkdir()
        (case / "E_slot.h5").write_bytes(b"INJECTED software field\n")
        (case / "solver.log").write_text("INJECTED\n", encoding="utf-8")
    (output / "metrics.json").write_text(
        json.dumps({"metrics": {"mean_field_enhancement": value}}),
        encoding="utf-8",
    )
    (output / "result.json").write_text(json.dumps({
        "cases": {
            mode: {
                "logged_stopping_check_passed": True,
                "solver_exit_code": 0,
                "threads": threads,
            }
            for mode in ("reference", "silicon")
        },
        "input": frozen,
        "metrics": {"mean_field_enhancement": value},
        "objective": {
            "direction": "maximize",
            "name": "mean_field_enhancement",
            "units": "dimensionless",
            "value": value,
        },
        "optimization_ready": False,
        "schema_version": 1,
        "status": "completed_preliminary",
    }), encoding="utf-8")


def _arm_attempt(directory: Path, execution_id: str = "exec-direct-0001") -> None:
    execution = directory.parents[2]
    execution.mkdir(parents=True, exist_ok=True)
    task_id = directory.parent.name
    inputs = execution / "inputs"
    inputs.mkdir(exist_ok=True)
    payload = {"geometry": {"rail_width_mm": 2.0}, "schema_version": 1}
    path = inputs / f"{task_id}.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    write_execution_identity(execution, {
        "campaign_id": "fixture",
        "case_timeout": 90,
        "config_digest": "config",
        "cpus": 1,
        "execution_id": execution_id,
        "execution_kind": "fixture",
        "image_id": "sha256:fixture",
        "memory": "256m",
        "source_sha256": None,
    })
    bridge = {
        "requests": {task_id: {"input_path": str(path), "input_sha256": digest}},
        "schema_version": 1,
    }
    (execution / "bridge.json").write_text(json.dumps(bridge), encoding="utf-8")


class IdentityBoundaryTests(unittest.TestCase):
    def test_two_executions_do_not_share_or_cancel_a_container(self) -> None:
        runtime = FakeRuntime()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "first").mkdir()
            (root / "second").mkdir()
            first = self._session(root / "first", runtime)
            second = self._session(root / "second", runtime)
            first.controller.dispatch_once(first)
            second.controller.dispatch_once(second)
            first_attempt = first.controller.state["tasks"][0]["attempts"][0]
            second_attempt = second.controller.state["tasks"][0]["attempts"][0]
            self.assertEqual(runtime.created, ["c1", "c2"])
            self.assertNotEqual(first_attempt["container_id"], second_attempt["container_id"])
            outcome = second.gateway.cancel(second.controller.state["tasks"][0], second_attempt)
            self.assertEqual(outcome, "cancelled")
            self.assertEqual(runtime.stopped, ["c2"])
            self.assertEqual(runtime.containers["c1"]["running"], True)
            first.close()
            second.close()

    def test_mutated_input_is_not_trained(self) -> None:
        runtime = FakeRuntime()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            session = self._session(root, runtime)
            session.controller.dispatch_once(session)
            task = session.controller.state["tasks"][0]
            attempt = task["attempts"][-1]
            record = cast(dict[str, Any], session.ledger["requests"][task["id"]])
            original = cast(dict[str, object], task["parameters"])
            mutated = json.loads(json.dumps(original))
            mutated["geometry"]["rail_width_mm"] = 2.3
            Path(str(record["input_path"])).write_text(json.dumps(mutated), encoding="utf-8")
            _write_success(Path(str(attempt["directory"])) / "evaluation", mutated)
            runtime.containers["c1"]["running"] = False
            runtime.containers["c1"]["status"] = "exited"
            runtime.containers["c1"]["exit_code"] = 0
            session.controller.dispatch_once(session)
            viewed = status(open_campaign(root / "campaign"))
            self.assertEqual(viewed["accepted"], 0)
            self.assertEqual(record["phase"], "isolated")
            self.assertTrue(session.paused)
            session.close()

    def test_controller_create_crash_reopens_the_same_attempt(self) -> None:
        runtime = FakeRuntime()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            session = self._session(root, runtime)
            cast(DockerGateway, session.gateway).drop_id_once = True
            with self.assertRaises(RuntimeError):
                session.controller.dispatch_once(session)
            session.close()
            gateway = DockerGateway(
                runtime,
                image_id="sha256:fixture",
                campaign_id="injected-preliminary",
                source_dir=root / "source",
            )
            resumed = reopen_execution(
                root / "campaign",
                root / "execution",
                preliminary_fixture_baseline(),
                data_origin="INJECTED_DOCKER",
                gateway=gateway,
            )
            resumed.controller.dispatch_once(resumed)
            self.assertEqual(runtime.created, ["c1"])
            task = resumed.controller.state["tasks"][0]
            self.assertEqual(len(task["attempts"]), 1)
            self.assertEqual(task["attempts"][0]["container_id"], "c1")
            resumed.close()

    def test_intent_without_a_container_creates_once_on_resume(self) -> None:
        runtime = FakeRuntime()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            session = self._session(root, runtime)
            cast(DockerGateway, session.gateway).crash_before_create = True
            with self.assertRaises(RuntimeError):
                session.controller.dispatch_once(session)
            session.close()
            gateway = DockerGateway(
                runtime,
                image_id="sha256:fixture",
                campaign_id="injected-preliminary",
                source_dir=root / "source",
            )
            resumed = reopen_execution(
                root / "campaign",
                root / "execution",
                preliminary_fixture_baseline(),
                data_origin="INJECTED_DOCKER",
                gateway=gateway,
            )
            resumed.controller.dispatch_once(resumed)
            self.assertEqual(runtime.created, ["c1"])
            self.assertEqual(len(resumed.controller.state["tasks"][0]["attempts"]), 1)
            resumed.close()

    def test_started_container_is_adopted_without_a_second_create(self) -> None:
        runtime = FakeRuntime()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            session = self._session(root, runtime)
            session.controller.dispatch_once(session)
            session.close()
            state_path = root / "execution" / "state.json"
            state = json.loads(state_path.read_text(encoding="utf-8"))
            state["tasks"][0]["attempts"] = []
            state["tasks"][0]["status"] = "pending"
            state_path.write_text(json.dumps(state), encoding="utf-8")
            gateway = DockerGateway(
                runtime,
                image_id="sha256:fixture",
                campaign_id="injected-preliminary",
                source_dir=root / "source",
            )
            resumed = reopen_execution(
                root / "campaign",
                root / "execution",
                preliminary_fixture_baseline(),
                data_origin="INJECTED_DOCKER",
                gateway=gateway,
            )
            resumed.controller.dispatch_once(resumed)
            self.assertEqual(runtime.created, ["c1"])
            self.assertEqual(len(resumed.controller.state["tasks"][0]["attempts"]), 1)
            resumed.close()

    def test_stop_while_daemon_still_running_keeps_the_slot(self) -> None:
        class StillRunning(FakeRuntime):
            def stop(self, container_id: str) -> str:
                self.stopped.append(container_id)
                return "stopped"

        runtime = StillRunning()
        with tempfile.TemporaryDirectory() as tmp:
            session = self._session(Path(tmp), runtime)
            session.controller.dispatch_once(session)
            task = session.controller.state["tasks"][0]
            attempt = task["attempts"][0]
            self.assertEqual(session.gateway.cancel(task, attempt), "unknown")
            record = json.loads((Path(str(attempt["directory"])) / "attempt.json").read_text())
            self.assertEqual(record["status"], "running")
            self.assertEqual(runtime.containers["c1"]["running"], True)
            self.assertEqual(runtime.removed, [])
            attempt["dispatched_at"] = 1
            cast(DockerGateway, session.gateway).case_timeout = 1
            self.assertEqual(session.gateway.refresh(task, attempt), "unknown")
            self.assertEqual(runtime.removed, [])
            session.close()

    def test_cancel_inspect_timeout_does_not_escape(self) -> None:
        runtime = FakeRuntime()
        with tempfile.TemporaryDirectory() as tmp:
            session = self._session(Path(tmp), runtime)
            session.controller.dispatch_once(session)
            runtime.containers["c1"]["fail_inspect"] = True
            task = session.controller.state["tasks"][0]
            outcome = session.gateway.cancel(task, task["attempts"][0])
            self.assertEqual(outcome, "unknown")
            self.assertEqual(task["status"], "running")
            session.close()

    def test_terminal_result_is_told_once_by_a_new_session(self) -> None:
        runtime = FakeRuntime()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            session = self._session(root, runtime)
            session.controller.dispatch_once(session)
            task = session.controller.state["tasks"][0]
            attempt = task["attempts"][-1]
            parameters = cast(dict[str, object], task["parameters"])
            _write_success(Path(str(attempt["directory"])) / "evaluation", parameters)
            runtime.containers["c1"]["running"] = False
            runtime.containers["c1"]["status"] = "exited"
            runtime.containers["c1"]["exit_code"] = 0
            controller = cast(Any, session.controller)
            controller.provider = session
            controller.poll()
            self.assertEqual(task["status"], "completed")
            self.assertNotEqual(session.ledger["requests"][task["id"]]["phase"], "told")
            session.close()
            resumed = self._reopen(root, runtime)
            resumed.controller.dispatch_once(resumed)
            viewed = status(open_campaign(root / "campaign"))
            self.assertEqual(viewed["accepted"], 1)
            resumed.set_request_phase(str(task["id"]), "telling")
            resumed.sync(resumed.controller)
            record = cast(dict[str, Any], resumed.ledger["requests"][str(task["id"])])
            self.assertEqual(record["tell_status"], "noop")
            self.assertEqual(status(open_campaign(root / "campaign"))["accepted"], 1)
            resumed.close()

    def test_journal_reservation_survives_a_new_session(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            session = self._session(root, FakeRuntime())
            session.reserve_without_queue(1)
            bridge = root / "execution" / "bridge.json"
            bridge.write_text(json.dumps({"requests": {}, "schema_version": 1}), encoding="utf-8")
            session.ledger["requests"] = {}
            session.controller.state["tasks"] = []
            session.close()
            resumed = self._reopen(root, FakeRuntime())
            resumed.sync(resumed.controller)
            self.assertEqual(len(cast(list[object], resumed.controller.state["tasks"])), 1)
            self.assertEqual(status(open_campaign(root / "campaign"))["issued"], 1)
            self.assertEqual(resumed.gateway.starts, 0)
            resumed.close()

    def test_missing_identity_refuses_resume(self) -> None:
        runtime = FakeRuntime()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            session = self._session(root, runtime)
            session.close()
            (root / "execution" / "identity.json").unlink()
            gateway = DockerGateway(
                runtime,
                image_id="sha256:fixture",
                campaign_id="injected-preliminary",
                source_dir=root / "source",
            )
            with self.assertRaises(RuntimeError):
                reopen_execution(
                    root / "campaign",
                    root / "execution",
                    preliminary_fixture_baseline(),
                    data_origin="INJECTED_DOCKER",
                    gateway=gateway,
                )

    def test_modified_pipeline_helper_is_not_trained(self) -> None:
        runtime = FakeRuntime()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            session = self._session(root, runtime, execution_kind="evaluator")
            session.controller.dispatch_once(session)
            helper = root / "source" / "scripts" / "build_slot.m"
            helper.write_text(
                helper.read_text(encoding="utf-8") + "\n% mutated\n",
                encoding="utf-8",
            )
            task = session.controller.state["tasks"][0]
            attempt = task["attempts"][0]
            _write_success(Path(str(attempt["directory"])) / "evaluation", task["parameters"])
            runtime.containers["c1"].update(running=False, status="exited", exit_code=0)
            session.controller.dispatch_once(session)
            viewed = status(open_campaign(root / "campaign"))
            record = cast(dict[str, object], session.ledger["requests"][task["id"]])
            self.assertEqual(viewed["accepted"], 0)
            self.assertTrue(session.paused)
            self.assertEqual(record["phase"], "isolated")
            self.assertEqual(runtime.created, ["c1"])
            session.close()

    def test_stage_timeout_change_is_not_dispatched(self) -> None:
        runtime = FakeRuntime()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            session = self._session(root, runtime, execution_kind="evaluator")
            gateway = cast(DockerGateway, session.gateway)
            gateway.reference_timeout = 1
            gateway.silicon_timeout = 2
            session.controller.dispatch_once(session)
            self.assertIn("reference_timeout", session.pause_reason)
            self.assertEqual(runtime.created, [])
            self.assertEqual(status(open_campaign(root / "campaign"))["accepted"], 0)
            self.assertTrue(session.paused)
            session.close()

    def test_resume_rejects_a_changed_baseline(self) -> None:
        runtime = FakeRuntime()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            session = self._session(root, runtime)
            identity = (root / "execution" / "identity.json").read_bytes()
            session.close()
            changed = preliminary_fixture_baseline()
            material = cast(dict[str, object], changed["material"])
            material["silicon_relative_permittivity"] = 99.0
            gateway = DockerGateway(
                runtime,
                image_id="sha256:fixture",
                campaign_id="injected-preliminary",
                source_dir=root / "source",
            )
            with self.assertRaises(RuntimeError):
                reopen_execution(
                    root / "campaign",
                    root / "execution",
                    changed,
                    data_origin="INJECTED_DOCKER",
                    gateway=gateway,
                )
            self.assertEqual(status(open_campaign(root / "campaign"))["accepted"], 0)
            self.assertEqual((root / "execution" / "identity.json").read_bytes(), identity)
            self.assertFalse(list((root / "execution" / "cases").glob("*")))

    def test_cleanup_crashes_resume_one_container_and_one_tell(self) -> None:
        flags = (
            "crash_before_terminal",
            "crash_before_remove",
            "crash_after_remove",
            "crash_after_cleanup",
        )
        for flag in flags:
            with self.subTest(flag=flag):
                runtime: FakeRuntime
                if flag in {"crash_after_remove", "crash_after_cleanup"}:
                    runtime = _ForgetfulRuntime()
                else:
                    runtime = FakeRuntime()
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    session = self._session(root, runtime)
                    session.controller.dispatch_once(session)
                    task = session.controller.state["tasks"][0]
                    attempt = task["attempts"][0]
                    parameters = cast(dict[str, object], task["parameters"])
                    _write_success(Path(str(attempt["directory"])) / "evaluation", parameters)
                    runtime.containers["c1"].update(running=False, status="exited", exit_code=0)
                    setattr(cast(DockerGateway, session.gateway), flag, True)
                    with self.assertRaises(RuntimeError):
                        session.controller.dispatch_once(session)
                    session.close()
                    resumed = self._reopen(root, runtime)
                    resumed.controller.dispatch_once(resumed)
                    viewed = status(open_campaign(root / "campaign"))
                    resumed_task = resumed.controller.state["tasks"][0]
                    self.assertEqual(viewed["accepted"], 1)
                    self.assertEqual(len(resumed_task["attempts"]), 1)
                    self.assertEqual(runtime.created, ["c1"])
                    record = cast(dict[str, object], resumed.ledger["requests"][task["id"]])
                    self.assertEqual(record["phase"], "told")
                    resumed.close()

    def test_unconfirmed_remove_keeps_the_execution_terminal(self) -> None:
        runtime = _StickyRuntime()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            session = self._session(root, runtime)
            session.controller.dispatch_once(session)
            task = session.controller.state["tasks"][0]
            attempt = task["attempts"][0]
            outcome = cast(DockerGateway, session.gateway).cancel(task, attempt)
            record = json.loads(Path(str(attempt["directory"]), "attempt.json").read_text())
            self.assertEqual(outcome, "cancelled")
            self.assertEqual(record["status"], "cancelled")
            self.assertFalse(record["cleanup_complete"])
            self.assertIn("c1", runtime.containers)
            session.close()

    def test_real_evaluator_command_is_planned_and_not_started(self) -> None:
        fixture = preliminary_fixture_config(1)
        fixture["evaluator_backend"] = "evaluate_slot.py"
        refused = plan_real_evaluator(fixture, image_id="sha256:fixture")
        self.assertFalse(refused["ready"])
        self.assertIn(
            "real evaluator command evaluate_slot.py is not selected",
            cast(list[object], refused["missing"]),
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            baseline_path = root / "baseline.json"
            baseline_path.write_text(
                json.dumps(preliminary_fixture_baseline()), encoding="utf-8"
            )
            document = _test_only_evaluator_config(baseline_path)
            plan = plan_real_evaluator(document, image_id="sha256:fixture")
            self.assertTrue(plan["ready"])
            self.assertFalse(plan["solver_ran"])
            self.assertFalse(plan["containers_started"])
            command = cast(list[str], plan["command"])
            self.assertIn("/repo/scripts/evaluate_slot.py", command)
            runtime = FakeRuntime()
            copied = snapshot_evaluator_source(root / "source")
            self.assertIn("evaluate_slot.py", copied)
            session = self._session(root, runtime, execution_kind="evaluator")
            session.controller.dispatch_once(session)
            argv = cast(list[str], runtime.containers["c1"]["argv"])
            self.assertIn("/repo/scripts/evaluate_slot.py", argv)
            self.assertNotIn("/repo/scripts/docker_fixture_eval.py", argv)
            self.assertEqual(runtime.containers["c1"]["running"], True)
            session.close()

    def _session(
        self,
        root: Path,
        runtime: FakeRuntime,
        execution_kind: str = "fixture",
    ) -> AdaptiveSession:
        config = preliminary_fixture_config(1)
        config["budget"] = 1
        campaign = create_campaign(config, root / "campaign")
        gateway = DockerGateway(
            runtime,
            image_id="sha256:fixture",
            campaign_id=str(config["campaign_id"]),
            source_dir=root / "source",
            execution_kind=execution_kind,
        )
        return prepare_execution(
            campaign.root,
            root / "execution",
            preliminary_fixture_baseline(),
            data_origin="INJECTED_DOCKER",
            gateway=gateway,
        )

    def _reopen(self, root: Path, runtime: FakeRuntime) -> AdaptiveSession:
        gateway = DockerGateway(
            runtime,
            image_id="sha256:fixture",
            campaign_id="injected-preliminary",
            source_dir=root / "source",
        )
        return reopen_execution(
            root / "campaign",
            root / "execution",
            preliminary_fixture_baseline(),
            data_origin="INJECTED_DOCKER",
            gateway=gateway,
        )


class _ForgetfulRuntime(FakeRuntime):
    def remove(self, container_id: str) -> str:
        self.removed.append(container_id)
        self.containers.pop(container_id, None)
        return "removed"

    def inspect_container(self, container_id: str) -> dict[str, object]:
        if container_id not in self.containers:
            raise RuntimeError("No such container")
        return super().inspect_container(container_id)


class _StickyRuntime(FakeRuntime):
    def remove(self, container_id: str) -> str:
        self.removed.append(container_id)
        return "unconfirmed"


class _ExitRuntime(FakeRuntime):
    """Exit on the next inspect and optionally write one injected result."""

    def __init__(
        self,
        exit_code: int = 0,
        *,
        log_error: BaseException | None = None,
        write_result: bool = True,
    ) -> None:
        super().__init__()
        self.exit_code = exit_code
        self.log_error = log_error
        self.write_result = write_result
        self.log_ids: list[str] = []

    def inspect_container(self, container_id: str) -> dict[str, object]:
        item = self.containers[container_id]
        if item.get("running") is True and item.get("exit_code") is None:
            item["running"] = False
            item["status"] = "exited"
            item["exit_code"] = self.exit_code
            if self.write_result:
                score_container(item, 1.25)
        return super().inspect_container(container_id)

    def container_logs(self, container_id: str) -> str:
        self.log_ids.append(container_id)
        if self.log_error is not None:
            raise self.log_error
        return super().container_logs(container_id)


class _ClockRuntime(FakeRuntime):
    """Finish containers on a virtual clock so one run covers several refill rounds."""

    def __init__(self, clock: dict[str, float], *, slow: float = 30.0, fast: float = 5.0) -> None:
        super().__init__()
        self.clock = clock
        self.slow = slow
        self.fast = fast
        self.started: dict[str, float] = {}
        self.score = 1.0

    def start_container(self, container_id: str) -> None:
        super().start_container(container_id)
        self.started[container_id] = self.clock["now"]

    def inspect_container(self, container_id: str) -> dict[str, object]:
        item = self.containers[container_id]
        if item.get("running") is True and item.get("scored") is not True:
            began = self.started.get(container_id, self.clock["now"])
            duration = self.slow if container_id == "c1" else self.fast
            if self.clock["now"] >= 200 or self.clock["now"] - began >= duration:
                item["running"] = False
                item["status"] = "exited"
                item["exit_code"] = 0
                item["scored"] = True
                self.score += 0.25
                score_container(item, self.score)
        return super().inspect_container(container_id)


class _SignalRuntime(FakeRuntime):
    def __init__(self) -> None:
        super().__init__()
        self.handler: Any = None
        self.fired = False

    def inspect_container(self, container_id: str) -> dict[str, object]:
        if self.handler is not None and not self.fired:
            self.fired = True
            self.handler(signal.SIGINT, None)
        return super().inspect_container(container_id)


def _test_only_evaluator_config(baseline: Path) -> dict[str, object]:
    config = preliminary_fixture_config(1)
    config["budget"] = 1
    config["evaluator"] = "openems"
    config["baseline_config"] = str(baseline)
    config["environment_profile"] = {"real_execution_enabled": False}
    config["notes"] = "TEST ONLY software route. Not a team-approved physical range."
    resources = cast(dict[str, object], config["resources"])
    resources["memory"] = "512m"
    resources["memory_budget"] = "1g"
    return config


class CommandBoundaryTests(unittest.TestCase):
    def test_draft_dry_run_creates_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "DRAFT"
            completed = subprocess.run(
                [
                    str(ROOT / ".venv" / "bin" / "python"),
                    str(ROOT / "scripts" / "adaptive_search.py"),
                    "integration-run",
                    "--backend", "docker",
                    "--config", str(ROOT / "configs" / "adaptive" / "mac_preliminary_draft.json"),
                    "--out", str(out),
                    "--dry-run",
                ],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(completed.returncode, 2)
            self.assertIn("approved is false", completed.stdout)
            self.assertFalse(out.exists())

    def test_evaluator_route_tells_once_on_a_fake_runtime(self) -> None:
        import adaptive_search

        pinned = "sha256:f12cefed2424eba22f157b68eb0891cd930bb419e6167aa1a313b84496da2d57"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            baseline = preliminary_fixture_baseline()
            baseline_path = root / "baseline.json"
            baseline_path.write_text(json.dumps(baseline), encoding="utf-8")
            document = _test_only_evaluator_config(baseline_path)
            config_path = root / "config.json"
            config_path.write_text(json.dumps(document), encoding="utf-8")
            dry_out = root / "dry"
            dry = subprocess.run(
                [
                    str(ROOT / ".venv" / "bin" / "python"),
                    str(ROOT / "scripts" / "adaptive_search.py"),
                    "integration-run",
                    "--backend", "docker",
                    "--config", str(config_path),
                    "--out", str(dry_out),
                    "--dry-run",
                ],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(dry.returncode, 0, dry.stderr)
            self.assertIn("/repo/scripts/evaluate_slot.py", dry.stdout)
            self.assertIn(pinned, dry.stdout)
            self.assertIn("512m", dry.stdout)
            self.assertFalse(dry_out.exists())
            calls = {"n": 0}

            def unavailable() -> FakeRuntime:
                calls["n"] += 1
                raise RuntimeError("Docker engine is not available on PATH.")

            bare = root / "bare"
            with patch("adaptive.docker_gateway.real_runtime", unavailable):
                refused = adaptive_search.main([
                    "integration-run", "--backend", "docker",
                    "--config", str(config_path), "--out", str(bare),
                ])
            self.assertEqual(refused, 2)
            self.assertEqual(calls["n"], 1)
            self.assertFalse(bare.exists())
            runtime = _ExitRuntime()
            out = root / "run"

            def factory() -> _ExitRuntime:
                calls["n"] += 1
                return runtime

            with patch("adaptive.docker_gateway.real_runtime", factory):
                started = adaptive_search.main([
                    "integration-run", "--backend", "docker",
                    "--config", str(config_path), "--out", str(out),
                ])
            self.assertEqual(started, 0)
            self.assertEqual(runtime.created, ["c1"])
            viewed = status(open_campaign(out / "campaign"))
            self.assertEqual(viewed["accepted"], 1)
            identity = json.loads((out / "execution" / "identity.json").read_text())
            self.assertEqual(identity["data_origin"], "INJECTED_SOFTWARE_TEST")
            with patch("adaptive.docker_gateway.real_runtime", factory):
                again = adaptive_search.main([
                    "integration-resume", "--backend", "docker",
                    "--campaign", str(out / "campaign"),
                    "--execution", str(out / "execution"),
                ])
            self.assertEqual(again, 0)
            self.assertEqual(status(open_campaign(out / "campaign"))["accepted"], 1)
            self.assertEqual(runtime.created, ["c1"])


class LiveDockerTests(unittest.TestCase):
    def test_fixture_reaches_qlognei_while_a_container_is_pending(self) -> None:
        probe = subprocess.run(
            ["docker", "image", "inspect", "rydberg-openems:arm64"],
            check=False,
            capture_output=True,
        )
        if probe.returncode != 0:
            self.skipTest("rydberg-openems:arm64 is not available")
        from adaptive.scheduler_loop import run_docker_fixture_search

        with tempfile.TemporaryDirectory() as tmp:
            report = run_docker_fixture_search(Path(tmp) / "demo")
        self.assertEqual(report["label"], "INJECTED_DOCKER")
        self.assertEqual(report["selection_reason"], "qlognei")
        self.assertFalse(report["solver_ran"])
        self.assertEqual(report["physically_validated"], 0)
        self.assertGreaterEqual(int(str(report["qlognei_observations"])), 4)
        self.assertTrue(report["pending_candidate_during_refill"])
        self.assertIsNone(report["physical_optimum"])

    def test_active_cancel_leaves_the_other_execution_running(self) -> None:
        runtime, image_id = self._runtime()
        evidence = ROOT / "runs" / "adaptive-docker" / "20261123T2232-formal"
        evidence.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = self._live_session(root / "first", runtime, image_id, slow=True)
            second = self._live_session(root / "second", runtime, image_id, slow=True)
            try:
                first.controller.dispatch_once(first)
                second.controller.dispatch_once(second)
                settlement = first.cancel_running()
                self.assertEqual(settlement, "confirmed")
                second_attempt = second.controller.state["tasks"][0]["attempts"][0]
                second_id = str(second_attempt["container_id"])
                view = runtime.inspect_container(second_id)
                self.assertTrue(view["running"])
                first_identity = root / "first" / "execution" / "identity.json"
                (evidence / "active-cancel.json").write_text(json.dumps({
                    "first_execution": json.loads(first_identity.read_text()),
                    "second_container_still_running": view["running"],
                    "second_execution_id": json.loads(
                        (root / "second" / "execution" / "identity.json").read_text()
                    )["execution_id"],
                    "settlement": settlement,
                    "solver_ran": False,
                }, indent=2, sort_keys=True), encoding="utf-8")
            finally:
                _stop_gateway(first.gateway)
                _stop_gateway(second.gateway)
                first.close()
                second.close()

    def test_live_create_crash_adopts_one_container(self) -> None:
        runtime, image_id = self._runtime()
        evidence = ROOT / "runs" / "adaptive-docker" / "20261123T2232-formal"
        evidence.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            session = self._live_session(root, runtime, image_id, slow=True)
            try:
                cast(DockerGateway, session.gateway).drop_id_once = True
                with self.assertRaises(RuntimeError):
                    session.controller.dispatch_once(session)
                session.close()
                gateway = DockerGateway(
                    runtime,
                    image_id=image_id,
                    campaign_id="injected-docker-fixture",
                    source_dir=root / "source",
                    source_sha256=cast(DockerGateway, session.gateway).source_sha256,
                )
                resumed = reopen_execution(
                    root / "campaign",
                    root / "execution",
                    preliminary_fixture_baseline(),
                    data_origin="INJECTED_DOCKER",
                    gateway=gateway,
                )
                resumed.controller.dispatch_once(resumed)
                task = resumed.controller.state["tasks"][0]
                self.assertEqual(len(task["attempts"]), 1)
                container_id = str(task["attempts"][0]["container_id"])
                found = runtime.find_containers(
                    str(task["attempts"][0]["container_name"]),
                    {"rydberg.execution": json.loads(
                        (root / "execution" / "identity.json").read_text()
                    )["execution_id"]},
                )
                self.assertEqual([item["id"] for item in found], [container_id])
                (evidence / "create-crash.json").write_text(json.dumps({
                    "attempts": 1,
                    "container_id": container_id,
                    "matched": [item["id"] for item in found],
                    "solver_ran": False,
                }, indent=2, sort_keys=True), encoding="utf-8")
                _stop_gateway(resumed.gateway)
                resumed.close()
            finally:
                _stop_gateway(session.gateway)

    def _runtime(self) -> tuple[Any, str]:
        probe = subprocess.run(
            ["docker", "image", "inspect", "rydberg-openems:arm64"],
            check=False,
            capture_output=True,
        )
        if probe.returncode != 0:
            self.skipTest("rydberg-openems:arm64 is not available")
        from adaptive.docker_gateway import real_runtime

        runtime = real_runtime()
        image = cast(dict[str, object], runtime.image("rydberg-openems:arm64"))
        image_id = image.get("Id")
        pinned = "sha256:f12cefed2424eba22f157b68eb0891cd930bb419e6167aa1a313b84496da2d57"
        if image_id != pinned:
            self.skipTest("pinned arm64 image is not the local tag")
        return runtime, pinned

    def _live_session(
        self,
        root: Path,
        runtime: Any,
        image_id: str,
        *,
        slow: bool,
    ) -> AdaptiveSession:
        root.mkdir(parents=True, exist_ok=True)
        snapshot_fixture_source(root / "source")
        config = preliminary_fixture_config(1)
        config["budget"] = 1
        config["campaign_id"] = "injected-docker-fixture"
        campaign = create_campaign(config, root / "campaign")
        gateway = DockerGateway(
            runtime,
            image_id=image_id,
            campaign_id="injected-docker-fixture",
            source_dir=root / "source",
            case_timeout=90,
        )
        if slow:
            gateway.slow_budget = 1
        return prepare_execution(
            campaign.root,
            root / "execution",
            preliminary_fixture_baseline(),
            data_origin="INJECTED_DOCKER",
            gateway=gateway,
        )


def _stop_gateway(gateway: object) -> None:
    if not isinstance(gateway, DockerGateway):
        return
    for container_id in list(gateway.owned):
        try:
            gateway.docker.stop(container_id)
        except (OSError, RuntimeError, subprocess.TimeoutExpired):
            continue
        try:
            gateway.docker.remove(container_id)
        except (OSError, RuntimeError, subprocess.TimeoutExpired):
            continue


def _prepare(root: Path, **changes: object) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    baseline_path = root / "baseline.json"
    baseline_path.write_text(
        json.dumps(preliminary_fixture_baseline()),
        encoding="utf-8",
    )
    document = _test_only_evaluator_config(baseline_path)
    resources = cast(dict[str, object], document["resources"])
    for key, value in changes.items():
        if key in {"budget", "concurrency", "warmup"}:
            document[key] = value
        else:
            resources[key] = value
    path = root / "config.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def _invoke(
    argv: list[str],
    factory: Any,
    *,
    clock: dict[str, float] | None = None,
    signal_runtime: _SignalRuntime | None = None,
) -> tuple[int, str, str]:
    import contextlib
    from io import StringIO

    import adaptive_search
    import campaign

    stdout = StringIO()
    stderr = StringIO()
    patches: list[Any] = [patch("adaptive.docker_gateway.real_runtime", factory)]
    if clock is not None:
        def sleep(seconds: float) -> None:
            clock["now"] += float(seconds)
        patches.append(patch.object(campaign.time, "sleep", sleep))
    if signal_runtime is not None:
        original = signal.signal

        def capture(sig: int, handler: Any) -> Any:
            if sig == signal.SIGINT:
                signal_runtime.handler = handler
            return original(sig, handler)

        patches.append(patch("signal.signal", capture))
    with contextlib.ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        stack.enter_context(contextlib.redirect_stdout(stdout))
        stack.enter_context(contextlib.redirect_stderr(stderr))
        code = adaptive_search.main(argv)
    return code, stdout.getvalue(), stderr.getvalue()


class FormalRouteTests(unittest.TestCase):
    def test_log_failure_keeps_the_container_until_one_tell(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = _prepare(root)
            out = root / "run"
            runtime = _ExitRuntime(
                log_error=subprocess.TimeoutExpired(["docker", "logs", "c1"], 20),
            )

            def factory() -> _ExitRuntime:
                return runtime

            code, _stdout, _stderr = _invoke([
                "integration-run", "--backend", "docker",
                "--config", str(config), "--out", str(out),
            ], factory)
            self.assertEqual(code, 1, _stderr)
            self.assertEqual(runtime.removed, [])
            self.assertEqual(runtime.created, ["c1"])
            self.assertEqual(status(open_campaign(out / "campaign"))["accepted"], 0)
            attempt = next((out / "execution").glob("cases/*/attempt-001"))
            terminal = json.loads((attempt / "daemon_terminal.json").read_text())
            self.assertEqual(terminal["container_exit"], 0)
            self.assertEqual(terminal["log_status"], "failed")
            self.assertFalse((attempt / "cleanup.json").exists())
            self.assertTrue((attempt / "evaluation" / "result.json").is_file())
            again, _, stderr = _invoke([
                "integration-resume", "--backend", "docker",
                "--campaign", str(out / "campaign"),
                "--execution", str(out / "execution"),
            ], factory)
            self.assertEqual(again, 1, stderr)
            self.assertEqual(status(open_campaign(out / "campaign"))["accepted"], 0)
            self.assertEqual(runtime.removed, [])
            self.assertEqual(set(runtime.log_ids), {"c1"})
            runtime.log_error = None
            done, stdout, stderr = _invoke([
                "integration-resume", "--backend", "docker",
                "--campaign", str(out / "campaign"),
                "--execution", str(out / "execution"),
            ], factory)
            self.assertEqual(done, 0, stderr)
            self.assertEqual(status(open_campaign(out / "campaign"))["accepted"], 1)
            self.assertEqual(runtime.created, ["c1"])
            self.assertEqual(runtime.removed, ["c1"])
            self.assertIn("INJECTED_SOFTWARE_TEST", stdout)
            self.assertIn('"solver_ran": false', stdout)
            self.assertIn('"physically_validated": false', stdout)
            noop, _, _ = _invoke([
                "integration-resume", "--backend", "docker",
                "--campaign", str(out / "campaign"),
                "--execution", str(out / "execution"),
            ], factory)
            self.assertEqual(noop, 0)
            self.assertEqual(status(open_campaign(out / "campaign"))["accepted"], 1)
            self.assertEqual(runtime.created, ["c1"])

    def test_log_write_error_is_not_a_successful_tell(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = _prepare(root)
            out = root / "run"
            runtime = _ExitRuntime()
            original = Path.write_text

            def guarded(
                self: Path,
                data: str,
                encoding: str | None = None,
                errors: str | None = None,
                newline: str | None = None,
            ) -> int:
                if self.name == "container.log":
                    raise OSError("container.log could not be written")
                return original(
                    self,
                    data,
                    encoding=encoding,
                    errors=errors,
                    newline=newline,
                )

            def factory() -> _ExitRuntime:
                return runtime

            with patch.object(Path, "write_text", guarded):
                code, _, stderr = _invoke([
                    "integration-run", "--backend", "docker",
                    "--config", str(config), "--out", str(out),
                ], factory)
            self.assertEqual(code, 1, stderr)
            self.assertEqual(runtime.removed, [])
            self.assertEqual(status(open_campaign(out / "campaign"))["accepted"], 0)
            attempt = next((out / "execution").glob("cases/*/attempt-001"))
            record = json.loads((attempt / "attempt.json").read_text())
            self.assertEqual(record["status"], "awaiting_logs")
            self.assertIn("container.log", str(record["error"]))

    def test_nonzero_docker_logs_are_not_collected(self) -> None:
        from openems_local import CommandError, RealDocker

        class _Logs(RealDocker):
            def __init__(self, code: int, stdout: str, stderr: str) -> None:
                self.code = code
                self.stdout_text = stdout
                self.stderr_text = stderr

            def _run(
                self,
                argv: list[str],
                timeout: float,
            ) -> subprocess.CompletedProcess[str]:
                del timeout
                return subprocess.CompletedProcess(
                    argv, self.code, self.stdout_text, self.stderr_text
                )

        failed = _Logs(1, "stdout-secret", "denied")
        with self.assertRaises(CommandError) as caught:
            failed.container_logs("abc")
        self.assertIn("denied", str(caught.exception))
        self.assertNotIn("stdout-secret", str(caught.exception))
        collected = _Logs(0, "solver-log", "warning")
        self.assertEqual(collected.container_logs("abc"), "solver-log")

    def test_resources_flow_from_config_to_argv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = _prepare(
                root,
                budget=2,
                concurrency=2,
                warmup=2,
                workers=2,
                threads_per_evaluation=2,
                cpu_budget=4,
                memory="512m",
                memory_budget="2g",
            )
            calls = {"n": 0}
            runtime = _ExitRuntime()

            def factory() -> _ExitRuntime:
                calls["n"] += 1
                return runtime

            dry, stdout, stderr = _invoke([
                "integration-run", "--backend", "docker", "--dry-run",
                "--config", str(config), "--out", str(root / "dry"),
            ], factory)
            self.assertEqual(dry, 0, stderr)
            self.assertEqual(calls["n"], 0)
            self.assertFalse((root / "dry").exists())
            plan = json.loads(stdout)
            self.assertEqual(plan["container_cpus"], 2)
            self.assertEqual(plan["container_memory"], "512m")
            self.assertEqual(plan["cpu_budget"], 4)
            self.assertEqual(plan["omp_threads"], 2)
            command = cast(list[str], plan["command"])
            self.assertEqual(command[command.index("--cpu-budget") + 1], "2")
            out = root / "run"
            code, _, stderr = _invoke([
                "integration-run", "--backend", "docker",
                "--config", str(config), "--out", str(out),
            ], factory)
            self.assertEqual(code, 0, stderr)
            self.assertEqual(calls["n"], 1)
            self.assertEqual(runtime.created, ["c1", "c2"])
            identity = json.loads((out / "execution" / "identity.json").read_text())
            self.assertEqual(identity["cpus"], 2)
            self.assertEqual(identity["cpu_budget"], 4)
            self.assertEqual(identity["threads"], 2)
            self.assertEqual(identity["omp_threads"], 2)
            self.assertEqual(identity["memory"], "512m")
            self.assertEqual(identity["data_origin"], "INJECTED_SOFTWARE_TEST")
            frozen = json.loads(next((out / "execution" / "inputs").glob("*.json")).read_text())
            self.assertEqual(cast(dict[str, object], frozen["numerics"])["threads"], 2)
            for container_id in runtime.created:
                item = runtime.containers[container_id]
                argv = [str(part) for part in cast(list[object], item["argv"])]
                self.assertEqual(argv[argv.index("--cpus") + 1], "2")
                self.assertEqual(argv[argv.index("--memory") + 1], "512m")
                self.assertEqual(argv[argv.index("--cpu-budget") + 1], "2")
                self.assertIn("OMP_NUM_THREADS=2", argv)
                self.assertNotIn("OMP_NUM_THREADS=1", argv)
                self.assertNotIn("256m", argv)

    def test_missing_or_insufficient_resources_create_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            calls = {"n": 0}

            def factory() -> _ExitRuntime:
                calls["n"] += 1
                return _ExitRuntime()

            missing = _prepare(root / "missing")
            document = json.loads(missing.read_text(encoding="utf-8"))
            del cast(dict[str, object], document["resources"])["memory"]
            missing.write_text(json.dumps(document), encoding="utf-8")
            code, stdout, _stderr = _invoke([
                "integration-run", "--backend", "docker",
                "--config", str(missing), "--out", str(root / "missing-out"),
            ], factory)
            self.assertEqual(code, 2)
            self.assertEqual(calls["n"], 0)
            self.assertIn("resources.memory is missing", stdout)
            self.assertFalse((root / "missing-out").exists())
            tight = _prepare(
                root / "tight",
                workers=2,
                threads_per_evaluation=2,
                cpu_budget=2,
            )
            code, stdout, _stderr = _invoke([
                "integration-run", "--backend", "docker",
                "--config", str(tight), "--out", str(root / "tight-out"),
            ], factory)
            self.assertEqual(code, 2)
            self.assertEqual(calls["n"], 0)
            self.assertIn("must fit in cpu_budget", stdout)
            self.assertFalse((root / "tight-out").exists())
            memory = _prepare(
                root / "memory",
                workers=2,
                memory="1g",
                memory_budget="1g",
            )
            code, stdout, _stderr = _invoke([
                "integration-run", "--backend", "docker",
                "--config", str(memory), "--out", str(root / "memory-out"),
            ], factory)
            self.assertEqual(code, 2)
            self.assertEqual(calls["n"], 0)
            self.assertIn("does not fit the memory budget", stdout)
            self.assertFalse((root / "memory-out").exists())

            class _Small(_ExitRuntime):
                def engine_resources(self) -> dict[str, object]:
                    return {"cpus": 1, "memory_bytes": 8 * 1024**3}

            engine = _prepare(root / "engine", cpu_budget=2)
            code, _stdout, stderr = _invoke([
                "integration-run", "--backend", "docker",
                "--config", str(engine), "--out", str(root / "engine-out"),
            ], lambda: _Small())
            self.assertEqual(code, 2, stderr)
            self.assertIn("exceeds Docker engine CPUs", stderr)
            self.assertFalse((root / "engine-out").exists())
            draft = ROOT / "configs" / "adaptive" / "mac_preliminary_draft.json"
            before = calls["n"]
            code, stdout, _stderr = _invoke([
                "integration-run", "--backend", "docker", "--dry-run",
                "--config", str(draft), "--out", str(root / "draft"),
            ], factory)
            self.assertEqual(code, 2)
            self.assertEqual(calls["n"], before)
            self.assertIn("approved is false", stdout)
            self.assertFalse((root / "draft").exists())

    def test_run_continues_past_four_seconds_and_refills(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = _prepare(
                root,
                budget=6,
                concurrency=2,
                warmup=2,
                workers=2,
                cpu_budget=2,
                memory_budget="2g",
            )
            clock = {"now": 0.0}
            runtime = _ClockRuntime(clock)

            def factory() -> _ClockRuntime:
                return runtime

            code, stdout, stderr = _invoke([
                "integration-run", "--backend", "docker",
                "--config", str(config), "--out", str(root / "run"),
            ], factory, clock=clock)
            self.assertEqual(code, 0, stderr)
            self.assertGreaterEqual(clock["now"], 30.0)
            self.assertLess(clock["now"], 80.0)
            self.assertEqual(status(open_campaign(root / "run" / "campaign"))["accepted"], 6)
            self.assertGreater(len(runtime.created), 2)
            events = (root / "run" / "campaign" / "events.jsonl").read_text(encoding="utf-8")
            self.assertIn("qlognei", events)
            self.assertIn('"solver_ran": false', stdout)
            self.assertIn("INJECTED_SOFTWARE_TEST", stdout)

    def test_pause_nonzero_signal_cancel_and_resume(self) -> None:
        from adaptive.scheduler_loop import PINNED_OPENEMS_IMAGE, open_evaluator_execution

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paused = root / "paused"
            config = _prepare(paused)

            class _Mismatch(_ExitRuntime):
                def inspect_container(self, container_id: str) -> dict[str, object]:
                    view = super().inspect_container(container_id)
                    item = self.containers[container_id]
                    if item.get("mismatched") is True or item.get("exit_code") != 0:
                        return view
                    argv = [str(part) for part in cast(list[object], item["argv"])]
                    result = _work_mount(argv) / "evaluation" / "result.json"
                    if result.is_file():
                        payload = json.loads(result.read_text(encoding="utf-8"))
                        geometry = cast(dict[str, object], payload["input"]["geometry"])
                        geometry["rail_width_mm"] = 9.9
                        result.write_text(json.dumps(payload), encoding="utf-8")
                        item["mismatched"] = True
                    return view

            mismatch = _Mismatch()
            code, stdout, stderr = _invoke([
                "integration-run", "--backend", "docker",
                "--config", str(config), "--out", str(paused / "out"),
            ], lambda: mismatch)
            self.assertEqual(code, 2, stderr)
            self.assertIn("paused", stdout)
            self.assertEqual(status(open_campaign(paused / "out" / "campaign"))["accepted"], 0)

            failed = root / "failed"
            failed_runtime = _ExitRuntime(exit_code=1, write_result=False)
            code, _, stderr = _invoke([
                "integration-run", "--backend", "docker",
                "--config", str(_prepare(failed)), "--out", str(failed / "out"),
            ], lambda: failed_runtime)
            self.assertEqual(code, 1, stderr)
            self.assertEqual(status(open_campaign(failed / "out" / "campaign"))["accepted"], 0)
            self.assertGreaterEqual(
                int(str(status(open_campaign(failed / "out" / "campaign"))["failed"])),
                1,
            )

            interrupted = root / "signal"
            signal_runtime = _SignalRuntime()
            code, _, stderr = _invoke(
                [
                    "integration-run", "--backend", "docker",
                    "--config", str(_prepare(interrupted)),
                    "--out", str(interrupted / "out"),
                ],
                lambda: signal_runtime,
                signal_runtime=signal_runtime,
            )
            self.assertEqual(code, 130, stderr)
            self.assertEqual(signal_runtime.stopped, ["c1"])
            self.assertEqual(
                status(open_campaign(interrupted / "out" / "campaign"))["accepted"],
                0,
            )

            active = root / "cancel"
            holding = FakeRuntime()
            document = json.loads(_prepare(active).read_text(encoding="utf-8"))
            baseline = json.loads((active / "baseline.json").read_text(encoding="utf-8"))
            session = open_evaluator_execution(
                active / "out",
                document,
                runtime=holding,
                image_id=PINNED_OPENEMS_IMAGE,
                baseline=baseline,
            )
            session.controller.dispatch_once(session)
            session.close()
            code, stdout, stderr = _invoke([
                "integration-cancel", "--backend", "docker",
                "--campaign", str(active / "out" / "campaign"),
                "--execution", str(active / "out" / "execution"),
            ], lambda: holding)
            self.assertEqual(code, 0, stderr)
            self.assertIn('"cancelled": true', stdout)
            self.assertIn('"solver_ran": false', stdout)
            self.assertEqual(holding.stopped, ["c1"])

            clock = {"now": 0.0}
            waiting = _ClockRuntime(clock, slow=5.0, fast=5.0)
            resumed = root / "resume"
            document = json.loads(_prepare(resumed).read_text(encoding="utf-8"))
            baseline = json.loads((resumed / "baseline.json").read_text(encoding="utf-8"))
            session = open_evaluator_execution(
                resumed / "out",
                document,
                runtime=waiting,
                image_id=PINNED_OPENEMS_IMAGE,
                baseline=baseline,
            )
            session.controller.dispatch_once(session)
            session.close()
            self.assertEqual(waiting.created, ["c1"])
            code, _, stderr = _invoke([
                "integration-resume", "--backend", "docker",
                "--campaign", str(resumed / "out" / "campaign"),
                "--execution", str(resumed / "out" / "execution"),
            ], lambda: waiting, clock=clock)
            self.assertEqual(code, 0, stderr)
            self.assertGreaterEqual(clock["now"], 5.0)
            self.assertLess(clock["now"], 30.0)
            self.assertEqual(status(open_campaign(resumed / "out" / "campaign"))["accepted"], 1)
            self.assertEqual(waiting.created, ["c1"])
            code, stdout, stderr = _invoke([
                "integration-resume", "--backend", "docker",
                "--campaign", str(resumed / "out" / "campaign"),
                "--execution", str(resumed / "out" / "execution"),
            ], lambda: waiting, clock=clock)
            self.assertEqual(code, 0, stderr)
            self.assertEqual(status(open_campaign(resumed / "out" / "campaign"))["accepted"], 1)
            self.assertEqual(waiting.created, ["c1"])
            self.assertIn("INJECTED_SOFTWARE_TEST", stdout)

    def test_recorded_solver_status_is_not_hardcoded(self) -> None:
        from adaptive.scheduler_loop import recorded_execution_status

        with tempfile.TemporaryDirectory() as tmp:
            execution = Path(tmp) / "execution"
            attempt = execution / "cases" / "req" / "attempt-001"
            (attempt / "evaluation").mkdir(parents=True)
            (execution / "identity.json").write_text(json.dumps({
                "data_origin": "OPENEMS_PRELIMINARY",
                "execution_kind": "evaluator",
            }), encoding="utf-8")
            (attempt / "attempt.json").write_text(json.dumps({
                "container_exit": 0,
                "log_status": "collected",
                "status": "completed",
            }), encoding="utf-8")
            (attempt / "evaluation" / "result.json").write_text(
                json.dumps({"status": "completed_preliminary"}),
                encoding="utf-8",
            )
            recorded = recorded_execution_status(execution)
            self.assertTrue(recorded["solver_ran"])
            self.assertFalse(recorded["physically_validated"])
            (attempt / "evaluation" / "result.json").write_text(
                json.dumps({"solver_ran": False, "status": "completed_preliminary"}),
                encoding="utf-8",
            )
            self.assertFalse(recorded_execution_status(execution)["solver_ran"])
            (execution / "identity.json").write_text(json.dumps({
                "data_origin": "INJECTED_SOFTWARE_TEST",
                "execution_kind": "evaluator",
            }), encoding="utf-8")
            (attempt / "evaluation" / "result.json").write_text(
                json.dumps({"status": "completed_preliminary"}),
                encoding="utf-8",
            )
            software = recorded_execution_status(execution)
            self.assertEqual(software["data_origin"], "INJECTED_SOFTWARE_TEST")
            self.assertFalse(software["solver_ran"])
            self.assertFalse(software["physically_validated"])

    def test_execution_flag_and_resume_mode(self) -> None:
        from adaptive.scheduler_loop import PINNED_OPENEMS_IMAGE, open_evaluator_execution

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            disabled = _ExitRuntime()
            disabled.executes_solver = True
            calls: list[int] = []

            def factory() -> _ExitRuntime:
                calls.append(1)
                return disabled

            disabled_out = root / "disabled" / "out"
            code, stdout, stderr = _invoke([
                "integration-run", "--backend", "docker",
                "--config", str(_prepare(root / "disabled")),
                "--out", str(disabled_out),
            ], factory)
            self.assertEqual(code, 2, stderr)
            self.assertIn("real_execution_enabled is not true", stderr)
            self.assertFalse(disabled_out.exists())
            self.assertEqual(disabled.created, [])
            self.assertEqual(calls, [1])
            self.assertNotIn('"solver_ran": true', stdout)

            missing_root = root / "missing"
            missing_config = _prepare(missing_root)
            missing_document = cast(
                dict[str, object],
                json.loads(missing_config.read_text(encoding="utf-8")),
            )
            profile = cast(dict[str, object], missing_document["environment_profile"])
            del profile["real_execution_enabled"]
            missing_config.write_text(json.dumps(missing_document), encoding="utf-8")
            missing_runtime = _ExitRuntime()
            missing_runtime.executes_solver = True
            code, _, stderr = _invoke([
                "integration-run", "--backend", "docker",
                "--config", str(missing_config),
                "--out", str(missing_root / "out"),
            ], lambda: missing_runtime)
            self.assertEqual(code, 2, stderr)
            self.assertFalse((missing_root / "out").exists())
            self.assertEqual(missing_runtime.created, [])

            enabled_root = root / "enabled"
            enabled_config = _prepare(enabled_root)
            enabled_document = cast(
                dict[str, object],
                json.loads(enabled_config.read_text(encoding="utf-8")),
            )
            enabled_profile = cast(dict[str, object], enabled_document["environment_profile"])
            enabled_profile["real_execution_enabled"] = True
            enabled_config.write_text(json.dumps(enabled_document), encoding="utf-8")
            enabled = _ExitRuntime()
            enabled.executes_solver = True
            enabled_out = enabled_root / "out"
            code, stdout, stderr = _invoke([
                "integration-run", "--backend", "docker",
                "--config", str(enabled_config), "--out", str(enabled_out),
            ], lambda: enabled)
            self.assertEqual(code, 0, stderr)
            self.assertEqual(status(open_campaign(enabled_out / "campaign"))["accepted"], 1)
            self.assertEqual(enabled.created, ["c1"])
            identity = cast(
                dict[str, object],
                json.loads((enabled_out / "execution" / "identity.json").read_text()),
            )
            self.assertEqual(identity["data_origin"], "OPENEMS_PRELIMINARY")
            self.assertIn('"physically_validated": false', stdout)
            again, _, stderr = _invoke([
                "integration-resume", "--backend", "docker",
                "--campaign", str(enabled_out / "campaign"),
                "--execution", str(enabled_out / "execution"),
            ], lambda: enabled)
            self.assertEqual(again, 0, stderr)
            self.assertEqual(enabled.created, ["c1"])
            software_on_solver = _ExitRuntime()
            blocked, _, stderr = _invoke([
                "integration-resume", "--backend", "docker",
                "--campaign", str(enabled_out / "campaign"),
                "--execution", str(enabled_out / "execution"),
            ], lambda: software_on_solver)
            self.assertEqual(blocked, 2, stderr)
            self.assertIn("software runtime", stderr)
            self.assertEqual(software_on_solver.created, [])
            self.assertEqual(
                json.loads((enabled_out / "execution" / "identity.json").read_text())[
                    "data_origin"
                ],
                "OPENEMS_PRELIMINARY",
            )

            software_root = root / "software"
            software = _ExitRuntime()
            software_out = software_root / "out"
            code, stdout, stderr = _invoke([
                "integration-run", "--backend", "docker",
                "--config", str(_prepare(software_root)),
                "--out", str(software_out),
            ], lambda: software)
            self.assertEqual(code, 0, stderr)
            self.assertFalse(software.executes_solver)
            self.assertIn("INJECTED_SOFTWARE_TEST", stdout)
            self.assertIn('"solver_ran": false', stdout)
            identity_path = software_out / "execution" / "identity.json"
            before = identity_path.read_bytes()
            swapped = _ExitRuntime()
            swapped.executes_solver = True
            refused, _, stderr = _invoke([
                "integration-resume", "--backend", "docker",
                "--campaign", str(software_out / "campaign"),
                "--execution", str(software_out / "execution"),
            ], lambda: swapped)
            self.assertEqual(refused, 2, stderr)
            self.assertIn("injected evaluator", stderr)
            self.assertEqual(swapped.created, [])
            self.assertEqual(identity_path.read_bytes(), before)
            self.assertEqual(status(open_campaign(software_out / "campaign"))["accepted"], 1)

            self.assertIsNone(execution_mode_problem(
                enabled,
                execution_kind="fixture",
                data_origin="INJECTED_DOCKER",
                document={"environment_profile": {"real_execution_enabled": False}},
            ))

            active = root / "cancel"
            holding = FakeRuntime()
            document = cast(
                dict[str, object],
                json.loads(_prepare(active).read_text(encoding="utf-8")),
            )
            baseline = cast(
                dict[str, object],
                json.loads((active / "baseline.json").read_text(encoding="utf-8")),
            )
            session = open_evaluator_execution(
                active / "out",
                document,
                runtime=holding,
                image_id=PINNED_OPENEMS_IMAGE,
                baseline=baseline,
            )
            session.controller.dispatch_once(session)
            session.close()
            holding.executes_solver = True
            code, stdout, stderr = _invoke([
                "integration-status",
                "--campaign", str(active / "out" / "campaign"),
                "--execution", str(active / "out" / "execution"),
            ], lambda: holding)
            self.assertEqual(code, 0, stderr)
            self.assertIn("INJECTED_SOFTWARE_TEST", stdout)
            self.assertIn('"solver_ran": false', stdout)
            code, stdout, stderr = _invoke([
                "integration-cancel", "--backend", "docker",
                "--campaign", str(active / "out" / "campaign"),
                "--execution", str(active / "out" / "execution"),
            ], lambda: holding)
            self.assertEqual(code, 0, stderr)
            self.assertIn('"cancelled": true', stdout)
            self.assertEqual(holding.stopped, ["c1"])
            self.assertEqual(holding.removed, ["c1"])
            stored = cast(
                dict[str, object],
                json.loads((active / "out" / "execution" / "identity.json").read_text()),
            )
            self.assertEqual(stored["data_origin"], "INJECTED_SOFTWARE_TEST")


class RealTrialLimitTests(unittest.TestCase):
    def test_dry_run_shows_the_bounded_preliminary_trial(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "run"
            calls: list[int] = []
            previous = Path.cwd()
            os.chdir(ROOT)
            try:
                code, stdout, stderr = _invoke([
                    "integration-run", "--backend", "docker", "--dry-run",
                    "--config", str(TRIAL_CONFIG), "--out", str(out),
                    "--max-wall-seconds", "28800",
                    "--max-failed-evaluations", "2",
                ], lambda: calls.append(1))
            finally:
                os.chdir(previous)
            self.assertEqual(code, 0, stderr)
            self.assertEqual(calls, [])
            self.assertFalse(out.exists())
            plan = cast(dict[str, object], json.loads(stdout))
            trial = cast(dict[str, object], plan["trial"])
            self.assertEqual(plan["max_wall_seconds"], 28800)
            self.assertEqual(plan["max_failed_evaluations"], 2)
            self.assertEqual(trial["data_class"], "OPENEMS_PRELIMINARY")
            self.assertFalse(trial["physically_validated"])
            self.assertEqual(trial["budget"], 6)
            self.assertEqual(trial["warmup_count"], 4)
            self.assertEqual(trial["warmup_widths_mm"], [2.1, 2.2, 2.0, 2.05])
            frozen = cast(dict[str, object], trial["frozen_input"])
            numerics = cast(dict[str, object], frozen["numerics"])
            self.assertEqual(numerics["max_timesteps"], 60000)
            variables = cast(list[object], trial["variables"])
            self.assertEqual(len(variables), 1)
            draft = json.loads(TRIAL_DRAFT.read_text(encoding="utf-8"))
            self.assertFalse(draft["approved"])
            self.assertFalse(draft["allow_preliminary_optimization"])
            self.assertFalse(draft["search_started"])

    def test_wall_and_failure_limits_stop_new_work_and_resume_keeps_them(self) -> None:
        from adaptive.scheduler_loop import PINNED_OPENEMS_IMAGE, open_evaluator_execution

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            immediate = _ExitRuntime()
            code, _stdout, stderr = _invoke([
                "integration-run", "--backend", "docker",
                "--config", str(_prepare(root / "wall")),
                "--out", str(root / "wall" / "out"),
                "--max-wall-seconds", "0",
            ], lambda: immediate)
            self.assertEqual(code, 2, stderr)
            self.assertIn("wall-clock limit", stderr)
            self.assertEqual(immediate.created, [])
            identity = json.loads(
                (root / "wall" / "out" / "execution" / "identity.json").read_text()
            )
            self.assertEqual(identity["max_wall_seconds"], 0)

            failed = _ExitRuntime(exit_code=1, write_result=False)
            code, _stdout, stderr = _invoke([
                "integration-run", "--backend", "docker",
                "--config", str(_prepare(root / "failed", budget=6)),
                "--out", str(root / "failed" / "out"),
                "--max-failed-evaluations", "2",
            ], lambda: failed)
            self.assertEqual(code, 2, stderr)
            self.assertIn("max_failed_evaluations", stderr)
            self.assertEqual(failed.created, ["c1", "c2"])

            waiting = _ExitRuntime(
                log_error=subprocess.TimeoutExpired(["docker", "logs", "c1"], 20),
            )
            code, _stdout, stderr = _invoke([
                "integration-run", "--backend", "docker",
                "--config", str(_prepare(root / "logs", budget=2)),
                "--out", str(root / "logs" / "out"),
                "--max-failed-evaluations", "1",
            ], lambda: waiting)
            self.assertNotIn("max_failed_evaluations", stderr)
            self.assertEqual(waiting.created, ["c1"])
            self.assertNotEqual(code, 2)
            from adaptive.scheduler_loop import unqualified_failure_count

            self.assertEqual(
                unqualified_failure_count(root / "logs" / "out" / "campaign"),
                0,
            )

            active = root / "resume"
            holding = FakeRuntime()
            document = cast(
                dict[str, object],
                json.loads(_prepare(active).read_text(encoding="utf-8")),
            )
            baseline = cast(
                dict[str, object],
                json.loads((active / "baseline.json").read_text(encoding="utf-8")),
            )
            session = open_evaluator_execution(
                active / "out",
                document,
                runtime=holding,
                image_id=PINNED_OPENEMS_IMAGE,
                baseline=baseline,
                max_wall_seconds=50,
                max_failed_evaluations=2,
            )
            session.controller.dispatch_once(session)
            session.close()
            identity_path = active / "out" / "execution" / "identity.json"
            before = identity_path.read_bytes()
            state_path = active / "out" / "execution" / "state.json"
            state = cast(dict[str, object], json.loads(state_path.read_text(encoding="utf-8")))
            state["started_at"] = time.time() - 100
            state_path.write_text(json.dumps(state), encoding="utf-8")
            stored_start = state["started_at"]
            calls: list[int] = []
            refused, _, stderr = _invoke([
                "integration-resume", "--backend", "docker",
                "--campaign", str(active / "out" / "campaign"),
                "--execution", str(active / "out" / "execution"),
                "--max-wall-seconds", "28800",
            ], lambda: calls.append(1))
            self.assertEqual(refused, 2, stderr)
            self.assertIn("cannot change", stderr)
            self.assertEqual(calls, [])
            self.assertEqual(identity_path.read_bytes(), before)
            self.assertEqual(holding.created, ["c1"])

            code, _, stderr = _invoke([
                "integration-resume", "--backend", "docker",
                "--campaign", str(active / "out" / "campaign"),
                "--execution", str(active / "out" / "execution"),
            ], lambda: holding)
            self.assertEqual(code, 2, stderr)
            self.assertIn("wall-clock limit", stderr)
            self.assertEqual(holding.created, ["c1"])
            self.assertEqual(holding.stopped, ["c1"])
            resumed = cast(
                dict[str, object],
                json.loads(state_path.read_text(encoding="utf-8")),
            )
            self.assertEqual(resumed["started_at"], stored_start)
            self.assertEqual(identity_path.read_bytes(), before)




if __name__ == "__main__":
    unittest.main()
