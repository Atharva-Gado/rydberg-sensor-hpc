"""Two-parameter pilot checks. Fixture scores are injected; openEMS is not run."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Mapping
from io import StringIO
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

from adaptive.bo import select_qlognei
from adaptive.evaluator_bridge import freeze_input
from adaptive.state import ask, create_campaign, open_campaign, read_events, status, tell
from adaptive.trial_report import preview_trial, write_trial_report

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "configs" / "adaptive" / "mac_two_parameter_pilot.json"
BASELINE = ROOT / "configs" / "adaptive" / "mac_two_parameter_pilot_baseline.json"
DRAFT = ROOT / "configs" / "adaptive" / "mac_preliminary_draft.json"
IMAGE = "sha256:f12cefed2424eba22f157b68eb0891cd930bb419e6167aa1a313b84496da2d57"
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))


def _envelope(request: dict[str, object], value: float | None) -> dict[str, object]:
    return {
        "campaign_id": request["campaign_id"],
        "candidate_id": request["candidate_id"],
        "config_digest": request["config_digest"],
        "data_class": "OPENEMS_PRELIMINARY",
        "input_digest": request["input_digest"],
        "objective_definition": request["objective_definition"],
        "objective_name": request["objective_name"],
        "objective_value": value,
        "optimization_ready": False,
        "parameters": request["parameters"],
        "physically_validated": False,
        "request_id": request["request_id"],
        "schema_version": 1,
        "status": "completed" if value is not None else "failed",
        "timestamps": {"clock": "unknown", "completed": None, "started": None},
    }


def _pair(request: Mapping[str, object]) -> tuple[float, float]:
    parameters = cast(dict[str, object], request["parameters"])
    width = float(cast(float, parameters["rail_width_mm"]))
    gap = float(cast(float, parameters["slot_gap_mm"]))
    return (width, gap)


class _InjectedRuntime:
    """Software transport. It writes a result and never starts Octave."""

    executes_solver = False

    def __init__(self) -> None:
        self.containers: dict[str, dict[str, object]] = {}
        self.created: list[str] = []
        self.scored: list[tuple[float, float]] = []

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
        item = self.containers[container_id]
        item["running"] = True
        item["status"] = "running"

    def inspect_container(self, container_id: str) -> dict[str, object]:
        item = self.containers[container_id]
        if item.get("running") is True and item.get("exit_code") is None:
            item["running"] = False
            item["status"] = "exited"
            item["exit_code"] = 0
            self.scored.append(_write_injected(item))
        return {
            "exit_code": item.get("exit_code"),
            "finished_at": None,
            "running": item.get("running") is True,
            "started_at": None,
            "status": item.get("status"),
        }

    def container_logs(self, container_id: str) -> str:
        del container_id
        return "INJECTED software fixture\nsolver_ran=false\n"

    def stop(self, container_id: str) -> str:
        item = self.containers[container_id]
        item["running"] = False
        item["status"] = "exited"
        item["exit_code"] = 137
        return "stopped"

    def remove(self, container_id: str) -> str:
        del container_id
        return "removed"

    def find_containers(self, name: str, labels: Mapping[str, str]) -> list[dict[str, object]]:
        del name, labels
        return []


def _work_mount(argv: list[str]) -> Path:
    for index, item in enumerate(argv):
        if item == "-v" and index + 1 < len(argv) and argv[index + 1].endswith(":/work"):
            return Path(argv[index + 1][: -len(":/work")])
    raise AssertionError("container argv has no /work mount")


def _write_injected(item: dict[str, object]) -> tuple[float, float]:
    argv = [str(part) for part in cast(list[object], item["argv"])]
    work = _work_mount(argv)
    frozen_path = work.parents[2] / "inputs" / f"{work.parent.name}.json"
    frozen = cast(dict[str, object], json.loads(frozen_path.read_text(encoding="utf-8")))
    geometry = cast(dict[str, object], frozen["geometry"])
    width = float(cast(float, geometry["rail_width_mm"]))
    gap = float(cast(float, geometry["slot_gap_mm"]))
    output = work / "evaluation"
    output.mkdir(parents=True)
    threads = 2
    for mode in ("reference", "silicon"):
        case = output / mode
        case.mkdir()
        (case / "E_slot.h5").write_bytes(b"INJECTED software field\n")
        (case / "solver.log").write_text("INJECTED\n", encoding="utf-8")
    value = width + (3.0 * gap)
    metrics = {
        "ey_mean_enhancement": value / 2.0,
        "field_cv": 0.2,
        "mean_field_enhancement": value,
        "peak_over_reference_mean": value * 2.0,
    }
    (output / "metrics.json").write_text(json.dumps({"metrics": metrics}), encoding="utf-8")
    (output / "result.json").write_text(json.dumps({
        "cases": {
            mode: {"logged_stopping_check_passed": True, "solver_exit_code": 0, "threads": threads}
            for mode in ("reference", "silicon")
        },
        "input": frozen,
        "label": "INJECTED_SOFTWARE_TEST",
        "metrics": metrics,
        "objective": {
            "direction": "maximize",
            "name": "mean_field_enhancement",
            "units": "dimensionless",
            "value": value,
        },
        "optimization_ready": False,
        "sampling": {
            "average_method": "area_weighted_trapezoidal",
            "x_limits_m": [0.0, 0.02],
            "y_limits_m": [-gap / 2000.0, gap / 2000.0],
            "z_m": 0.00075,
        },
        "schema_version": 1,
        "solver_ran": False,
        "status": "completed_preliminary",
    }), encoding="utf-8")
    return (width, gap)


def _invoke(argv: list[str], factory: Any) -> tuple[int, str, str]:
    import adaptive_search

    stdout = StringIO()
    stderr = StringIO()
    with patch("adaptive.docker_gateway.real_runtime", factory):
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = adaptive_search.main(argv)
    return code, stdout.getvalue(), stderr.getvalue()


class TwoParameterPilotTests(unittest.TestCase):
    def test_prepare_accepts_fifteen_distinct_geometries(self) -> None:
        document = cast(dict[str, object], json.loads(CONFIG.read_text(encoding="utf-8")))
        preview = preview_trial(document)
        candidates = cast(list[object], preview["candidates"])
        self.assertEqual(len(candidates), 15)
        pairs: set[tuple[float, float]] = set()
        digests: dict[tuple[float, float], str] = {}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for index, item in enumerate(candidates):
                candidate = cast(dict[str, object], item)
                parameters = cast(dict[str, float], candidate["parameters"])
                pair = (parameters["rail_width_mm"], parameters["slot_gap_mm"])
                self.assertNotIn(pair, pairs)
                pairs.add(pair)
                frozen = freeze_input(
                    cast(dict[str, object], json.loads(BASELINE.read_text(encoding="utf-8"))),
                    parameters,
                    2,
                )
                geometry = cast(dict[str, object], frozen["geometry"])
                self.assertEqual(geometry["rail_width_mm"], pair[0])
                self.assertEqual(geometry["slot_gap_mm"], pair[1])
                self.assertEqual(geometry["height_mm"], 1.5)
                self.assertEqual(geometry["slot_length_mm"], 20.0)
                path = root / f"input-{index}.json"
                path.write_text(json.dumps(frozen), encoding="utf-8")
                digests[pair] = hashlib.sha256(path.read_bytes()).hexdigest()
                prepared = root / f"prepared-{index}"
                completed = subprocess.run(
                    [
                        sys.executable,
                        str(ROOT / "scripts" / "prepare_slot.py"),
                        str(path),
                        str(prepared),
                    ],
                    check=False,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(completed.returncode, 0, completed.stderr)
                self.assertIn("No model generated and no solver launched.", completed.stdout)
                written = cast(dict[str, object], json.loads((prepared / "input.json").read_text()))
                written_geometry = cast(dict[str, object], written["geometry"])
                self.assertEqual(written_geometry["rail_width_mm"], pair[0])
                self.assertEqual(written_geometry["slot_gap_mm"], pair[1])
                self.assertTrue((prepared / "params.m").is_file())
        self.assertEqual(len(pairs), 15)
        same_width = [pair for pair in pairs if pair[0] == 2.0]
        self.assertEqual(len(same_width), 3)
        self.assertEqual(len({digests[pair] for pair in same_width}), 3)

    def test_qlognei_receives_two_dimensional_observations_and_skips_failures(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            document = cast(dict[str, object], json.loads(CONFIG.read_text(encoding="utf-8")))
            document["baseline_config"] = str(BASELINE)
            campaign = create_campaign(document, Path(tmp) / "campaign")
            seen: list[tuple[float, float]] = []
            trained: list[list[list[float]]] = []
            real = select_qlognei

            def capture(**kwargs: Any) -> Any:
                rows = cast(list[list[float]], kwargs["train_x"])
                trained.append(rows)
                return real(**kwargs)

            for index in range(4):
                request = ask(campaign, 1)[0]
                self.assertEqual(request["selection_reason"], "shared_warmup")
                self.assertEqual(len(_pair(request)), 2)
                seen.append(_pair(request))
                told = tell(campaign, _envelope(request, 1.0 + (index / 10.0)))
                self.assertEqual(told["kind"], "accept")
            with patch("adaptive.bo.select_qlognei", capture):
                chosen = ask(campaign, 1)[0]
                self.assertEqual(chosen["selection_reason"], "qlognei")
                self.assertNotIn(_pair(chosen), seen)
                self.assertEqual(tell(campaign, _envelope(chosen, None))["kind"], "failure")
                again = ask(campaign, 1)[0]
            self.assertEqual(len(trained), 2)
            for rows in trained:
                self.assertEqual(len(rows), 4)
                self.assertTrue(all(len(row) == 2 for row in rows))
                self.assertNotIn(list(_pair(chosen)), rows)
            self.assertEqual(again["selection_reason"], "qlognei")
            self.assertNotIn(_pair(again), [*seen, _pair(chosen)])
            observations: list[dict[str, object]] = []
            for event in read_events(campaign.root):
                if event.get("type") != "result":
                    continue
                payload = event.get("payload")
                if not isinstance(payload, dict):
                    continue
                body = cast(dict[str, object], payload)
                if body.get("kind") == "accept":
                    observations.append(event)
            self.assertEqual(len(observations), 4)

    def test_controller_fixture_keeps_both_axes_and_stays_injected(self) -> None:
        runtime = _InjectedRuntime()
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "fixture"
            previous = Path.cwd()
            os.chdir(ROOT)
            try:
                code, stdout, stderr = _invoke([
                    "integration-run", "--backend", "docker",
                    "--config", str(CONFIG), "--out", str(out),
                ], lambda: runtime)
            finally:
                os.chdir(previous)
            self.assertEqual(code, 0, stderr)
            self.assertIn('"solver_ran": false', stdout)
            self.assertIn("INJECTED_SOFTWARE_TEST", stdout)
            self.assertFalse(str(out).startswith(str(ROOT / "runs")))
            viewed = status(open_campaign(out / "campaign"))
            self.assertEqual(viewed["accepted"], 6)
            self.assertEqual(len({pair for pair in runtime.scored}), 6)
            widths = {pair[0] for pair in runtime.scored}
            self.assertGreater(len(widths), 1)
            reserved = [
                cast(dict[str, object], cast(dict[str, object], event["payload"])["request"])
                for event in read_events(out / "campaign")
                if event.get("type") == "reserved"
            ]
            self.assertEqual(reserved[4]["selection_reason"], "qlognei")
            metadata = cast(dict[str, object], reserved[4]["selection_metadata"])
            self.assertEqual(metadata["observations"], 4)
            report = Path(tmp) / "report"
            write_trial_report(out / "campaign", out / "execution", report)
            text = (report / "evaluations.csv").read_text(encoding="utf-8")
            self.assertIn("rail_width_mm,slot_gap_mm", text)
            self.assertIn("qlognei", text)
            self.assertIn("area_weighted_trapezoidal", text)
            markdown = (report / "report.md").read_text(encoding="utf-8")
            self.assertIn("slot sampling plane", markdown)
            self.assertIn("matched reference", markdown)
            self.assertIn("does not state", markdown)
            self.assertGreater((report / "progress.png").stat().st_size, 1000)
            summary = cast(dict[str, object], json.loads((report / "summary.json").read_text()))
            self.assertTrue(summary["qlognei_evaluation_accepted"])
            self.assertIn("slot_gap_mm", cast(dict[str, object], summary["best_parameters"]))

    def test_dry_run_lists_the_pool_and_creates_nothing(self) -> None:
        calls: list[int] = []
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "run"
            previous = Path.cwd()
            os.chdir(ROOT)
            try:
                code, stdout, stderr = _invoke([
                    "integration-run", "--backend", "docker", "--dry-run",
                    "--config", str(CONFIG), "--out", str(out),
                    "--max-wall-seconds", "28800",
                    "--max-failed-evaluations", "1",
                ], lambda: calls.append(1))
            finally:
                os.chdir(previous)
            self.assertEqual(code, 0, stderr)
            self.assertEqual(calls, [])
            self.assertFalse(out.exists())
            plan = cast(dict[str, object], json.loads(stdout))
            trial = cast(dict[str, object], plan["trial"])
            self.assertEqual(plan["image_id"], IMAGE)
            self.assertEqual(trial["budget"], 6)
            self.assertEqual(trial["warmup_count"], 4)
            candidates = cast(list[object], trial["candidates"])
            self.assertEqual(len(candidates), 15)
            pairs: set[tuple[float, float]] = set()
            for item in candidates:
                parameters = cast(dict[str, float], cast(dict[str, object], item)["parameters"])
                pairs.add((parameters["rail_width_mm"], parameters["slot_gap_mm"]))
            self.assertEqual(pairs, {
                (width, gap)
                for width in (2.0, 2.1, 2.2, 2.3, 2.4)
                for gap in (0.5, 0.625, 0.75)
            })
            warmup = cast(list[object], trial["warmup_parameters"])
            self.assertEqual(len(warmup), 4)
            self.assertTrue(all("slot_gap_mm" in cast(dict[str, object], item) for item in warmup))
            frozen = cast(dict[str, object], trial["frozen_input"])
            numerics = cast(dict[str, object], frozen["numerics"])
            geometry = cast(dict[str, object], frozen["geometry"])
            self.assertEqual(numerics["max_timesteps"], 60000)
            self.assertEqual(geometry["height_mm"], 1.5)
            self.assertEqual(geometry["slot_length_mm"], 20.0)
            first = cast(dict[str, object], candidates[0])
            self.assertEqual(first["parameters"], first["frozen_geometry"])
            draft = cast(dict[str, object], json.loads(DRAFT.read_text(encoding="utf-8")))
            self.assertFalse(draft["approved"])
            self.assertFalse(draft["allow_preliminary_optimization"])
            self.assertFalse(draft["search_started"])


if __name__ == "__main__":
    unittest.main()
