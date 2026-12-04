"""Domain, contract, ask/tell, restart, and scheduling tests."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

from adaptive.contract import (  # noqa: E402
    BASELINE_CONFIG_SHA256,
    BASELINE_FIELD_CV,
    BASELINE_MEAN_ENHANCEMENT,
    BASELINE_METRICS_SHA256,
    install_physical_evidence_validator,
    read_execution,
    read_openems_metrics,
    synthetic_injected_validator,
)
from adaptive.domain import generate_pool, parse_domain  # noqa: E402
from adaptive.errors import (  # noqa: E402
    CampaignError,
    PoolError,
    PreflightError,
    ResultRejected,
    ResumeError,
)
from adaptive.metrics import (  # noqa: E402
    Attempt,
    completion_best,
    prefix_best,
    schedule_summary,
    time_to_target,
)
from adaptive.simulator import run_simulation  # noqa: E402
from adaptive.state import (  # noqa: E402
    ask,
    create_campaign,
    open_campaign,
    plan_campaign,
    reconcile,
    status,
    tell,
)

BASELINE = ROOT / "configs" / "slot_baseline.json"
SAMPLE = ROOT / "examples" / "baseline_metrics_v1.json"


def config(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "approved": True,
        "bo": {"chunk_size": 8, "fit_maxiter": 10, "mc_samples": 8, "torch_threads": 1},
        "budget": 4,
        "campaign_id": "core",
        "concurrency": 1,
        "data_class": "SYNTHETIC",
        "domain": {
            "approved": True,
            "variables": [
                {"lower": 0.0, "name": "x1", "unit": "dimensionless", "upper": 1.0},
            ],
        },
        "evaluator": "manual",
        "notes": "SYNTHETIC test",
        "objective_definition": "Maximize the supplied synthetic score.",
        "objective_name": "synthetic_score",
        "on_model_error": "pause",
        "policy": "sobol_fixed",
        "pool_size": 8,
        "resources": {"threads_per_evaluation": 1, "timeout_seconds": None},
        "schema_version": 1,
        "seed": 0,
        "warmup": 1,
    }
    payload.update(overrides)
    return payload


def envelope(
    request: dict[str, object], value: float | None, status_name: str = "completed"
) -> dict[str, object]:
    return {
        "campaign_id": request["campaign_id"],
        "candidate_id": request["candidate_id"],
        "config_digest": request["config_digest"],
        "data_class": "SYNTHETIC",
        "input_digest": request["input_digest"],
        "objective_definition": request["objective_definition"],
        "objective_name": request["objective_name"],
        "objective_value": value,
        "optimization_ready": False,
        "parameters": request["parameters"],
        "request_id": request["request_id"],
        "schema_version": 1,
        "status": status_name,
        "timestamps": {"clock": "simulator_logical", "completed": 1.0, "started": 0.0},
        "validation_state": "synthetic_exact" if status_name == "completed" else status_name,
    }


class DomainTests(unittest.TestCase):
    def test_endpoints_and_dimensions(self) -> None:
        one = parse_domain(
            {
                "approved": True,
                "variables": [{"lower": 0.0, "name": "x1", "unit": "mm", "upper": 1.0}],
            }
        )
        self.assertEqual(one.canonical_point([0.0]), (0.0,))
        self.assertEqual(one.canonical_point([1.0]), (1.0,))
        with self.assertRaises(CampaignError):
            one.canonical_point([-0.01])
        with self.assertRaises(CampaignError):
            one.canonical_point([float("nan")])
        two = parse_domain(
            {
                "approved": True,
                "variables": [
                    {"lower": -5.0, "name": "x1", "unit": "dimensionless", "upper": 10.0},
                    {"lower": 0.0, "name": "x2", "unit": "dimensionless", "upper": 15.0},
                ],
            }
        )
        self.assertEqual(two.dimension, 2)
        self.assertEqual(two.canonical_point([-5.0, 15.0]), (-5.0, 15.0))

    def test_step_allowed_and_pool_limits(self) -> None:
        stepped = parse_domain(
            {
                "approved": True,
                "variables": [
                    {"lower": 0.0, "name": "x1", "step": 0.5, "unit": "mm", "upper": 1.0},
                ],
            }
        )
        self.assertEqual(stepped.canonical_point([0.26]), (0.5,))
        self.assertEqual(stepped.cardinality(), 3)
        pool = generate_pool(stepped, 3, 0, 1, random_order_seed=3)
        self.assertEqual(len({item.parameters for item in pool.candidates}), 3)
        with self.assertRaises(PoolError):
            generate_pool(stepped, 4, 0, 1, random_order_seed=3)
        allowed = parse_domain(
            {
                "approved": True,
                "variables": [
                    {
                        "allowed": [0.5, 1.5],
                        "lower": 0.5,
                        "name": "gap",
                        "unit": "mm",
                        "upper": 1.5,
                    }
                ],
            }
        )
        self.assertEqual(allowed.canonical_point([0.6]), (0.5,))
        with self.assertRaises(PoolError) as raised:
            generate_pool(allowed, 4, 1, 1, random_order_seed=2)
        self.assertIn("cardinality", str(raised.exception))

    def test_unapproved_empty_domain_is_not_a_campaign(self) -> None:
        domain = parse_domain({"approved": False, "variables": []})
        self.assertFalse(domain.approved)
        with self.assertRaises(CampaignError):
            parse_domain({"approved": True, "variables": []})

    def test_pool_digest_does_not_follow_the_ambient_dtype(self) -> None:
        import torch

        domain = parse_domain(
            {
                "approved": True,
                "variables": [
                    {"lower": -5.0, "name": "x1", "unit": "dimensionless", "upper": 10.0},
                    {"lower": 0.0, "name": "x2", "unit": "dimensionless", "upper": 15.0},
                ],
            }
        )
        previous = torch.get_default_dtype()
        try:
            torch.set_default_dtype(torch.float32)
            first = generate_pool(domain, 8, 0, 2, random_order_seed=1).table_digest
            torch.set_default_dtype(torch.float64)
            second = generate_pool(domain, 8, 0, 2, random_order_seed=1).table_digest
        finally:
            torch.set_default_dtype(previous)
        self.assertEqual(first, second)


class ContractTests(unittest.TestCase):
    def test_repository_sample_stays_preliminary(self) -> None:
        config_hash = hashlib.sha256(BASELINE.read_bytes()).hexdigest()
        sample_hash = hashlib.sha256(SAMPLE.read_bytes()).hexdigest()
        self.assertEqual(
            config_hash,
            "792ff2b536958e2fab2c5a0d17a0bead9842e7ed7117313a3e539ef1dbe8ecc4",
        )
        self.assertEqual(
            sample_hash,
            "db375191da43bed7a340f27b126635d356dd295c9af6019d512580ee8e72e299",
        )
        self.assertEqual(config_hash, BASELINE_CONFIG_SHA256)
        self.assertEqual(sample_hash, BASELINE_METRICS_SHA256)
        parsed = read_openems_metrics(SAMPLE)
        self.assertEqual(parsed.data_class, "OPENEMS_PRELIMINARY")
        self.assertFalse(parsed.optimization_ready)
        self.assertEqual(parsed.mean_field_enhancement, BASELINE_MEAN_ENHANCEMENT)
        self.assertEqual(parsed.field_cv, BASELINE_FIELD_CV)
        self.assertNotIn("solver_wall_seconds", parsed.raw)
        raw = json.loads(SAMPLE.read_text(encoding="utf-8"))
        raw["optimization_ready"] = True
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "edited.json"
            path.write_text(json.dumps(raw), encoding="utf-8")
            edited = read_openems_metrics(path)
            self.assertEqual(edited.data_class, "OPENEMS_PRELIMINARY")
            self.assertIn("not", edited.reason)
            missing = dict(raw)
            del missing["optimization_ready"]
            missing_path = Path(tmp) / "missing.json"
            missing_path.write_text(json.dumps(missing), encoding="utf-8")
            unread = read_openems_metrics(missing_path)
            self.assertFalse(unread.optimization_ready_present)
            self.assertFalse(unread.optimization_ready)

    def test_execution_reader_does_not_default_ready(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "execution.json"
            path.write_text(
                json.dumps({"solver_exit_code": 0, "status": "completed_unchecked"}),
                encoding="utf-8",
            )
            parsed = read_execution(path)
            self.assertFalse(parsed.convergence_checked)
            self.assertFalse(parsed.optimization_ready)
            self.assertEqual(parsed.status, "completed_unchecked")


class StateTests(unittest.TestCase):
    def test_capacity_budget_failures_and_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "camp"
            campaign = create_campaign(
                config(concurrency=2, warmup=2, budget=5, pool_size=8),
                root,
            )
            first = ask(campaign, 5)
            self.assertEqual(len(first), 2)
            self.assertEqual(ask(campaign, 5), [])
            second = first[1]
            told = tell(campaign, envelope(second, 1.2))
            self.assertEqual(told["kind"], "accept")
            self.assertEqual(status(campaign)["pending"], 1)
            self.assertEqual(status(campaign)["best_objective"], 1.2)
            again = ask(campaign, 5)
            self.assertEqual(len(again), 1)
            self.assertNotEqual(again[0]["candidate_id"], second["candidate_id"])
            journal = (root / "events.jsonl").read_bytes()
            noop = tell(campaign, envelope(second, 1.2))
            self.assertEqual(noop["status"], "noop")
            self.assertEqual((root / "events.jsonl").read_bytes(), journal)
            conflict = envelope(second, 9.0)
            with self.assertRaises(ResultRejected):
                tell(campaign, conflict)
            self.assertEqual(status(campaign)["best_objective"], 1.2)
            self.assertIn(b"conflicting duplicate", (root / "events.jsonl").read_bytes())
            wrong = envelope(first[0], 0.0)
            wrong["request_id"] = "req-missing"
            with self.assertRaises(ResultRejected):
                tell(campaign, wrong)
            self.assertEqual(status(campaign)["pending"], 2)
            bad = envelope(first[0], float("nan"))
            with self.assertRaises(ResultRejected):
                tell(campaign, bad)
            self.assertEqual(status(open_campaign(root))["pending"], 2)
            failed = tell(campaign, envelope(first[0], None, "failed"))
            self.assertEqual(failed["kind"], "failure")
            self.assertIsNone(failed["accepted_objective"])
            self.assertEqual(status(campaign)["best_objective"], 1.2)
            zero = ask(campaign, 1)[0]
            self.assertEqual(tell(campaign, envelope(zero, 0.0))["kind"], "accept")
            negative = ask(campaign, 1)[0]
            self.assertEqual(tell(campaign, envelope(negative, -2.5))["kind"], "accept")
            self.assertEqual(status(campaign)["best_objective"], 1.2)

    def test_exhaustion_all_failures_and_partial_batch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            small = create_campaign(config(pool_size=3, budget=6, warmup=1), Path(tmp) / "small")
            seen: list[str] = []
            while status(small)["state"] == "running":
                batch = ask(small, 2)
                if not batch:
                    break
                for request in batch:
                    seen.append(str(request["candidate_id"]))
                    tell(small, envelope(request, None, "failed"))
            self.assertEqual(len(seen), len(set(seen)))
            self.assertEqual(status(small)["state"], "search_space_exhausted")
            self.assertIsNone(status(small)["best_objective"])
            self.assertEqual(status(small)["accepted"], 0)
        with tempfile.TemporaryDirectory() as tmp:
            partial = create_campaign(
                config(budget=5, concurrency=4, warmup=4, pool_size=8, campaign_id="partial"),
                Path(tmp) / "partial",
            )
            issued = ask(partial, 10)
            self.assertEqual(len(issued), 4)
            for request in issued:
                tell(partial, envelope(request, 1.0))
            self.assertEqual(len(ask(partial, 10)), 1)
            self.assertEqual(status(partial)["issued"], 5)

    def test_restart_lock_and_torn_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "camp"
            campaign = create_campaign(config(budget=2, warmup=1), root)
            request = ask(campaign, 1)[0]
            reloaded = open_campaign(root)
            self.assertEqual(status(reloaded)["pending"], 1)
            tell(reloaded, envelope(request, -0.2))
            self.assertEqual(status(open_campaign(root))["best_objective"], -0.2)
            snapshot = root / "snapshot.json"
            snapshot.write_text("{", encoding="utf-8")
            self.assertEqual(status(open_campaign(root))["best_objective"], -0.2)
            with (root / "events.jsonl").open("a", encoding="utf-8") as handle:
                handle.write('{"broken"')
            self.assertEqual(status(open_campaign(root))["issued"], 1)
            ahead = json.loads(snapshot.read_text(encoding="utf-8"))
            ahead["event_count"] = 50
            snapshot.write_text(json.dumps(ahead), encoding="utf-8")
            with self.assertRaises(ResumeError):
                open_campaign(root)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "locked"
            create_campaign(config(budget=1, warmup=1, pool_size=4, campaign_id="locked"), root)
            script = (
                "import sys\n"
                "from adaptive.state import ask, open_campaign\n"
                "print(len(ask(open_campaign(sys.argv[1]), 1)))\n"
            )
            env = os.environ.copy()
            env.pop("PYTHONPATH", None)
            first = subprocess.run(
                [sys.executable, "-c", script, str(root)],
                check=False,
                capture_output=True,
                text=True,
                env=env,
            )
            second = subprocess.run(
                [sys.executable, "-c", script, str(root)],
                check=False,
                capture_output=True,
                text=True,
                env=env,
            )
            # Run sequentially first to confirm the script works, then concurrently.
            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertEqual(int(first.stdout.strip()) + int(second.stdout.strip()), 1)
            self.assertEqual(status(open_campaign(root))["issued"], 1)

    def test_concurrent_asks_cannot_overshoot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "race"
            create_campaign(config(budget=1, warmup=1, pool_size=4, campaign_id="race"), root)
            script = (
                "import sys\n"
                "from adaptive.state import ask, open_campaign\n"
                "print(len(ask(open_campaign(sys.argv[1]), 1)))\n"
            )
            env = os.environ.copy()
            env.pop("PYTHONPATH", None)
            processes = [
                subprocess.Popen(
                    [sys.executable, "-c", script, str(root)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    env=env,
                )
                for _ in range(2)
            ]
            counts: list[int] = []
            for process in processes:
                stdout, stderr = process.communicate()
                self.assertEqual(process.returncode, 0, stderr)
                counts.append(int(stdout.strip()))
            self.assertEqual(sum(counts), 1)

    def test_dry_run_and_unapproved_preflight(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "nope"
            summary = plan_campaign(config(campaign_id="planned"))
            self.assertFalse(out.exists())
            self.assertEqual(summary["pool_size"], 8)
            self.assertIn("table_digest", summary)
            env = os.environ.copy()
            env.pop("PYTHONPATH", None)
            dry = subprocess.run(
                [
                    sys.executable,
                    "scripts/adaptive_search.py",
                    "init",
                    "--config",
                    "configs/adaptive/openems_contract.example.json",
                    "--out",
                    str(out),
                    "--dry-run",
                ],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(dry.returncode, 0, dry.stdout)
            self.assertFalse(out.exists())
            self.assertIn("preflight_rejected=1", dry.stderr)
            self.assertIn("solver_ran=no", dry.stderr)
            with self.assertRaises(PreflightError):
                create_campaign(
                    json.loads(
                        (ROOT / "configs/adaptive/openems_contract.example.json").read_text()
                    ),
                    out,
                )
            self.assertFalse(out.exists())

    def test_reconcile_does_not_resubmit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            campaign = create_campaign(config(budget=2, warmup=1), Path(tmp) / "camp")
            request = ask(campaign, 1)[0]
            reconcile(campaign, str(request["request_id"]), "cancel", "worker acknowledgement lost")
            self.assertEqual(status(campaign)["pending"], 0)
            self.assertEqual(status(campaign)["issued"], 1)
            self.assertIsNone(status(campaign)["best_objective"])

    def test_selector_source_does_not_read_the_pool_optimum(self) -> None:
        for name in ("policies.py", "bo.py", "state.py", "simulator.py"):
            text = (ROOT / "optimization" / "adaptive" / name).read_text(encoding="utf-8")
            self.assertNotIn("finite_pool_maximum", text)


class ScheduleTests(unittest.TestCase):
    def test_equal_duration_oracle(self) -> None:
        makespans = {}
        submissions = {}
        for cap in (1, 2, 4):
            with tempfile.TemporaryDirectory() as tmp:
                campaign = create_campaign(
                    config(
                        campaign_id=f"cap{cap}",
                        concurrency=cap,
                        warmup=8,
                        budget=8,
                        pool_size=16,
                    ),
                    Path(tmp) / "camp",
                )
                durations = {f"c{index:04d}": 10.0 for index in range(16)}
                result = run_simulation(
                    campaign,
                    durations=durations,
                    scheduling="dynamic",
                    evaluate=lambda _values: 1.0,
                    initial_wait=5.0,
                    submit_time=0.0,
                )
                summary = schedule_summary(result.attempts, concurrency=cap, submit_time=0.0)
                makespans[cap] = summary["makespan_first_start_to_last_end"]
                submissions[cap] = summary["submission_to_end"]
                self.assertEqual(summary["first_start"], 5.0)
        self.assertEqual(makespans, {1: 80.0, 2: 40.0, 4: 20.0})
        self.assertEqual(submissions, {1: 85.0, 2: 45.0, 4: 25.0})
        self.assertEqual(8 / makespans[1], 0.1)
        self.assertEqual(8 / makespans[2], 0.2)
        self.assertEqual(8 / makespans[4], 0.4)
        self.assertEqual(makespans[1] / makespans[1], 1.0)
        self.assertEqual(makespans[1] / makespans[2], 2.0)
        self.assertEqual(makespans[1] / makespans[4], 4.0)

    def test_static_versus_dynamic_oracle(self) -> None:
        expected = {
            "static_batch": {
                "c0000": (0.0, 10.0),
                "c0001": (0.0, 1.0),
                "c0002": (10.0, 11.0),
                "c0003": (10.0, 11.0),
                "makespan": 11.0,
                "busy": 13.0,
                "capacity": 22.0,
            },
            "dynamic": {
                "c0000": (0.0, 10.0),
                "c0001": (0.0, 1.0),
                "c0002": (1.0, 2.0),
                "c0003": (2.0, 3.0),
                "makespan": 10.0,
                "busy": 13.0,
                "capacity": 20.0,
            },
        }
        for scheduling, oracle in expected.items():
            with tempfile.TemporaryDirectory() as tmp:
                campaign = create_campaign(
                    config(
                        campaign_id=scheduling,
                        concurrency=2,
                        warmup=4,
                        budget=4,
                        pool_size=8,
                    ),
                    Path(tmp) / "camp",
                )
                durations = {f"c{index:04d}": 10.0 if index == 0 else 1.0 for index in range(8)}
                result = run_simulation(
                    campaign,
                    durations=durations,
                    scheduling=scheduling,
                    evaluate=lambda _values: 1.0,
                )
                observed = {job.candidate_id: (job.start, job.end) for job in result.jobs}
                for candidate_id in ("c0000", "c0001", "c0002", "c0003"):
                    self.assertEqual(observed[candidate_id], oracle[candidate_id])
                summary = schedule_summary(result.attempts, concurrency=2, submit_time=0.0)
                self.assertEqual(summary["makespan_first_start_to_last_end"], oracle["makespan"])
                self.assertEqual(summary["busy_slot_seconds"], oracle["busy"])
                self.assertEqual(summary["capacity_slot_seconds"], oracle["capacity"])

    def test_failure_prefix_is_not_a_zero(self) -> None:
        attempts = [
            Attempt(0, 0.0, 1.0, 1.2, True),
            Attempt(1, 0.0, 2.0, None, False),
            Attempt(2, 0.0, 3.0, 1.1, True),
            Attempt(3, 0.0, 4.0, 1.8, True),
        ]
        self.assertEqual(completion_best(attempts), [1.2, 1.2, 1.2, 1.8])
        self.assertNotIn(0.0, completion_best(attempts))
        # Issued index 1 finishes last, so the prefix curve cannot use 1.8 early.
        reordered = [
            Attempt(0, 0.0, 5.0, 1.0, True),
            Attempt(1, 0.0, 1.0, 5.0, True),
        ]
        self.assertEqual(prefix_best(reordered), [1.0, 5.0])
        self.assertEqual(completion_best(reordered), [5.0, 5.0])
        self.assertEqual(prefix_best([Attempt(1, 0.0, 1.0, 5.0, True)]), [])
        timing = time_to_target(
            [
                Attempt(0, 0.0, 100.0, 0.0, True),
                Attempt(1, 0.0, 1.0, 10.0, True),
            ],
            5.0,
        )
        self.assertEqual(timing["actual_first_hit_time"], 1.0)
        self.assertEqual(timing["dispatched_prefix_ready_time"], 100.0)
        gap = time_to_target([Attempt(1, 0.0, 1.0, 10.0, True)], 5.0)
        self.assertEqual(gap["actual_first_hit_time"], 1.0)
        self.assertIsNone(gap["dispatched_prefix_evaluations"])
        self.assertIsNone(gap["dispatched_prefix_ready_time"])


class PhysicalEligibilityTests(unittest.TestCase):
    def test_unapproved_manual_campaign_cannot_accept_a_fake_score(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "manual-physical"
            with self.assertRaises(PreflightError):
                create_campaign(
                    config(
                        approved=False,
                        campaign_id="unapproved-manual",
                        data_class="OPENEMS_VALIDATED",
                        domain={
                            "approved": False,
                            "variables": [
                                {
                                    "lower": 0.5,
                                    "name": "slot_gap_mm",
                                    "unit": "mm",
                                    "upper": 0.5,
                                }
                            ],
                        },
                        evaluator="manual",
                        objective_definition="Maximize mean_field_enhancement.",
                        objective_name="mean_field_enhancement",
                    ),
                    root,
                )
            self.assertFalse(root.exists())

    def test_self_asserted_evidence_does_not_train(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            campaign = create_campaign(
                config(
                    campaign_id="approved-physical",
                    data_class="OPENEMS_VALIDATED",
                    domain={
                        "approved": True,
                        "variables": [
                            {"lower": 0.5, "name": "slot_gap_mm", "unit": "mm", "upper": 0.5}
                        ],
                    },
                    evaluator="manual",
                    objective_definition="Maximize mean_field_enhancement.",
                    objective_name="mean_field_enhancement",
                    pool_size=1,
                ),
                Path(tmp) / "physical",
            )
            request = ask(campaign, 1)[0]
            claimed = envelope(request, 999.0)
            claimed["data_class"] = "OPENEMS_VALIDATED"
            claimed["optimization_ready"] = True
            claimed["convergence_checked"] = True
            claimed["reference_exit_code"] = 0
            claimed["silicon_exit_code"] = 0
            claimed["provenance"] = {
                "convergence_evidence": "DOES_NOT_EXIST",
                "model_approved": True,
            }
            recorded = tell(campaign, claimed)
            self.assertEqual(recorded["kind"], "ineligible")
            self.assertIsNone(recorded["accepted_objective"])
            current = status(campaign)
            self.assertEqual(current["accepted"], 0)
            self.assertEqual(current["ineligible"], 1)
            self.assertIsNone(current["best_objective"])
            install_physical_evidence_validator(synthetic_injected_validator)
            try:
                fresh = create_campaign(
                    config(
                        budget=2,
                        campaign_id="validator-boundary",
                        data_class="OPENEMS_VALIDATED",
                        domain={
                            "approved": True,
                            "variables": [
                                {
                                    "lower": 0.5,
                                    "name": "slot_gap_mm",
                                    "unit": "mm",
                                    "upper": 0.75,
                                }
                            ],
                        },
                        evaluator="manual",
                        objective_definition="Maximize mean_field_enhancement.",
                        objective_name="mean_field_enhancement",
                        pool_size=2,
                        warmup=1,
                    ),
                    Path(tmp) / "validated",
                )
                validated_request = ask(fresh, 1)[0]
                accepted = envelope(validated_request, 1.5)
                accepted["data_class"] = "OPENEMS_VALIDATED"
                accepted["optimization_ready"] = True
                accepted["convergence_checked"] = True
                accepted["reference_exit_code"] = 0
                accepted["silicon_exit_code"] = 0
                accepted["provenance"] = {
                    "convergence_evidence": "SYNTHETIC_INJECTED_VALIDATOR",
                    "model_approved": True,
                }
                self.assertEqual(tell(fresh, accepted)["kind"], "accept")
                denied = envelope(ask(fresh, 1)[0], 999.0)
                denied["data_class"] = "OPENEMS_VALIDATED"
                denied["optimization_ready"] = True
                denied["convergence_checked"] = True
                denied["reference_exit_code"] = 0
                denied["silicon_exit_code"] = 0
                denied["provenance"] = {
                    "convergence_evidence": "DOES_NOT_EXIST",
                    "model_approved": True,
                }
                self.assertEqual(tell(fresh, denied)["kind"], "ineligible")
                self.assertEqual(status(fresh)["best_objective"], 1.5)
                self.assertEqual(status(fresh)["accepted"], 1)
            finally:
                install_physical_evidence_validator(None)


if __name__ == "__main__":
    unittest.main()
