"""Two-parameter completion, fifteen-point table, and offline replay checks."""

from __future__ import annotations

import json
import tempfile
import unittest
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import cast
from unittest.mock import patch

from adaptive.docker_gateway import (
    aggregate_source_digest,
    execution_labels,
    snapshot_evaluator_source,
    source_manifest,
)
from adaptive.domain import generate_pool, parse_domain
from adaptive.errors import CampaignError
from adaptive.measured_study import (
    REPLAY_ORIGIN,
    SCHEMA_WIDTH_GAP_2D,
    SOURCE_FILES,
    accepted_pairs_from_run,
    build_measured_dataset,
    completion_targets,
    pair_key,
    replay_measured_benchmark,
    two_parameter_universe,
    write_replay_report,
)
from adaptive.policies import Decision, SelectionView
from adaptive.serialize import read_json, sha256_file, sha256_json, write_json
from adaptive.state import choose, normalize_config

ROOT = Path(__file__).resolve().parents[1]
PILOT = ROOT / "runs" / "adaptive-docker" / "20261124T215609-2d-pilot"
DEFINITION = (
    "Maximize mean_field_enhancement from each candidate's own matched reference "
    "and silicon evaluations. This is a bounded preliminary integration trial, "
    "not physical validation."
)
BATCH_CONFIGS = (
    ROOT / "configs" / "adaptive" / "mac_two_parameter_completion_gap_0_5.json",
    ROOT / "configs" / "adaptive" / "mac_two_parameter_completion_gap_0_625.json",
    ROOT / "configs" / "adaptive" / "mac_two_parameter_completion_gap_0_75.json",
)


class TwoParameterComparisonTests(unittest.TestCase):
    def test_difference_set_and_batch_pools(self) -> None:
        if not PILOT.is_dir():
            self.skipTest("two-parameter pilot run is not present")
        plan = completion_targets(PILOT)
        missing: set[tuple[float, float]] = set()
        for item in cast(list[object], plan["missing_pairs"]):
            pair = cast(tuple[object, ...], item)
            missing.add((float(cast(float, pair[0])), float(cast(float, pair[1]))))
        self.assertEqual(missing, {
            (2.0, 0.5),
            (2.1, 0.5),
            (2.3, 0.5),
            (2.1, 0.625),
            (2.3, 0.625),
            (2.4, 0.625),
            (2.0, 0.75),
            (2.2, 0.75),
            (2.3, 0.75),
        })
        accepted = accepted_pairs_from_run(PILOT)
        self.assertEqual(len(accepted | missing), 15)
        self.assertFalse(accepted & missing)
        for path in BATCH_CONFIGS:
            document = cast(dict[str, object], json.loads(path.read_text(encoding="utf-8")))
            document["baseline_config"] = str(
                ROOT / "configs" / "adaptive" / "mac_two_parameter_pilot_baseline.json"
            )
            normalized = normalize_config(document)
            domain = parse_domain(normalized["domain"])
            pool = generate_pool(
                domain,
                3,
                0,
                1,
                random_order_seed=0 + 7919,
            )
            pairs = {tuple(float(value) for value in item.parameters) for item in pool.candidates}
            self.assertEqual(len(pairs), 3)
            self.assertTrue(pairs.isdisjoint(accepted))
            self.assertTrue(pairs.issubset(missing))

    def test_pair_key_separates_same_width_different_gap(self) -> None:
        self.assertNotEqual(pair_key(2.0, 0.5), pair_key(2.0, 0.625))
        self.assertEqual(len(two_parameter_universe()), 15)

    def test_dataset_rejects_bad_two_parameter_inputs(self) -> None:
        cases = (
            ("duplicate", self._duplicate),
            ("missing width/gap", self._missing_pair),
            ("data_origin", self._injected),
            ("journal objective", self._tamper_objective),
            ("image_id differs", self._change_image),
        )
        for label, builder in cases:
            with self.subTest(label=label):
                with self._workspace() as root:
                    builder(root)
                    with self.assertRaisesRegex(CampaignError, label):
                        build_measured_dataset(
                            [path for path in (root / "runs").iterdir()],
                            root / "dataset",
                            repo_root=root,
                            schema=SCHEMA_WIDTH_GAP_2D,
                        )
                    self.assertFalse((root / "dataset").exists())

    def test_replay_hides_labels_shares_warmup_and_reproduces_seed_zero(self) -> None:
        with self._workspace() as root:
            scores = {key: 1.0 + key / 100.0 for key in range(15)}
            scores.update({
                pair_key(2.2, 0.625): 3.86033114788991,
                pair_key(2.2, 0.5): 5.138510846156512,
                pair_key(2.4, 0.75): 2.4893005439919866,
                pair_key(2.0, 0.625): 3.4706406649932324,
                pair_key(2.4, 0.5): 2.6635482310887753,
                pair_key(2.1, 0.75): 2.28094939673919,
            })
            self.write_software_run(root / "runs" / "all", range(15), scores=scores)
            dataset = build_measured_dataset(
                [root / "runs" / "all"],
                root / "dataset",
                repo_root=root,
                schema=SCHEMA_WIDTH_GAP_2D,
            )
            seen: list[tuple[tuple[float, ...], tuple[tuple[float, float], ...]]] = []
            real_choose = choose

            def spy(view: SelectionView) -> Decision | None:
                values = tuple(item.value for item in view.observations)
                pairs = tuple(
                    (item.parameters[0], item.parameters[1]) for item in view.observations
                )
                decision = real_choose(view)
                seen.append((values, pairs))
                if decision is not None:
                    chosen = (decision.parameters[0], decision.parameters[1])
                    self.assertNotIn(chosen, pairs)
                return decision

            with patch("adaptive.state.choose", side_effect=spy), patch(
                "adaptive.docker_gateway.real_runtime",
                side_effect=AssertionError("docker started"),
            ):
                study = replay_measured_benchmark(dataset / "dataset.json", root / "study")
            previous: tuple[float, ...] = ()
            for values, _pairs in seen:
                if len(values) == 0:
                    previous = ()
                else:
                    self.assertEqual(values[:-1], previous)
                previous = values
            manifest = cast(
                dict[str, object],
                json.loads((study / "manifest.json").read_text(encoding="utf-8")),
            )
            self.assertEqual(manifest["label"], REPLAY_ORIGIN)
            self.assertFalse(manifest["solver_ran"])
            self.assertEqual(manifest["real_solver_calls"], 0)
            self.assertEqual(manifest["campaigns"], 60)
            self.assertEqual(manifest["logical_evaluations"], 360)
            traces = cast(
                dict[str, object],
                json.loads((study / "traces.json").read_text(encoding="utf-8")),
            )
            seed0 = [
                cast(dict[str, object], row)
                for row in cast(list[object], traces["campaigns"])
                if cast(dict[str, object], row).get("seed") == 0
            ]
            warmups = {json.dumps(row.get("warmup_parameters"), sort_keys=True) for row in seed0}
            self.assertEqual(len(warmups), 1)
            bo = next(row for row in seed0 if row.get("policy") == "bo_async")
            pairs = [
                (
                    cast(dict[str, object], step)["width_mm"],
                    cast(dict[str, object], step)["gap_mm"],
                )
                for step in cast(list[object], bo["steps"])
            ]
            self.assertEqual(
                pairs,
                [
                    (2.2, 0.625),
                    (2.2, 0.5),
                    (2.4, 0.75),
                    (2.0, 0.625),
                    (2.4, 0.5),
                    (2.1, 0.75),
                ],
            )
            acquisitions = [
                cast(dict[str, object], step).get("acquisition")
                for step in cast(list[object], bo["steps"])
            ]
            self.assertIsNone(acquisitions[0])
            self.assertAlmostEqual(
                float(cast(float, acquisitions[4])),
                -2.4288235526192774,
                places=9,
            )
            self.assertAlmostEqual(
                float(cast(float, acquisitions[5])),
                -2.5767904378013955,
                places=9,
            )
            report = write_replay_report(study, root / "report")
            text = (report / "report.md").read_text(encoding="utf-8")
            self.assertIn("OFFLINE REPLAY · MEASURED OPENEMS DATA", text)
            self.assertIn("reproduced the historical two-parameter", text)
            self.assertIn("not_reached", (report / "per_seed.csv").read_text(encoding="utf-8"))
            self.assertTrue((report / "measured-grid.png").stat().st_size > 1000)
            self.assertTrue((report / "best-vs-evaluations.png").stat().st_size > 1000)

    def _duplicate(self, root: Path) -> None:
        self.write_software_run(root / "runs" / "a", range(15))
        self.write_software_run(root / "runs" / "b", [0])

    def _missing_pair(self, root: Path) -> None:
        self.write_software_run(root / "runs" / "a", range(14))

    def _injected(self, root: Path) -> None:
        self.write_software_run(
            root / "runs" / "a",
            range(15),
            data_origin="INJECTED_SOFTWARE_TEST",
        )

    def _tamper_objective(self, root: Path) -> None:
        self.write_software_run(root / "runs" / "a", range(15), journal_delta=0.5)

    def _change_image(self, root: Path) -> None:
        self.write_software_run(root / "runs" / "a", range(8))
        self.write_software_run(root / "runs" / "b", range(8, 15), image_id="sha256:other")

    def write_software_run(
        self,
        run: Path,
        keys: range | list[int],
        *,
        scores: dict[int, float] | None = None,
        journal_delta: float = 0.0,
        image_id: str = "sha256:image",
        data_origin: str = "OPENEMS_PRELIMINARY",
    ) -> None:
        campaign = run / "campaign"
        campaign.mkdir(parents=True)
        (campaign / "config.json").write_text(json.dumps({
            "bo": {
                "chunk_size": 128,
                "fit_maxiter": 100,
                "mc_samples": 128,
                "torch_threads": 1,
            },
            "objective_definition": DEFINITION,
            "objective_name": "mean_field_enhancement",
        }), encoding="utf-8")
        source_hash = "a" * 64
        (run / "execution").mkdir()
        (run / "execution" / "identity.json").write_text(json.dumps({
            "baseline_sha256": "b" * 64,
            "cpus": 2,
            "data_origin": data_origin,
            "image_id": image_id,
            "memory": "4g",
            "source_manifest": {name: source_hash for name in SOURCE_FILES},
            "source_sha256": "c" * 64,
            "threads": 2,
        }), encoding="utf-8")
        lines: list[str] = []
        for position, key in enumerate(keys):
            width = 2.0 + (key // 3) * 0.1
            gap = 0.5 + (key % 3) * 0.125
            objective = (scores or {}).get(key, 1.0 + key / 10.0)
            request_id = f"req-{position:04d}"
            self._write_case(run, request_id, width, gap, objective)
            lines.append(json.dumps({
                "payload": {"request": {
                    "candidate_id": f"c{position:04d}",
                    "parameter_values": [width, gap],
                    "request_id": request_id,
                }},
                "seq": len(lines) + 1,
                "type": "reserved",
            }))
            lines.append(json.dumps({
                "payload": {
                    "kind": "accept",
                    "objective_value": objective + journal_delta,
                    "request_id": request_id,
                },
                "seq": len(lines) + 1,
                "type": "result",
            }))
        (campaign / "events.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
        self._freeze_evidence(run)

    def _freeze_evidence(self, run: Path) -> None:
        """INJECTED SOFTWARE FIXTURE: real evidence schema, no solver execution."""
        execution = run / "execution"
        identity = cast(dict[str, object], read_json(execution / "identity.json"))
        config = cast(dict[str, object], read_json(run / "campaign" / "config.json"))
        resources = {
            "threads_per_evaluation": 2, "cpu_budget": 2, "workers": 1,
            "memory": "4g", "timeout_seconds": 7200, "case_timeout_seconds": 7200,
            "reference_timeout_seconds": 1800, "silicon_timeout_seconds": 5400,
        }
        config["resources"] = resources
        write_json(run / "campaign" / "config.json", config)
        snapshot_evaluator_source(run / "source")
        manifest = source_manifest(run / "source", "evaluator")
        identity.update({
            "identity_version": 2, "backend": "docker", "execution_kind": "evaluator",
            "campaign_id": "software-fixture", "execution_id": "injected-execution",
            "config_digest": sha256_json(config), "source_manifest": manifest,
            "source_sha256": aggregate_source_digest(manifest), "omp_threads": 2,
            "cpu_budget": 2, "workers": 1, "case_timeout": 7200,
            "reference_timeout": 1800, "silicon_timeout": 5400,
        })
        evaluations = sorted(execution.glob("cases/*/attempt-*/evaluation"))
        baseline = cast(dict[str, object], read_json(evaluations[0] / "input.json"))
        geometry = cast(dict[str, object], baseline["geometry"])
        geometry.update(rail_width_mm=2.2, slot_gap_mm=0.625)
        identity["baseline_sha256"] = sha256_json(baseline)
        write_json(execution / "baseline.json", baseline)
        write_json(execution / "identity.json", identity)
        settings = {key: identity[key] for key in (
            "threads", "cpu_budget", "memory", "workers", "case_timeout",
            "reference_timeout", "silicon_timeout",
        )}
        requests: dict[str, object] = {}
        tasks: list[object] = []
        events = [json.loads(line) for line in (run / "campaign" / "events.jsonl")
                  .read_text().splitlines()]
        for evaluation in evaluations:
            directory = evaluation.parent
            request_id = directory.parent.name
            frozen = execution / "inputs" / f"{request_id}.json"
            write_json(frozen, read_json(evaluation / "input.json"))
            digest = sha256_file(frozen)
            request = next(event["payload"]["request"] for event in events
                           if event["type"] == "reserved"
                           and event["payload"]["request"]["request_id"] == request_id)
            request["resources"] = resources
            container = f"injected-{request_id}"
            common = {"container_id": container, "container_exit": 0,
                      "status": "completed", "log_status": "collected", "error": ""}
            write_json(directory / "attempt.json", common | {"backend": "docker"})
            write_json(directory / "daemon_terminal.json", common | {
                "execution_id": identity["execution_id"], "request_id": request_id,
                "attempt": directory.name,
            })
            write_json(directory / "dispatch.json", {
                "execution_id": identity["execution_id"], "campaign_id": identity["campaign_id"],
                "request_id": request_id, "attempt": directory.name, "container_id": container,
                "input_sha256": digest, "image_id": identity["image_id"], "started": True,
                "labels": execution_labels(identity, request_id, directory.name, digest),
            })
            requests[request_id] = {"request": request, "input_sha256": digest,
                                    "input_path": str(frozen), "phase": "told"}
            tasks.append({"id": request_id, "status": "completed", "attempts": [
                common | {"directory": str(directory), "backend": "docker"}]})
        write_json(execution / "bridge.json", {"requests": requests})
        write_json(execution / "state.json", {"settings": settings, "tasks": tasks})
        (run / "campaign" / "events.jsonl").write_text(
            "".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")

    def _write_case(
        self,
        run: Path,
        request_id: str,
        width: float,
        gap: float,
        objective: float,
    ) -> None:
        evaluation = run / "execution" / "cases" / request_id / "attempt-001" / "evaluation"
        for mode in ("reference", "silicon"):
            (evaluation / mode).mkdir(parents=True)
            (evaluation / mode / "E_slot.h5").write_bytes(b"field")
            (evaluation / mode / "solver.log").write_text(
                "openEMS 64bit -- version v0.0.35\n",
                encoding="utf-8",
            )
        (evaluation.parent / "daemon_terminal.json").write_text(
            json.dumps({"status": "exited", "exit_code": 0}),
            encoding="utf-8",
        )
        observed = {
            "excitation": {
                "center_frequency_hz": 37400000000,
                "cutoff_frequency_hz": 5000000000,
            },
            "geometry": {
                "height_mm": 1.5,
                "rail_width_mm": width,
                "slot_gap_mm": gap,
                "slot_length_mm": 20.0,
            },
            "material": {
                "silicon_conductivity_S_per_m": 0.0,
                "silicon_relative_permittivity": 11.7,
            },
            "numerics": {
                "max_timesteps": 60000,
                "mesh_step_mm": 0.125,
                "slot_mesh_step_mm": 0.0625,
                "threads": 2,
            },
            "sampling": {
                "x_edge_margin_mm": 0.125,
                "y_edge_margin_mm": 0.0625,
                "z_fraction_of_height": 0.5,
            },
            "schema_version": 1,
        }
        (evaluation / "input.json").write_text(json.dumps(observed), encoding="utf-8")
        result = {
            "cases": {
                mode: {
                    "logged_stopping_check_passed": True,
                    "solver_exit_code": 0,
                    "threads": 2,
                }
                for mode in ("reference", "silicon")
            },
            "evaluation_wall_seconds": 100.0,
            "input": observed,
            "metrics": {
                "ey_mean_enhancement": objective / 2.0,
                "field_cv": 0.2,
                "mean_field_enhancement": objective,
                "peak_over_reference_mean": objective * 2.0,
            },
            "objective": {
                "direction": "maximize",
                "name": "mean_field_enhancement",
                "units": "dimensionless",
                "value": objective,
            },
            "optimization_ready": False,
            "sampling": {
                "average_method": "area_weighted_trapezoidal",
                "x_limits_m": [0.0, 0.02],
                "y_limits_m": [-gap / 2000.0, gap / 2000.0],
                "z_m": 0.00075,
            },
            "schema_version": 1,
            "status": "completed_preliminary",
        }
        (evaluation / "result.json").write_text(json.dumps(result), encoding="utf-8")
        (evaluation / "metrics.json").write_text(
            json.dumps({"metrics": result["metrics"]}),
            encoding="utf-8",
        )

    @contextmanager
    def _workspace(self) -> Generator[Path]:
        with tempfile.TemporaryDirectory() as tmp:
            yield Path(tmp)


if __name__ == "__main__":
    unittest.main()
