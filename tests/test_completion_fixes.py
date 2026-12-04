"""R1–R3 injection regressions. Software fixtures never start a solver."""

from __future__ import annotations

import copy
import io
import shutil
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

from tests import test_docker_executor as docker_fixture
from tests import test_two_parameter_comparison as fixture

import adaptive.measured_study as measured
from adaptive.docker_gateway import DockerGateway
from adaptive.errors import CampaignError
from adaptive.policies import Decision, SelectionView
from adaptive.scheduler_loop import (
    preliminary_fixture_baseline,
    preliminary_fixture_config,
    prepare_execution,
    reopen_execution,
)
from adaptive.serialize import read_json, write_json
from adaptive.state import choose, create_campaign, open_campaign, read_events, status

ROOT = Path(__file__).resolve().parents[1]


def alter(path: Path, **updates: object) -> None:
    document = cast(dict[str, Any], read_json(path))
    document.update(updates)
    write_json(path, document)


class CompletionFixTests(unittest.TestCase):
    def test_r1_public_dataset_rejects_mutable_evidence(self) -> None:
        mutations = (
            "terminal",
            "source",
            "input",
            "timeout",
            "baseline",
            "dispatch",
            "state",
            "logs",
            "container",
            "resources",
        )
        for mutation in mutations:
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                run = root / "run"
                fixture.TwoParameterComparisonTests().write_software_run(run, range(15))
                directory = run / "execution/cases/req-0000/attempt-001"
                if mutation == "terminal":
                    alter(
                        directory / "daemon_terminal.json", status="cancelled", container_exit=137
                    )
                elif mutation == "source":
                    with (run / "source/scripts/build_slot.m").open("a") as stream:
                        stream.write("\n% injected change\n")
                elif mutation == "input":
                    path = directory / "evaluation/input.json"
                    document = cast(dict[str, Any], read_json(path))
                    document["material"]["silicon_relative_permittivity"] = 99
                    write_json(path, document)
                elif mutation == "timeout":
                    alter(run / "execution/identity.json", reference_timeout=1)
                elif mutation == "baseline":
                    alter(run / "execution/baseline.json", schema_version=999)
                elif mutation == "dispatch":
                    alter(directory / "dispatch.json", input_sha256="changed")
                elif mutation == "state":
                    path = run / "execution/state.json"
                    document = cast(dict[str, Any], read_json(path))
                    document["tasks"][0]["attempts"][0]["container_exit"] = 137
                    write_json(path, document)
                elif mutation == "logs":
                    alter(directory / "daemon_terminal.json", log_status="unknown")
                elif mutation == "container":
                    alter(directory / "daemon_terminal.json", container_id="other")
                else:
                    path = run / "execution/bridge.json"
                    document = cast(dict[str, Any], read_json(path))
                    document["requests"]["req-0000"]["request"]["resources"]["memory"] = "99g"
                    write_json(path, document)
                with self.assertRaises(CampaignError):
                    measured.build_measured_dataset(
                        [run],
                        root / "dataset",
                        repo_root=root,
                        schema=measured.SCHEMA_WIDTH_GAP_2D,
                    )
                self.assertFalse((root / "dataset").exists())

    def test_r1_actual_pilot_copy_four_review_injections(self) -> None:
        if not fixture.PILOT.is_dir():
            self.skipTest("real pilot evidence unavailable")
        for mutation in ("terminal", "source", "input", "timeout"):
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as tmp:
                run = Path(tmp) / "pilot"
                shutil.copytree(fixture.PILOT, run)
                directory = run / "execution/cases/req-0000/attempt-001"
                if mutation == "terminal":
                    alter(
                        directory / "daemon_terminal.json", status="cancelled", container_exit=137
                    )
                elif mutation == "source":
                    with (run / "source/scripts/build_slot.m").open("a") as stream:
                        stream.write("\n% injected change\n")
                elif mutation == "input":
                    path = directory / "evaluation/input.json"
                    document = cast(dict[str, Any], read_json(path))
                    document["material"]["silicon_relative_permittivity"] = 99
                    write_json(path, document)
                else:
                    alter(run / "execution/identity.json", reference_timeout=1)
                with self.assertRaises(CampaignError) as rejected:
                    measured.build_measured_dataset(
                        [run],
                        Path(tmp) / "dataset",
                        repo_root=Path(tmp),
                        schema=measured.SCHEMA_WIDTH_GAP_2D,
                    )
                # An intact six-point pilot also fails coverage; injected evidence
                # must be rejected *before* that final coverage check.
                self.assertNotIn("measured grid is missing width/gap", str(rejected.exception))
                self.assertFalse((Path(tmp) / "dataset").exists())

    def test_r2_cancel_settles_without_retry_refill_or_duplicate(self) -> None:
        runtime = docker_fixture.FakeRuntime()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = preliminary_fixture_config(1)
            config["budget"] = 4  # A free budget slot must not cause refill after cancel.
            campaign = create_campaign(config, root / "campaign")
            gateway = DockerGateway(
                runtime,
                image_id="sha256:fixture",
                campaign_id=str(config["campaign_id"]),
                source_dir=root / "source",
            )
            session = prepare_execution(
                campaign.root,
                root / "execution",
                preliminary_fixture_baseline(),
                data_origin="INJECTED_DOCKER",
                gateway=gateway,
                max_wall_seconds=50,
            )
            controller = cast(Any, session.controller)
            controller.state["settings"]["max_solver_attempts"] = 3
            controller.dispatch_once(session)
            for container in ("c1", "c2"):
                docker_fixture.score_container(runtime.containers[container], 1.25)
                runtime.containers[container].update(running=False, status="exited", exit_code=0)
                controller.dispatch_once(session)
            self.assertEqual(runtime.created, ["c1", "c2", "c3"])
            with patch("adaptive.scheduler_loop.time.time", return_value=time.time() + 100):
                session.sync(session.controller)
            self.assertIn("wall-clock limit", session.pause_reason)
            controller.cancel()
            self._assert_settled(root, session)
            before = (root / "campaign/events.jsonl").read_bytes()
            session.settle_cancelled()
            self.assertEqual((root / "campaign/events.jsonl").read_bytes(), before)
            session.close()
            resumed = reopen_execution(
                campaign.root,
                root / "execution",
                preliminary_fixture_baseline(),
                data_origin="INJECTED_DOCKER",
                gateway=gateway,
            )
            resumed.sync(resumed.controller)
            self._assert_settled(root, resumed)
            self.assertEqual((root / "campaign/events.jsonl").read_bytes(), before)
            self.assertEqual(runtime.created, ["c1", "c2", "c3"])
            resumed.close()

    def test_r2_unconfirmed_logs_or_cleanup_remain_pending(self) -> None:
        for missing in ("logs", "cleanup", "identity", "corrupt"):
            with self.subTest(missing=missing), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                session = docker_fixture.fixture_session(root, docker_fixture.FakeRuntime())
                controller = cast(Any, session.controller)
                controller.dispatch_once(session)
                task = controller.state["tasks"][0]
                session.gateway.cancel(task, task["attempts"][-1])
                directory = Path(task["attempts"][-1]["directory"])
                if missing == "logs":
                    alter(directory / "daemon_terminal.json", log_status="unknown")
                elif missing == "cleanup":
                    alter(directory / "attempt.json", cleanup_complete=False)
                elif missing == "identity":
                    alter(directory / "daemon_terminal.json", execution_id="other")
                else:
                    (directory / "daemon_terminal.json").write_text("{broken")
                session.settle_cancelled()
                self.assertEqual(status(open_campaign(root / "campaign"))["pending"], 1)
                self.assertFalse(
                    any(event["type"] == "result" for event in read_events(root / "campaign"))
                )
                session.close()

    def _assert_settled(self, root: Path, session: Any) -> None:
        viewed = status(open_campaign(root / "campaign"))
        self.assertEqual(
            (
                viewed["issued"],
                viewed["accepted"],
                cast(int, viewed["accepted"]) + cast(int, viewed["failed"]),
                viewed["pending"],
            ),
            (3, 2, 3, 0),
        )
        events = read_events(root / "campaign")
        last = cast(
            dict[str, object],
            [event["payload"] for event in events if event["type"] == "result"][-1],
        )
        self.assertEqual(last["kind"], "failure")
        self.assertIsNone(last["objective_value"])
        self.assertEqual(session.ledger["requests"]["req-0002"]["phase"], "told")
        self.assertEqual(session.controller.state["tasks"][-1]["status"], "cancelled")
        self.assertEqual(
            sum(len(task["attempts"]) for task in session.controller.state["tasks"]), 3
        )

    def test_r3_public_cli_positive_negative_and_report_gate(self) -> None:
        import sys

        sys.path.insert(0, str(ROOT / "scripts"))
        import adaptive_search

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scores = {key: 1.0 + key / 100 for key in range(15)}
            scores.update(
                dict(
                    zip(
                        [measured.pair_key(*pair) for pair in measured.HISTORICAL_SEED0_PAIRS_2D],
                        [
                            3.86033114788991,
                            5.138510846156512,
                            2.4893005439919866,
                            3.4706406649932324,
                            2.6635482310887753,
                            2.28094939673919,
                        ],
                        strict=True,
                    )
                )
            )
            fixture.TwoParameterComparisonTests().write_software_run(
                root / "run", range(15), scores=scores
            )
            dataset = measured.build_measured_dataset(
                [root / "run"],
                root / "dataset",
                repo_root=root,
                schema=measured.SCHEMA_WIDTH_GAP_2D,
            )

            def wrong(view: SelectionView) -> Decision | None:
                # Inject through the public selector; preserve candidate choice and all scores.
                decision = choose(view)
                if (
                    decision is not None
                    and view.policy == "bo_async"
                    and view.seed == 0
                    and decision.acquisition is not None
                ):
                    return replace(decision, acquisition=decision.acquisition + 1)
                return decision

            with (
                patch.object(measured, "REPLAY_SEEDS_2D", (0,)),
                redirect_stdout(io.StringIO()),
                redirect_stderr(io.StringIO()),
            ):
                code = adaptive_search.main(
                    [
                        "replay-benchmark",
                        "--dataset",
                        str(dataset / "dataset.json"),
                        "--out",
                        str(root / "good"),
                    ]
                )
                self.assertEqual(code, 0)
                self.assertEqual(
                    adaptive_search.main(
                        ["replay-report", str(root / "good"), "--out", str(root / "report")]
                    ),
                    0,
                )
                self.assertTrue((root / "report/summary.csv").is_file())
                with patch("adaptive.state.choose", side_effect=wrong):
                    code = adaptive_search.main(
                        [
                            "replay-benchmark",
                            "--dataset",
                            str(dataset / "dataset.json"),
                            "--out",
                            str(root / "bad"),
                        ]
                    )
                self.assertNotEqual(code, 0)
                self.assertEqual(len(list((root / "bad/campaigns").iterdir())), 1)
                self.assertFalse((root / "bad/manifest.json").exists())
                diagnostic = cast(dict[str, object], read_json(root / "bad/gate_diagnostic.json"))
                self.assertEqual(diagnostic["status"], "gate_failed")
                traces = cast(dict[str, Any], read_json(root / "good/traces.json"))
                original = copy.deepcopy(traces)
                traces["campaigns"][0]["steps"][4]["acquisition"] += 1
                write_json(root / "good/traces.json", traces)
                self.assertNotEqual(
                    adaptive_search.main(
                        ["replay-report", str(root / "good"), "--out", str(root / "bad-report")]
                    ),
                    0,
                )
                self.assertFalse((root / "bad-report/summary.csv").exists())
                original["campaigns"][0]["complete"] = False
                write_json(root / "good/traces.json", original)
                self.assertNotEqual(
                    adaptive_search.main(
                        ["replay-report", str(root / "good"), "--out", str(root / "incomplete")]
                    ),
                    0,
                )
                self.assertFalse((root / "incomplete/summary.csv").exists())
