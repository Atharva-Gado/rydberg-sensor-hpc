"""Measured nine-point table and offline policy replay."""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import cast
from unittest.mock import patch

from adaptive.errors import CampaignError
from adaptive.measured_study import (
    REPLAY_ORIGIN,
    SOURCE_FILES,
    build_measured_dataset,
    canonical_width,
    replay_measured_benchmark,
    write_replay_report,
)
from adaptive.policies import Decision, SelectionView
from adaptive.state import choose

ROOT = Path(__file__).resolve().parents[1]
DEFINITION = (
    "Maximize mean_field_enhancement from matched reference and silicon evaluations. "
    "This is a bounded preliminary integration trial, not physical validation."
)
HISTORICAL = {
    0: 3.8667816305725355,
    2: 3.1349078587162977,
    4: 3.2887282455237634,
    6: 4.096183672328991,
    7: 4.594025496939137,
    8: 5.138510846156512,
}


class MeasuredGridTests(unittest.TestCase):
    def test_two_runs_make_one_nine_point_table(self) -> None:
        with self._workspace() as root:
            self._write_run(root / "run-a", range(5))
            self._write_run(root / "run-b", range(5, 9))
            before = self._digest(root / "run-a" / "campaign" / "events.jsonl")
            out = build_measured_dataset(
                [root / "run-a", root / "run-b"],
                root / "dataset",
                repo_root=root,
            )
            self.assertEqual(before, self._digest(root / "run-a" / "campaign" / "events.jsonl"))
            self.assertEqual(
                {path.name for path in out.iterdir()},
                {"dataset.json", "observations.csv"},
            )
            document = cast(dict[str, object], json.loads((out / "dataset.json").read_text()))
            rows = cast(list[object], document["observations"])
            self.assertEqual(len(rows), 9)
            self.assertIn("Not validated physical ground truth", str(document["statement"]))
            self.assertIn("run-a", (out / "observations.csv").read_text(encoding="utf-8"))

    def test_dataset_rejects_inconsistent_or_incomplete_measurements(self) -> None:
        cases = (
            ("duplicate", self._duplicate),
            ("journal objective", self._tamper_objective),
            ("objective name", self._wrong_objective),
            ("input fidelity", self._change_mesh),
            ("image_id differs", self._change_image),
            ("source_manifest differs", self._change_source),
            ("threads differ", self._change_threads),
            ("solver log", self._drop_log),
            ("data_origin", self._injected),
            ("missing rail width", self._missing_width),
            ("outside the nine-point grid", self._extra_width),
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
                        )
                    self.assertFalse((root / "dataset").exists())

    def test_replay_hides_future_labels_and_reproduces_seed_zero(self) -> None:
        with self._workspace() as root:
            scores = {index: HISTORICAL.get(index, 1.0 + index / 100) for index in range(9)}
            self._write_run(root / "runs" / "all", range(9), scores=scores)
            dataset = build_measured_dataset(
                [root / "runs" / "all"],
                root / "dataset",
                repo_root=root,
            )
            seen: list[tuple[tuple[float, ...], tuple[float, ...], float | None]] = []
            real_choose = choose

            def spy(view: SelectionView) -> Decision | None:
                values = tuple(item.value for item in view.observations)
                widths = tuple(item.parameters[0] for item in view.observations)
                decision = real_choose(view)
                chosen = None if decision is None else decision.parameters[0]
                seen.append((values, widths, chosen))
                return decision

            with patch("adaptive.state.choose", side_effect=spy), patch(
                "adaptive.docker_gateway.real_runtime",
                side_effect=AssertionError("docker started"),
            ):
                study = replay_measured_benchmark(dataset / "dataset.json", root / "study")
            self.assertTrue(seen)
            previous: tuple[float, ...] = ()
            for values, widths, chosen in seen:
                if len(values) == 0:
                    previous = ()
                    self.assertEqual(widths, ())
                else:
                    self.assertEqual(values[:-1], previous)
                    self.assertEqual(len(widths), len(values))
                if chosen is not None:
                    self.assertNotIn(chosen, widths)
                previous = values
            manifest = cast(
                dict[str, object],
                json.loads((study / "manifest.json").read_text(encoding="utf-8")),
            )
            self.assertEqual(manifest["label"], REPLAY_ORIGIN)
            self.assertFalse(manifest["solver_ran"])
            self.assertEqual(manifest["real_solver_calls"], 0)
            self.assertEqual(manifest["logical_evaluations"], 90)
            report = write_replay_report(study, root / "report")
            text = (report / "report.md").read_text(encoding="utf-8")
            self.assertIn("OFFLINE REPLAY · MEASURED OPENEMS DATA", text)
            self.assertIn("reproduced the historical six-point order", text)
            self.assertTrue((report / "best-vs-evaluations.png").stat().st_size > 1000)
            self.assertTrue((report / "regret-vs-evaluations.png").stat().st_size > 1000)

    def test_report_keeps_not_reached_censored(self) -> None:
        with self._workspace() as root:
            scores = {index: 1.0 for index in range(9)}
            scores[8] = 10.0
            self._write_run(root / "runs" / "all", range(9), scores=scores)
            dataset = build_measured_dataset(
                [root / "runs" / "all"],
                root / "dataset",
                repo_root=root,
            )
            document = cast(dict[str, object], json.loads((dataset / "dataset.json").read_text()))
            study = root / "study"
            study.mkdir()
            (study / "dataset.json").write_text(
                json.dumps(document),
                encoding="utf-8",
            )
            campaigns: list[dict[str, object]] = []
            for policy in ("bo_async", "sobol_fixed", "random_fixed"):
                campaigns.append({
                    "policy": policy,
                    "pool_digest": "pool",
                    "seed": 0,
                    "steps": [
                        {
                            "acquisition": None,
                            "duration_seconds": 1.0,
                            "objective": 1.0,
                            "selection_reason": "shared_warmup",
                            "width_mm": canonical_width(index),
                        }
                        for index in range(6)
                    ],
                    "warmup_widths_mm": [canonical_width(index) for index in range(4)],
                })
            (study / "traces.json").write_text(json.dumps({
                "campaigns": campaigns,
                "dataset_digest": document["dataset_digest"],
                "logical_evaluations": 18,
                "real_solver_calls": 0,
            }), encoding="utf-8")
            before = self._digest(dataset / "dataset.json")
            report = write_replay_report(study, root / "report")
            self.assertEqual(before, self._digest(dataset / "dataset.json"))
            per_seed = (report / "per_seed.csv").read_text(encoding="utf-8")
            self.assertIn("not_reached", per_seed)
            self.assertNotIn(",6,", per_seed)
            text = (report / "report.md").read_text(encoding="utf-8")
            self.assertIn(REPLAY_ORIGIN, text)
            self.assertIn("censored", text)
            self.assertIn("This replay replay_host_cpu_seconds: unknown/not_available", text)

    def _duplicate(self, root: Path) -> None:
        self._write_run(root / "runs" / "a", range(9))
        self._write_run(root / "runs" / "b", [0])

    def _tamper_objective(self, root: Path) -> None:
        self._write_run(root / "runs" / "a", range(9), journal_delta=0.5)

    def _wrong_objective(self, root: Path) -> None:
        self._write_run(root / "runs" / "a", range(9), objective_name="other")

    def _change_mesh(self, root: Path) -> None:
        self._write_run(root / "runs" / "a", range(9), mesh_on=0)

    def _change_image(self, root: Path) -> None:
        self._write_run(root / "runs" / "a", range(5))
        self._write_run(root / "runs" / "b", range(5, 9), image_id="sha256:other")

    def _change_source(self, root: Path) -> None:
        self._write_run(root / "runs" / "a", range(5))
        self._write_run(root / "runs" / "b", range(5, 9), source_hash="f" * 64)

    def _change_threads(self, root: Path) -> None:
        self._write_run(root / "runs" / "a", range(9), case_threads=4)

    def _drop_log(self, root: Path) -> None:
        self._write_run(root / "runs" / "a", range(9), drop_log=True)

    def _injected(self, root: Path) -> None:
        self._write_run(root / "runs" / "a", range(9), data_origin="INJECTED_SOFTWARE_TEST")

    def _missing_width(self, root: Path) -> None:
        self._write_run(root / "runs" / "a", range(8))

    def _extra_width(self, root: Path) -> None:
        self._write_run(root / "runs" / "a", range(9), extra_width=2.3)

    def _write_run(
        self,
        run: Path,
        indices: range | list[int],
        *,
        scores: dict[int, float] | None = None,
        journal_delta: float = 0.0,
        objective_name: str = "mean_field_enhancement",
        mesh_on: int | None = None,
        image_id: str = "sha256:image",
        source_hash: str = "a" * 64,
        case_threads: int = 2,
        drop_log: bool = False,
        data_origin: str = "OPENEMS_PRELIMINARY",
        extra_width: float | None = None,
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
        manifest = {name: source_hash for name in SOURCE_FILES}
        (run / "execution").mkdir()
        (run / "execution" / "identity.json").write_text(json.dumps({
            "baseline_sha256": "b" * 64,
            "cpus": 2,
            "data_origin": data_origin,
            "image_id": image_id,
            "memory": "4g",
            "source_manifest": manifest,
            "source_sha256": "c" * 64,
            "threads": 2,
        }), encoding="utf-8")
        lines: list[str] = []
        chosen = list(indices)
        if extra_width is not None:
            chosen.append(-1)
        for position, index in enumerate(chosen):
            if index < 0:
                if extra_width is None:
                    raise AssertionError("extra width was not provided")
                width = extra_width
            else:
                width = canonical_width(index)
            objective = 1.5 if index < 0 else (scores or {}).get(index, 1.0 + index)
            request_id = f"req-{position:04d}"
            self._write_case(
                run,
                request_id,
                width,
                objective,
                objective_name=objective_name,
                mesh=mesh_on == index,
                case_threads=case_threads,
                drop_log=drop_log and position == 0,
            )
            lines.append(json.dumps({
                "payload": {"request": {
                    "candidate_id": f"c{position:04d}",
                    "parameter_values": [width],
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

    def _write_case(
        self,
        run: Path,
        request_id: str,
        width: float,
        objective: float,
        *,
        objective_name: str,
        mesh: bool,
        case_threads: int,
        drop_log: bool,
    ) -> None:
        evaluation = run / "execution" / "cases" / request_id / "attempt-001" / "evaluation"
        for mode in ("reference", "silicon"):
            (evaluation / mode).mkdir(parents=True)
            (evaluation / mode / "E_slot.h5").write_bytes(b"field")
            if not drop_log:
                (evaluation / mode / "solver.log").write_text(
                    "openEMS 64bit -- version v0.0.35\n",
                    encoding="utf-8",
                )
        observed = {
            "excitation": {"center_frequency_hz": 1, "cutoff_frequency_hz": 1},
            "geometry": {
                "height_mm": 1.5,
                "rail_width_mm": width,
                "slot_gap_mm": 0.5,
                "slot_length_mm": 20.0,
            },
            "material": {"silicon_relative_permittivity": 11.7},
            "numerics": {"max_timesteps": 30000 if mesh else 60000, "threads": 2},
            "sampling": {"z_fraction_of_height": 0.5},
            "schema_version": 1,
        }
        (evaluation / "input.json").write_text(json.dumps(observed), encoding="utf-8")
        result = {
            "cases": {
                mode: {
                    "logged_stopping_check_passed": True,
                    "solver_exit_code": 0,
                    "threads": case_threads,
                }
                for mode in ("reference", "silicon")
            },
            "evaluation_wall_seconds": 100.0,
            "input": observed,
            "metrics": {"field_cv": 0.2, "mean_field_enhancement": objective},
            "objective": {
                "direction": "maximize",
                "name": objective_name,
                "units": "dimensionless",
                "value": objective,
            },
            "optimization_ready": False,
            "schema_version": 1,
            "status": "completed_preliminary",
        }
        encoded = json.dumps(result)
        (evaluation / "result.json").write_text(encoded, encoding="utf-8")
        (evaluation / "metrics.json").write_text(
            json.dumps({"metrics": result["metrics"]}),
            encoding="utf-8",
        )

    @contextmanager
    def _workspace(self) -> Generator[Path]:
        with tempfile.TemporaryDirectory() as tmp:
            yield Path(tmp)

    def _digest(self, path: Path) -> str:
        return hashlib.sha256(path.read_bytes()).hexdigest()


if __name__ == "__main__":
    unittest.main()
