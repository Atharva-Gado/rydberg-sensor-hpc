"""Preliminary policy and the adaptive controller refill loop."""

from __future__ import annotations

import hashlib
import json
import math
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import cast

from adaptive.evaluator_bridge import fidelity_token, parse_evaluator_result
from adaptive.scheduler_loop import (
    InjectedGateway,
    environment_report,
    prepare_execution,
    reopen_execution,
    run_injected_search,
)
from adaptive.state import ask, create_campaign, open_campaign, status, tell

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = (
    ROOT / "examples" / "evaluator_baseline_result.json",
    ROOT / "examples" / "evaluator_timestep_limit_result.json",
    ROOT / "examples" / "evaluator_railwidth_2p5_result.json",
)


def _hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _baseline() -> dict[str, object]:
    return {
        "excitation": {"center_frequency_hz": 1, "cutoff_frequency_hz": 1},
        "geometry": {"rail_width_mm": 2.0},
        "numerics": {
            "end_criteria": 1e-05,
            "max_timesteps": 30000,
            "mesh_step_mm": 0.125,
            "slot_mesh_step_mm": 0.0625,
            "threads": 1,
        },
        "schema_version": 1,
    }


def _config(campaign_id: str, **overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "allow_preliminary_optimization": True,
        "approved": True,
        "bo": {"chunk_size": 4, "fit_maxiter": 10, "mc_samples": 4, "torch_threads": 1},
        "budget": 4,
        "campaign_id": campaign_id,
        "concurrency": 2,
        "data_class": "OPENEMS_PRELIMINARY",
        "domain": {
            "approved": True,
            "variables": [
                {"lower": 1.5, "name": "rail_width_mm", "step": 0.1, "unit": "mm", "upper": 3.0}
            ],
        },
        "evaluator": "manual",
        "notes": "TEST FIXTURE domain, not a team-approved physical range.",
        "objective_definition": "Maximize mean_field_enhancement. Not physically validated.",
        "objective_name": "mean_field_enhancement",
        "on_model_error": "pause",
        "policy": "sobol_fixed",
        "pool_size": 6,
        "resources": {
            "case_timeout_seconds": 9600,
            "cpu_budget": 2,
            "reference_timeout_seconds": 1800,
            "silicon_timeout_seconds": 7200,
            "threads_per_evaluation": 1,
            "timeout_seconds": 9600,
            "workers": 2,
        },
        "schema_version": 1,
        "seed": 0,
        "warmup": 2,
    }
    payload.update(overrides)
    return payload


def _result(
    frozen: dict[str, object],
    value: object,
    status_name: str = "completed_preliminary",
) -> dict[str, object]:
    return {
        "cases": {
            "reference": {
                "logged_stopping_check_passed": True,
                "solver_exit_code": 0,
                "threads": 1,
            },
            "silicon": {"logged_stopping_check_passed": True, "solver_exit_code": 0, "threads": 1},
        },
        "input": frozen,
        "objective": {
            "direction": "maximize",
            "name": "mean_field_enhancement",
            "units": "dimensionless",
            "value": value,
        },
        "optimization_ready": False,
        "schema_version": 1,
        "status": status_name,
    }


class ParserTests(unittest.TestCase):
    def test_archived_examples_keep_their_bytes_and_null_objective(self) -> None:
        before = {path.name: _hash(path) for path in EXAMPLES}
        baseline = json.loads(EXAMPLES[0].read_text(encoding="utf-8"))
        failed = json.loads(EXAMPLES[1].read_text(encoding="utf-8"))
        longer = json.loads(EXAMPLES[2].read_text(encoding="utf-8"))
        parsed = parse_evaluator_result(EXAMPLES[0], baseline["input"], 2)
        self.assertEqual(parsed["kind"], "success")
        self.assertEqual(parsed["objective_value"], baseline["objective"]["value"])
        missed = parse_evaluator_result(EXAMPLES[1], failed["input"], 2)
        self.assertEqual(missed["kind"], "failure")
        self.assertIsNone(missed["objective_value"])
        self.assertNotEqual(fidelity_token(baseline["input"]), fidelity_token(longer["input"]))
        self.assertEqual({path.name: _hash(path) for path in EXAMPLES}, before)

    def test_bool_nan_and_inf_are_rejected(self) -> None:
        frozen = _baseline()
        numerics = cast(dict[str, object], frozen["numerics"])
        numerics["threads"] = 1
        for value in (True, math.nan, math.inf):
            with self.subTest(value=value):
                with tempfile.TemporaryDirectory() as tmp:
                    path = Path(tmp) / "result.json"
                    path.write_text(json.dumps(_result(frozen, value)), encoding="utf-8")
                    parsed = parse_evaluator_result(path, frozen, 1)
                    self.assertEqual(parsed["kind"], "failure")
                    self.assertIsNone(parsed["objective_value"])


class PolicyTests(unittest.TestCase):
    def test_opt_in_trains_and_validated_campaigns_do_not(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            preliminary = create_campaign(_config("explore"), root / "explore")
            request = ask(preliminary, 1)[0]
            envelope = {
                "campaign_id": request["campaign_id"],
                "candidate_id": request["candidate_id"],
                "config_digest": request["config_digest"],
                "data_class": "OPENEMS_PRELIMINARY",
                "input_digest": request["input_digest"],
                "objective_definition": request["objective_definition"],
                "objective_name": request["objective_name"],
                "objective_value": 1.25,
                "optimization_ready": False,
                "parameters": request["parameters"],
                "physically_validated": False,
                "request_id": request["request_id"],
                "schema_version": 1,
                "status": "completed",
                "timestamps": {"clock": "unknown", "completed": None, "started": None},
            }
            recorded = tell(preliminary, envelope)
            self.assertEqual(recorded["kind"], "accept")
            self.assertIn("not physically validated", str(recorded["reason"]))
            self.assertEqual(status(preliminary)["accepted"], 1)
            validated = create_campaign(
                _config(
                    "validated",
                    allow_preliminary_optimization=False,
                    approved=True,
                    baseline_config=str(ROOT / "configs" / "slot_baseline.json"),
                    data_class="OPENEMS_VALIDATED",
                    domain={
                        "approved": True,
                        "variables": [
                            {"lower": 0.5, "name": "slot_gap_mm", "unit": "mm", "upper": 0.75}
                        ],
                    },
                    environment_profile={"real_execution_enabled": False},
                    evaluator="openems",
                    objective_definition="Maximize mean_field_enhancement.",
                    resources={"threads_per_evaluation": 1, "timeout_seconds": None},
                ),
                root / "validated",
            )
            pending = ask(validated, 1)[0]
            denied = dict(envelope)
            denied.update(
                {
                    "campaign_id": pending["campaign_id"],
                    "candidate_id": pending["candidate_id"],
                    "config_digest": pending["config_digest"],
                    "input_digest": pending["input_digest"],
                    "objective_definition": pending["objective_definition"],
                    "objective_name": pending["objective_name"],
                    "objective_value": None,
                    "parameters": pending["parameters"],
                    "request_id": pending["request_id"],
                    "status": "completed",
                }
            )
            self.assertEqual(tell(validated, denied)["kind"], "ineligible")
            self.assertEqual(status(validated)["accepted"], 0)


class LoopTests(unittest.TestCase):
    def test_running_task_does_not_block_a_qlognei_refill(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            report = run_injected_search(Path(tmp) / "demo")
        self.assertEqual(report["label"], "INJECTED")
        self.assertEqual(report["selection_reason"], "qlognei")
        self.assertEqual(report["physically_validated"], 0)
        self.assertIsNone(report["physical_optimum"])
        self.assertGreaterEqual(int(str(report["qlognei_observations"])), 4)
        self.assertTrue(report["pending_candidate_during_refill"])
        self.assertGreaterEqual(int(str(report["pending"])), 1)

    def test_restart_adopts_work_without_a_second_solver_or_tell(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            campaign = create_campaign(
                _config("restart", budget=1, concurrency=1, warmup=1), root / "campaign"
            )
            session = prepare_execution(
                campaign.root, root / "execution", _baseline(), data_origin="injected"
            )
            reserved = session.reserve_without_queue(1)
            self.assertEqual(session.controller.state["tasks"], [])
            session.sync(session.controller)
            self.assertEqual(len(session.controller.state["tasks"]), 1)
            self.assertEqual(status(open_campaign(campaign.root))["issued"], 1)
            self.assertEqual(session.gateway.starts, 0)
            request_id = str(reserved[0]["request_id"])
            session.controller.state["tasks"] = []
            attempt = root / "execution" / "cases" / request_id / "attempt-001"
            attempt.mkdir(parents=True)
            (attempt / "claim.json").write_text(
                json.dumps({"task_id": request_id}), encoding="utf-8"
            )
            (attempt / "attempt.json").write_text(
                json.dumps(
                    {
                        "cpus": [0],
                        "dispatched_at": 10.0,
                        "slot": 0,
                        "started_at": 10.0,
                        "status": "running",
                        "worker_pid": 9,
                        "worker_token": "injected",
                    }
                ),
                encoding="utf-8",
            )
            session.sync(session.controller)
            self.assertEqual(session.gateway.starts, 0)
            tasks = cast(list[dict[str, object]], session.controller.state["tasks"])
            matched = [task for task in tasks if task["id"] == request_id]
            self.assertEqual(len(matched), 1)
            attempts = cast(list[object], matched[0]["attempts"])
            self.assertEqual(len(attempts), 1)
            task = matched[0]
            parameters = cast(dict[str, object], task["parameters"])
            injected = cast(InjectedGateway, session.gateway)
            injected.finish(task, _result(parameters, 1.5), attempt_status="completed")
            session.controller.poll()
            session.sync(session.controller)
            self.assertEqual(status(open_campaign(campaign.root))["accepted"], 1)
            session.set_request_phase(request_id, "telling")
            session.sync(session.controller)
            self.assertEqual(session.ledger["requests"][request_id]["tell_status"], "noop")
            self.assertEqual(status(open_campaign(campaign.root))["accepted"], 1)
            with self.assertRaises(RuntimeError):
                reopen_execution(
                    campaign.root, root / "execution", _baseline(), data_origin="injected"
                )
            session.close()

    def test_bad_input_does_not_release_the_other_reservation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            campaign = create_campaign(_config("guard", budget=2, concurrency=2), root / "campaign")
            session = prepare_execution(
                campaign.root, root / "execution", _baseline(), data_origin="injected"
            )
            session.controller.dispatch_once(session)
            tasks = list(session.controller.state["tasks"])
            self.assertEqual(len(tasks), 2)
            other = tasks[1]["id"]
            mutated = json.loads(json.dumps(tasks[0]["parameters"]))
            mutated["numerics"]["max_timesteps"] = 60000
            injected = cast(InjectedGateway, session.gateway)
            injected.finish(tasks[0], _result(mutated, 1.2), attempt_status="completed")
            session.controller.poll()
            session.sync(session.controller)
            self.assertTrue(session.paused)
            viewed = status(open_campaign(campaign.root))
            self.assertEqual(viewed["accepted"], 0)
            self.assertGreaterEqual(int(str(viewed["pending"])), 1)
            self.assertIn(other, {task["id"] for task in session.controller.state["tasks"]})
            session.close()

    def test_failure_is_not_a_zero_score(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            campaign = create_campaign(_config("fail", budget=2), root / "campaign")
            session = prepare_execution(
                campaign.root, root / "execution", _baseline(), data_origin="injected"
            )
            session.controller.dispatch_once(session)
            task = session.controller.state["tasks"][0]
            injected = cast(InjectedGateway, session.gateway)
            injected.finish(
                task,
                _result(task["parameters"], None, "failed"),
                attempt_status="failed",
                error="timestep limit",
            )
            session.controller.poll()
            session.sync(session.controller)
            viewed = status(open_campaign(campaign.root))
            self.assertIsNone(viewed["best_objective"])
            self.assertEqual(viewed["accepted"], 0)
            self.assertGreaterEqual(int(str(viewed["failed"])), 1)
            session.close()

    def test_run_session_dispatches_gateway_worker_from_empty_tasks(self) -> None:
        scripts = str((ROOT / "scripts").resolve())
        if scripts not in sys.path:
            sys.path.insert(0, scripts)
        import campaign as campaign_module
        from adaptive import scheduler_loop as loop

        self.assertEqual(
            Path(loop.__file__).resolve(),
            (ROOT / "optimization" / "adaptive" / "scheduler_loop.py").resolve(),
        )
        self.assertEqual(
            Path(campaign_module.__file__).resolve(),
            (ROOT / "scripts" / "campaign.py").resolve(),
        )

        class _FinishingGateway(InjectedGateway):
            def refresh(self, task, attempt):
                if self.alive(task, {"worker_token": "injected"}):
                    parameters = task["parameters"]
                    self.finish(task, _result(parameters, 1.5), attempt_status="completed")
                return super().refresh(task, attempt)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            campaign = create_campaign(
                _config("run-session", budget=1, concurrency=1, warmup=1),
                root / "campaign",
            )
            session = prepare_execution(
                campaign.root,
                root / "execution",
                _baseline(),
                data_origin="injected",
                gateway=_FinishingGateway(),
            )
            try:
                initial_ids = {task["id"] for task in session.controller.state["tasks"]}
                self.assertEqual(initial_ids, set())
                bridge_path = root / "execution" / "bridge.json"
                self.assertEqual(json.loads(bridge_path.read_text(encoding="utf-8"))["requests"], {})
                calls: list[str] = []
                original = campaign_module.subprocess.Popen

                def _guard(args, *pos, **kwargs):
                    rendered = args if isinstance(args, str) else " ".join(str(part) for part in args)
                    calls.append(rendered)
                    if "campaign_worker.py" in rendered:
                        raise AssertionError("local campaign_worker.py was started")
                    return original(args, *pos, **kwargs)

                campaign_module.subprocess.Popen = _guard
                try:
                    code = session.controller.run(session)
                finally:
                    campaign_module.subprocess.Popen = original
                self.assertEqual(code, 0)
                self.assertGreaterEqual(session.gateway.starts, 1)
                self.assertFalse(any("campaign_worker.py" in call for call in calls))
                requests = json.loads(bridge_path.read_text(encoding="utf-8"))["requests"]
                self.assertGreaterEqual(len(requests), 1)
                new_ids = {str(record["task_id"]) for record in requests.values()}
                self.assertTrue(new_ids.isdisjoint(initial_ids))
                self.assertTrue(new_ids <= {task["id"] for task in session.controller.state["tasks"]})
            finally:
                session.close()


class CommandTests(unittest.TestCase):
    def test_doctor_and_smoke_do_not_create_a_run(self) -> None:
        report = environment_report()
        self.assertFalse(report["solver_started"])
        self.assertEqual(report["physically_validated"], 0)
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "smoke"
            completed = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts" / "adaptive_search.py"),
                    "integration-smoke",
                    "--baseline",
                    str(ROOT / "configs" / "slot_baseline.json"),
                    "--output",
                    str(output),
                    "--execution-mode",
                    "local",
                ],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(completed.returncode, 2)
            self.assertIn("did not start a solver", completed.stderr)
            self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
