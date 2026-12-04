"""Public handoff interfaces; all execution tests use software transport only."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from typing import cast
from unittest.mock import patch

from scripts import adaptive_search
from tests import test_docker_executor as fixtures

from adaptive.docker_gateway import DockerGateway
from adaptive.errors import CampaignError
from adaptive.evaluator_bridge import tell_envelope
from adaptive.measured_study import (
    HISTORICAL_SEED0_ACQUISITIONS_2D,
    HISTORICAL_SEED0_PAIRS_2D,
    load_dataset,
    write_replay_report,
)
from adaptive.scheduler_loop import AdaptiveSession
from adaptive.serialize import write_json
from adaptive.state import open_campaign, tell

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "results/adaptive-measured-grid/20261125T074507-2d-remaining7/dataset.json"


class HandoffTests(unittest.TestCase):
    def invoke(self, arguments: list[str]) -> tuple[int, str, str]:
        output, error = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
            try:
                code = adaptive_search.main(arguments)
            except SystemExit as exc:
                code = int(str(exc.code))
        return code, output.getvalue(), error.getvalue()

    def test_reproduce_dry_run_and_existing_output_are_side_effect_free(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "not-created"
            with (
                patch(
                    "adaptive.measured_study.replay_measured_benchmark",
                    side_effect=AssertionError("GP fit"),
                ),
                patch("adaptive.docker_gateway.real_runtime", side_effect=AssertionError("Docker")),
            ):
                code, output, error = self.invoke(["reproduce", "--out", str(out), "--dry-run"])
                self.assertEqual(code, 0, error)
                self.assertIn('"solver_calls": 0', output)
                self.assertFalse(out.exists())
                out.mkdir()
                marker = out / "keep"
                marker.write_text("unchanged")
                code, _, _ = self.invoke(["reproduce", "--out", str(out)])
                self.assertNotEqual(code, 0)
                self.assertEqual(marker.read_text(), "unchanged")

    def study_fixture(self, root: Path) -> Path:
        """Stored software report fixture: no optimizer or runtime is executed."""
        study = root / "study"
        study.mkdir()
        data = load_dataset(DATASET)
        write_json(study / "dataset.json", data)
        observations = cast(list[dict[str, object]], data["observations"])
        answers = {(x["width_mm"], x["gap_mm"]): x["objective"] for x in observations}
        campaigns: list[dict[str, object]] = []
        for policy in ("bo_async", "sobol_fixed", "random_fixed"):
            steps = [
                {
                    "width_mm": w,
                    "gap_mm": g,
                    "objective": answers[(w, g)],
                    "acquisition": acquisition,
                    "duration_seconds": 100,
                    "selection_reason": "software fixture",
                }
                for (w, g), acquisition in zip(
                    HISTORICAL_SEED0_PAIRS_2D, HISTORICAL_SEED0_ACQUISITIONS_2D, strict=True
                )
            ]
            campaigns.append(
                {
                    "policy": policy,
                    "seed": 0,
                    "complete": True,
                    "steps": steps,
                    "warmup_parameters": [
                        {"width_mm": w, "gap_mm": g} for w, g in HISTORICAL_SEED0_PAIRS_2D[:4]
                    ],
                }
            )
        write_json(
            study / "traces.json",
            {
                "dataset_digest": data["dataset_digest"],
                "campaigns": campaigns,
                "logical_evaluations": 18,
                "complete_campaigns": 3,
                "incomplete_campaigns": 0,
                "real_solver_calls": 0,
            },
        )
        write_json(study / "manifest.json", {"replay_host_cpu_seconds": 1.25})
        return study

    def test_report_metadata_binding_missing_facts_and_shared_sections(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            study = self.study_fixture(root)
            report = write_replay_report(study, root / "missing")
            text = (report / "report.md").read_text()
            for expected in (
                "Main comparison",
                "Warmup and first attainment",
                "ROI",
                "unknown/not_available",
                "physically_validated=false",
                "1.25",
            ):
                self.assertIn(expected, text)
            metadata = root / "metadata.json"
            write_json(metadata, {"schema_version": 1, "dataset_digest": "wrong", "collection": {}})
            with self.assertRaisesRegex(CampaignError, "dataset_digest"):
                write_replay_report(study, root / "bad", collection_metadata=metadata)
            self.assertFalse((root / "bad").exists())
            data = load_dataset(DATASET)
            write_json(
                metadata,
                {
                    "schema_version": 1,
                    "dataset_digest": data["dataset_digest"],
                    "collection": {"accepted": 15},
                    "old_replay_cpu_seconds": 99999,
                },
            )
            report = write_replay_report(study, root / "valid", collection_metadata=metadata)
            text = (report / "report.md").read_text()
            self.assertIn("accepted: 15", text)
            self.assertIn("new_collection_makespan_seconds: unknown/not_available", text)
            self.assertNotIn("99999", text)
            with self.assertRaises(FileExistsError):
                write_replay_report(study, report)

    def test_run_alias_conflicts_are_rejected_before_runtime_or_writes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "absent"
            with patch(
                "scripts.adaptive_search._docker_runtime", side_effect=AssertionError("runtime")
            ):
                for command in (
                    "integration-status",
                    "integration-resume",
                    "integration-cancel",
                    "integration-report",
                ):
                    extra = (
                        ["--backend", "docker"]
                        if command in {"integration-resume", "integration-cancel"}
                        else []
                    )
                    if command == "integration-report":
                        extra += ["--out", str(root / "report")]
                    for paths in (
                        ["--run", str(root), "--campaign", str(root / "campaign")],
                        ["--campaign", str(root / "campaign")],
                    ):
                        code, _, error = self.invoke([command, *extra, *paths])
                        self.assertEqual(code, 2)
                        self.assertIn("nothing was changed", error)
            self.assertFalse(root.exists())

    def test_status_score_comes_only_from_accepted_journal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            session = fixtures.fixture_session(root, fixtures.FakeRuntime())
            request = session.reserve_without_queue(1)[0]
            parsed: dict[str, object] = {
                "kind": "success",
                "objective_value": 1.25,
                "status": "completed",
                "reason": "software fixture",
            }
            envelope = tell_envelope(
                request,
                parsed,
                timestamps={"clock": "unknown", "completed": None, "started": None},
                attempt_id="software",
                data_origin="INJECTED_DOCKER",
            )
            tell(open_campaign(root / "campaign"), envelope)
            session.close()
            write_json(
                root / "execution/cases/stale/evaluation/result.json", {"objective_value": 999}
            )
            a, output, error = self.invoke(["integration-status", "--run", str(root)])
            b, legacy, _ = self.invoke(
                [
                    "integration-status",
                    "--campaign",
                    str(root / "campaign"),
                    "--execution",
                    str(root / "execution"),
                ]
            )
            self.assertEqual((a, b), (0, 0), error)
            self.assertEqual(json.loads(output)["search"], json.loads(legacy)["search"])
            self.assertEqual(json.loads(output)["search"]["best_objective"], 1.25)
            self.assertEqual(json.loads(output)["search"]["accepted"], 1)

    def test_cancel_and_trial_report_accept_the_run_alias(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            runtime = fixtures.FakeRuntime()
            session = fixtures.fixture_session(root, runtime)
            session.sync(session.controller)
            session.controller.launch(session.controller.state["tasks"][0], 0, session.starter)
            session.close()
            with patch("scripts.adaptive_search._docker_runtime", return_value=runtime):
                code, output, error = self.invoke(
                    ["integration-cancel", "--backend", "docker", "--run", str(root)]
                )
            self.assertEqual(code, 0, error)
            self.assertTrue(json.loads(output)["cancelled"])
            self.assertTrue(json.loads(output)["cleanup_complete"])
            self.assertEqual(runtime.created, ["c1"])
            code, _, error = self.invoke(
                ["integration-report", "--run", str(root), "--out", str(root / "report")]
            )
            self.assertEqual(code, 0, error)
            self.assertTrue((root / "report/report.md").is_file())

    def config_fixture(self, root: Path, image: str) -> Path:
        data = json.loads((ROOT / "configs/adaptive/docker_handoff.example.json").read_text())
        data["baseline_config"] = str(
            ROOT / "configs/adaptive/mac_two_parameter_pilot_baseline.json"
        )
        data["environment_profile"]["docker_image"] = image
        path = root / "config.json"
        write_json(path, data)
        return path

    def test_configured_image_dry_run_freeze_argv_and_resume(self) -> None:
        pin = "sha256:" + "b" * 64
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = self.config_fixture(root, pin)
            out = root / "run"
            with patch(
                "scripts.adaptive_search._docker_runtime", side_effect=AssertionError("runtime")
            ):
                code, output, error = self.invoke(
                    [
                        "integration-run",
                        "--backend",
                        "docker",
                        "--config",
                        str(config),
                        "--out",
                        str(out),
                        "--dry-run",
                    ]
                )
            self.assertEqual(code, 0, error)
            self.assertIn(pin, output)
            self.assertFalse(out.exists())
            runtime = fixtures.FakeRuntime()

            def start(session: AdaptiveSession) -> int:
                if not isinstance(session.gateway, DockerGateway):
                    raise AssertionError("not Docker")
                self.assertEqual(session.gateway.image_id, pin)
                session.sync(session.controller)
                session.controller.launch(session.controller.state["tasks"][0], 0, session.starter)
                session.close()
                return 0

            with (
                patch("scripts.adaptive_search._docker_runtime", return_value=runtime),
                patch("scripts.adaptive_search._drive", side_effect=start),
            ):
                code, _, error = self.invoke(
                    [
                        "integration-run",
                        "--backend",
                        "docker",
                        "--config",
                        str(config),
                        "--out",
                        str(out),
                    ]
                )
            self.assertEqual(code, 0, error)
            identity_before = (out / "execution/identity.json").read_bytes()
            self.assertIn(pin, cast(list[str], runtime.containers["c1"]["argv"]))

            def resume(session: AdaptiveSession) -> int:
                if not isinstance(session.gateway, DockerGateway):
                    raise AssertionError("not Docker")
                self.assertEqual(session.gateway.image_id, pin)
                session.close()
                return 0

            with (
                patch("scripts.adaptive_search._docker_runtime", return_value=runtime),
                patch("scripts.adaptive_search._drive", side_effect=resume),
                patch("adaptive.scheduler_loop.PINNED_OPENEMS_IMAGE", "sha256:" + "c" * 64),
            ):
                code, _, error = self.invoke(
                    ["integration-resume", "--backend", "docker", "--run", str(out)]
                )
            self.assertEqual(code, 0, error)
            self.assertEqual(identity_before, (out / "execution/identity.json").read_bytes())
            self.assertEqual(runtime.created, ["c1"])

    def test_doctor_and_config_use_one_immutable_image_without_execution(self) -> None:
        pin = "sha256:" + "b" * 64

        class InspectOnly:
            def __init__(self) -> None:
                self.requested: list[str] = []

            def image(self, image: str) -> dict[str, object]:
                self.requested.append(image)
                return {"Id": image, "Os": "linux", "Architecture": "amd64"}

            def engine_resources(self) -> dict[str, object]:
                return {"cpus": 8, "memory_bytes": 8 * 1024**3}

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = self.config_fixture(root, pin)
            runtime = InspectOnly()
            with patch("scripts.adaptive_search._docker_runtime", return_value=runtime):
                code, output, error = self.invoke(
                    ["integration-doctor", "--backend", "docker", "--config", str(config)]
                )
            self.assertEqual(code, 0, error)
            self.assertEqual(runtime.requested, [pin])
            self.assertFalse(json.loads(output)["solver_started"])
            self.assertEqual(json.loads(output)["requirements"]["total_cpus"], 2)
            for image in ("latest", "rydberg-openems:arm64", "sha256:short"):
                write_json(
                    config,
                    {
                        **json.loads(config.read_text()),
                        "environment_profile": {
                            "real_execution_enabled": False,
                            "docker_image": image,
                        },
                    },
                )
                with patch(
                    "scripts.adaptive_search._docker_runtime", side_effect=AssertionError("runtime")
                ):
                    code, _, _ = self.invoke(
                        [
                            "integration-run",
                            "--backend",
                            "docker",
                            "--config",
                            str(config),
                            "--out",
                            str(root / "absent"),
                            "--dry-run",
                        ]
                    )
                self.assertNotEqual(code, 0)
                self.assertFalse((root / "absent").exists())
