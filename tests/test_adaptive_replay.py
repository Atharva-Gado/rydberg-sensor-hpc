"""Fresh-process checks for decision-level random seeds.

The saved v2 candidate ids are an uncontrolled-RNG record. These tests compare
new seeded runs with each other, including a process that resumes mid-campaign.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _drive(spec_path: Path) -> None:
    import torch

    from adaptive.serialize import expect_int
    from adaptive.state import ask, create_campaign, open_campaign, status, tell
    from adaptive.synthetic import PROBLEMS, evaluate_problem

    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    torch.manual_seed(int(spec["ambient_seed"]))  # pyright: ignore[reportUnknownMemberType]
    torch.set_default_dtype(getattr(torch, str(spec["dtype"])))
    root = Path(str(spec["root"]))
    problem = str(spec["problem"])
    spec_problem = PROBLEMS[problem]
    cap = int(spec["concurrency"])
    checkpoint_path = Path(str(spec["checkpoint"])) if spec.get("checkpoint") else None
    stop_after = spec.get("stop_after_issued")
    durations = {f"c{index:04d}": 1.0 for index in range(int(spec["pool_size"]))}
    if checkpoint_path is not None and checkpoint_path.is_file():
        saved = json.loads(checkpoint_path.read_text(encoding="utf-8"))
        campaign = open_campaign(root)
        now = float(saved["now"])
        free_at = [float(item) for item in saved["free_at"]]
        inflight = [
            (float(item["end"]), float(item["start"]), item["request"])
            for item in saved["inflight"]
        ]
    else:
        variables = [
            {"lower": lower, "name": name, "unit": unit, "upper": upper}
            for name, lower, upper, unit in spec_problem.variables
        ]
        campaign = create_campaign(
            {
                "approved": True,
                "bo": {
                    "chunk_size": 128,
                    "fit_maxiter": 50,
                    "mc_samples": 128,
                    "torch_threads": 1,
                },
                "budget": int(spec["budget"]),
                "campaign_id": str(spec["campaign_id"]),
                "concurrency": cap,
                "data_class": "SYNTHETIC",
                "domain": {"approved": True, "variables": variables},
                "evaluator": spec_problem.evaluator,
                "notes": "SYNTHETIC seeded replay",
                "objective_definition": spec_problem.objective_definition,
                "objective_name": spec_problem.objective_name,
                "on_model_error": "pause",
                "policy": "bo_async",
                "pool_size": int(spec["pool_size"]),
                "resources": {"threads_per_evaluation": 1, "timeout_seconds": None},
                "schema_version": 1,
                "seed": int(spec["seed"]),
                "warmup": int(spec["warmup"]),
            },
            root,
        )
        now = 0.0
        free_at = [0.0 for _ in range(cap)]
        inflight = []
    while True:
        current = status(campaign)
        pending = expect_int(current["pending"], "pending")
        if current["state"] in {"paused", "complete", "search_space_exhausted"} and pending == 0:
            break
        launched = False
        if current["state"] == "running":
            free = sum(1 for moment in free_at if moment <= now + 1e-12)
            slots = min(free, cap - len(inflight))
            issued_now = expect_int(current["issued"], "issued")
            budget = expect_int(current["budget"], "budget")
            if slots > 0 and issued_now < budget:
                for request in ask(campaign, slots):
                    candidate_id = str(request["candidate_id"])
                    worker = min(range(cap), key=lambda index: free_at[index])
                    start = max(now, free_at[worker])
                    end = start + durations[candidate_id]
                    free_at[worker] = end
                    inflight.append((end, start, request))
                    launched = True
        issued_after = expect_int(status(campaign)["issued"], "issued")
        if stop_after is not None and issued_after >= int(stop_after):
            if checkpoint_path is None:
                raise RuntimeError("stop requested without a checkpoint path")
            checkpoint_path.write_text(
                json.dumps(
                    {
                        "free_at": free_at,
                        "inflight": [
                            {"end": end, "request": request, "start": start}
                            for end, start, request in inflight
                        ],
                        "now": now,
                    }
                ),
                encoding="utf-8",
            )
            return
        if launched:
            continue
        if not inflight:
            break
        inflight.sort(key=lambda item: (item[0], str(item[2]["request_id"])))
        end, start, request = inflight.pop(0)
        now = end
        values = [
            float(item)
            for item in request["parameter_values"]
            if isinstance(item, (int, float)) and not isinstance(item, bool)
        ]
        objective = evaluate_problem(problem, values)
        tell(
            campaign,
            {
                "auxiliary": {},
                "campaign_id": request["campaign_id"],
                "candidate_id": request["candidate_id"],
                "config_digest": request["config_digest"],
                "convergence_checked": False,
                "data_class": "SYNTHETIC",
                "input_digest": request["input_digest"],
                "objective_definition": request["objective_definition"],
                "objective_name": request["objective_name"],
                "objective_value": objective,
                "optimization_ready": False,
                "parameters": request["parameters"],
                "provenance": {"clock": "simulator_logical"},
                "raw_result": {"synthetic_value": objective},
                "reason": "",
                "request_id": request["request_id"],
                "schema_version": 1,
                "status": "completed",
                "timestamps": {
                    "clock": "simulator_logical",
                    "completed": end,
                    "started": start,
                },
                "validation_state": "synthetic_exact",
            },
        )
    identifiers: list[str] = []
    for line in (root / "events.jsonl").read_text(encoding="utf-8").splitlines():
        event = json.loads(line)
        if event.get("type") != "reserved":
            continue
        identifiers.append(str(event["payload"]["request"]["candidate_id"]))
    print(json.dumps(identifiers))


class SeededReplayTests(unittest.TestCase):
    def test_branin_and_hartmann_replays_match_across_processes(self) -> None:
        cases = [
            ("branin", 2, 4, "branin-s2-bo_async-dynamic-c4"),
            ("hartmann3", 0, 4, "hartmann3-s0-bo_async-dynamic-c4"),
        ]
        for problem, seed, cap, campaign_id in cases:
            with self.subTest(problem=problem, seed=seed, cap=cap):
                with tempfile.TemporaryDirectory() as tmp:
                    left = self._run(
                        Path(tmp) / "left", problem, seed, cap, campaign_id, 11, "float32"
                    )
                    right = self._run(
                        Path(tmp) / "right", problem, seed, cap, campaign_id, 99, "float64"
                    )
                    self.assertEqual(left, right)
                    self.assertEqual(len(left), 32)
        with tempfile.TemporaryDirectory() as tmp:
            full = self._run(
                Path(tmp) / "full",
                "branin",
                2,
                4,
                "branin-s2-bo_async-dynamic-c4",
                3,
                "float64",
            )
            root = Path(tmp) / "resumed"
            checkpoint = Path(tmp) / "checkpoint.json"
            self._run(
                root,
                "branin",
                2,
                4,
                "branin-s2-bo_async-dynamic-c4",
                5,
                "float32",
                stop_after_issued=16,
                checkpoint=checkpoint,
            )
            resumed = self._run(
                root,
                "branin",
                2,
                4,
                "branin-s2-bo_async-dynamic-c4",
                123,
                "float64",
                checkpoint=checkpoint,
            )
            self.assertEqual(resumed, full)

    def _run(
        self,
        root: Path,
        problem: str,
        seed: int,
        cap: int,
        campaign_id: str,
        ambient_seed: int,
        dtype_name: str,
        stop_after_issued: int | None = None,
        checkpoint: Path | None = None,
    ) -> list[str]:
        spec = {
            "ambient_seed": ambient_seed,
            "budget": 32,
            "campaign_id": campaign_id,
            "checkpoint": None if checkpoint is None else str(checkpoint),
            "concurrency": cap,
            "dtype": dtype_name,
            "pool_size": 1024,
            "problem": problem,
            "root": str(root),
            "seed": seed,
            "stop_after_issued": stop_after_issued,
            "warmup": 8,
        }
        spec_path = root.parent / f"{root.name}-spec.json"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        env = os.environ.copy()
        env.pop("PYTHONPATH", None)
        completed = subprocess.run(
            [sys.executable, str(Path(__file__)), "drive", str(spec_path)],
            check=False,
            capture_output=True,
            text=True,
            env=env,
            cwd=ROOT,
        )
        if completed.returncode != 0:
            raise AssertionError(completed.stderr[-4000:] or completed.stdout[-4000:])
        if stop_after_issued is not None:
            return []
        return json.loads(completed.stdout.strip().splitlines()[-1])


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "drive":
        _drive(Path(sys.argv[2]))
    else:
        unittest.main()
