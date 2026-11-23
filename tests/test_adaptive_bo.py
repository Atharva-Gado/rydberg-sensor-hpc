"""Gaussian-process and qLogNEI behavior tests."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from adaptive.bo import BoSelection, select_qlognei, tie_safe_index
from adaptive.errors import ModelFitError
from adaptive.serialize import expect_finite, expect_list
from adaptive.state import ask, create_campaign, status, tell
from adaptive.synthetic import BRANIN_DEFINITION, evaluate_problem

BOUNDS = [(0.0, 1.0)]
CANDIDATES = [[index / 10] for index in range(11)]
OBSERVED_X = [[0.0], [0.05], [0.15], [0.25], [0.6], [0.7], [0.8], [1.0]]
HIGH_LEFT = [1.0, 1.0, 1.0, 0.8, -1.0, -1.0, -1.0, -1.0]
HIGH_RIGHT = [-1.0, -1.0, -1.0, -1.0, 0.8, 1.0, 1.0, 1.0]
ELIGIBLE = [2, 4, 5, 9]


def branin_config(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "approved": True,
        "bo": {"chunk_size": 8, "fit_maxiter": 15, "mc_samples": 16, "torch_threads": 1},
        "budget": 6,
        "campaign_id": "bo",
        "concurrency": 1,
        "data_class": "SYNTHETIC",
        "domain": {
            "approved": True,
            "variables": [
                {"lower": -5.0, "name": "x1", "unit": "dimensionless", "upper": 10.0},
                {"lower": 0.0, "name": "x2", "unit": "dimensionless", "upper": 15.0},
            ],
        },
        "evaluator": "branin",
        "notes": "SYNTHETIC",
        "objective_definition": BRANIN_DEFINITION,
        "objective_name": "negated_branin",
        "on_model_error": "pause",
        "policy": "bo_async",
        "pool_size": 16,
        "resources": {"threads_per_evaluation": 1, "timeout_seconds": None},
        "schema_version": 1,
        "seed": 0,
        "warmup": 4,
    }
    payload.update(overrides)
    return payload


def success(request: dict[str, object]) -> dict[str, object]:
    raw_values = expect_list(request.get("parameter_values"), "parameter_values")
    value = evaluate_problem("branin", [expect_finite(item, "parameter") for item in raw_values])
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
        "status": "completed",
        "timestamps": {"clock": "simulator_logical", "completed": 1.0, "started": 0.0},
        "validation_state": "synthetic_exact",
    }


def choose(values: list[float], pending: list[list[float]]) -> BoSelection:
    return select_qlognei(
        train_x=OBSERVED_X,
        train_y=values,
        pending_x=pending,
        candidate_x=[CANDIDATES[index] for index in ELIGIBLE],
        candidate_indices=ELIGIBLE,
        bounds=BOUNDS,
        seed=1,
        mc_samples=64,
        chunk_size=2,
        fit_maxiter=30,
        torch_threads=1,
    )


class BayesianTests(unittest.TestCase):
    def test_observations_change_the_acquisition_choice(self) -> None:
        left = choose(HIGH_LEFT, [])
        right = choose(HIGH_RIGHT, [])
        self.assertNotEqual(left.candidate_index, right.candidate_index)
        self.assertFalse(
            all(abs(a - b) < 1e-6 for a, b in zip(left.scores, right.scores, strict=True))
        )
        self.assertEqual(left.metadata["acquisition_class"], "qLogNoisyExpectedImprovement")
        self.assertIn("not an empirical mesh-error", str(left.metadata["noise_floor_meaning"]))
        pending = choose(HIGH_LEFT, [CANDIDATES[left.candidate_index]])
        self.assertEqual(pending.metadata["pending_rows"], 1)
        left_rows = left.metadata["full_baseline_rows"]
        pending_rows = pending.metadata["full_baseline_rows"]
        if not isinstance(left_rows, int) or not isinstance(pending_rows, int):
            raise AssertionError("baseline row counts must be integers")
        self.assertGreater(pending_rows, left_rows)
        self.assertFalse(
            all(abs(a - b) < 1e-6 for a, b in zip(left.scores, pending.scores, strict=True))
        )

    def test_decision_seed_restores_the_caller_rng_and_dtype(self) -> None:
        import torch

        torch.manual_seed(99)  # pyright: ignore[reportUnknownMemberType]
        torch.set_default_dtype(torch.float32)
        before = torch.get_rng_state().clone()
        selection = choose(HIGH_LEFT, [])
        self.assertEqual(torch.get_default_dtype(), torch.float32)
        self.assertTrue(torch.equal(before, torch.get_rng_state()))
        self.assertEqual(selection.metadata["decision_seed"], 1)
        self.assertEqual(selection.metadata["rng_policy"], "scoped_fork_rng")
        torch.manual_seed(7)  # pyright: ignore[reportUnknownMemberType]
        torch.set_default_dtype(torch.float32)
        before_error = torch.get_rng_state().clone()
        from botorch.exceptions import InputDataError

        with self.assertRaises(InputDataError):
            select_qlognei(
                train_x=OBSERVED_X,
                train_y=[float("nan"), *HIGH_LEFT[1:]],
                pending_x=[],
                candidate_x=[CANDIDATES[index] for index in ELIGIBLE],
                candidate_indices=ELIGIBLE,
                bounds=BOUNDS,
                seed=3,
                mc_samples=4,
                chunk_size=2,
                fit_maxiter=5,
                torch_threads=1,
            )
        self.assertEqual(torch.get_default_dtype(), torch.float32)
        self.assertTrue(torch.equal(before_error, torch.get_rng_state()))

    def test_chunked_scores_match(self) -> None:
        fine = select_qlognei(
            train_x=OBSERVED_X,
            train_y=HIGH_LEFT,
            pending_x=[],
            candidate_x=[CANDIDATES[index] for index in ELIGIBLE],
            candidate_indices=ELIGIBLE,
            bounds=BOUNDS,
            seed=1,
            mc_samples=64,
            chunk_size=1,
            fit_maxiter=30,
            torch_threads=1,
        )
        coarse = select_qlognei(
            train_x=OBSERVED_X,
            train_y=HIGH_LEFT,
            pending_x=[],
            candidate_x=[CANDIDATES[index] for index in ELIGIBLE],
            candidate_indices=ELIGIBLE,
            bounds=BOUNDS,
            seed=1,
            mc_samples=64,
            chunk_size=10,
            fit_maxiter=30,
            torch_threads=1,
        )
        self.assertEqual(fine.candidate_index, coarse.candidate_index)
        for left, right in zip(fine.scores, coarse.scores, strict=True):
            self.assertAlmostEqual(left, right, places=8)

    def test_tie_breaks_to_the_lower_candidate_index(self) -> None:
        self.assertEqual(tie_safe_index([5, 1, 3], [1.0, 1.0, 0.0]), 1)

    def test_campaign_uses_qlognei_after_warmup_and_replay_matches(self) -> None:
        def run(directory: Path) -> list[tuple[str, str]]:
            campaign = create_campaign(branin_config(), directory)
            chosen: list[tuple[str, str]] = []
            while status(campaign)["state"] == "running":
                requests = ask(campaign, 1)
                if not requests:
                    break
                request = requests[0]
                chosen.append((str(request["candidate_id"]), str(request["selection_reason"])))
                tell(campaign, success(request))
            return chosen

        with tempfile.TemporaryDirectory() as tmp:
            first = run(Path(tmp) / "a")
            second = run(Path(tmp) / "b")
        self.assertEqual(first, second)
        self.assertIn("qlognei", [reason for _candidate, reason in first])
        self.assertEqual([reason for _candidate, reason in first[:4]], ["shared_warmup"] * 4)

    def test_model_error_pauses_or_marks_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paused = create_campaign(branin_config(campaign_id="pause"), Path(tmp) / "pause")
            for _ in range(4):
                request = ask(paused, 1)[0]
                tell(paused, success(request))
            with patch(
                "adaptive.bo.select_qlognei", side_effect=ModelFitError("forced fit failure")
            ):
                with self.assertRaises(ModelFitError):
                    ask(paused, 1)
            self.assertEqual(status(paused)["state"], "paused")
            self.assertIn("forced fit failure", str(status(paused)["last_error"]))
            self.assertEqual(ask(paused, 1), [])
            fallback = create_campaign(
                branin_config(campaign_id="fallback", on_model_error="sobol"),
                Path(tmp) / "fallback",
            )
            for _ in range(4):
                request = ask(fallback, 1)[0]
                tell(fallback, success(request))
            with patch(
                "adaptive.bo.select_qlognei", side_effect=ModelFitError("forced fit failure")
            ):
                request = ask(fallback, 1)[0]
            self.assertEqual(request["selection_reason"], "model_error_sobol_fallback")
            self.assertEqual(status(fallback)["fallback_count"], 1)
            self.assertEqual(status(fallback)["state"], "running")

    def test_sync_barrier_and_pending_are_not_training_labels(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            campaign = create_campaign(
                branin_config(
                    campaign_id="sync", policy="bo_sync", concurrency=2, warmup=2, budget=4
                ),
                Path(tmp) / "sync",
            )
            first = ask(campaign, 2)
            self.assertEqual(len(first), 2)
            tell(campaign, success(first[0]))
            self.assertEqual(ask(campaign, 2), [])
            tell(campaign, success(first[1]))
            self.assertEqual(len(ask(campaign, 2)), 2)


class NumericStabilityTests(unittest.TestCase):
    def test_hartmann_is_independent_of_ambient_dtype_and_bo_order(self) -> None:
        import torch

        point = [0.114614, 0.555649, 0.852547]
        torch.set_default_dtype(torch.float32)
        low = evaluate_problem("hartmann3", point)
        self.assertEqual(torch.get_default_dtype(), torch.float32)
        torch.set_default_dtype(torch.float64)
        high = evaluate_problem("hartmann3", point)
        self.assertEqual(torch.get_default_dtype(), torch.float64)
        self.assertEqual(low, high)
        torch.set_default_dtype(torch.float32)
        before = evaluate_problem("hartmann3", point)
        select_qlognei(
            train_x=OBSERVED_X,
            train_y=HIGH_LEFT,
            pending_x=[],
            candidate_x=CANDIDATES,
            candidate_indices=list(range(len(CANDIDATES))),
            bounds=BOUNDS,
            seed=0,
            mc_samples=4,
            chunk_size=4,
            fit_maxiter=5,
        )
        after = evaluate_problem("hartmann3", point)
        self.assertEqual(before, after)
        self.assertEqual(torch.get_default_dtype(), torch.float32)
        torch.set_default_dtype(torch.float64)

    def test_invalid_acquisition_does_not_select_the_first_candidate(self) -> None:
        self.assertEqual(tie_safe_index([0, 1], [float("-inf"), 1.0]), 1)
        self.assertEqual(tie_safe_index([0, 1], [float("-inf"), float("-inf")]), 0)
        with self.assertRaises(ModelFitError):
            tie_safe_index([0, 1], [float("nan"), 1.0])
        with self.assertRaises(ModelFitError):
            tie_safe_index([0, 1], [float("inf"), 1.0])


if __name__ == "__main__":
    unittest.main()
