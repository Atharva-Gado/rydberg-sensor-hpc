"""Fixed-list wrapper guards; every test here is software-only."""

from __future__ import annotations

import io
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from tests import test_two_parameter_comparison as fixture

from adaptive.errors import CampaignError
from adaptive.serialize import read_json, write_json

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import complete_remaining7 as collection


class RemainingSevenTests(unittest.TestCase):
    def test_dry_run_validates_seven_inputs_without_run_or_runtime(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "never-created"
            with (
                patch.object(collection, "docker_json", side_effect=AssertionError("runtime")),
                redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(collection.main(["--out", str(out), "--dry-run"]), 0)
            self.assertFalse(out.exists())

    def test_failed_cli_stops_before_second_point(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "runs/adaptive-docker").mkdir(parents=True)
            out = root / "runs/adaptive-docker/test-2d-remaining7"
            with (
                patch.object(collection, "ROOT", root),
                patch.object(collection, "preflight", return_value={}),
                patch.object(collection, "cli", return_value=2) as invoke,
            ):
                with self.assertRaisesRegex(CampaignError, "stop, no retry"):
                    collection.run_collection(out, {"test": "software-only"})
            self.assertEqual(invoke.call_count, 1)
            self.assertFalse((out / "point-02").exists())
            self.assertIn('"status":"partial"', (out / "status.json").read_text())

    def test_partial_counts_use_the_public_journal_schema(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "runs/adaptive-docker").mkdir(parents=True)
            out = root / "runs/adaptive-docker/test-2d-remaining7"

            def failed_cli(arguments: list[str], log: Path) -> int:
                del log
                run = Path(arguments[arguments.index("--out") + 1])
                (run / "campaign").mkdir(parents=True)
                (run / "campaign/events.jsonl").touch()
                (run / "execution/cases/req-0000/attempt-001").mkdir(parents=True)
                return 2

            # journal_view intentionally exposes failed_or_ineligible, not failed.
            viewed = {"accepted": 0, "failed_or_ineligible": 1, "terminal": 1, "pending": 0}
            with (
                patch.object(collection, "ROOT", root),
                patch.object(collection, "preflight", return_value={}),
                patch.object(collection, "journal_view", return_value=viewed),
                patch.object(collection, "cli", side_effect=failed_cli) as invoke,
            ):
                with self.assertRaisesRegex(CampaignError, "stop, no retry"):
                    collection.run_collection(out, {"test": "software-only"})
            self.assertEqual(invoke.call_count, 1)
            state = collection.obj(out / "status.json")
            self.assertEqual(
                (state["new_attempts"], state["accepted"], state["failed"], state["pending"]),
                (1, 0, 1, 0),
            )

    def test_existing_report_still_requires_the_public_gate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = root / "runs/adaptive-docker/test-2d-remaining7"
            out.mkdir(parents=True)
            for folder in (
                "results/adaptive-measured-grid",
                "analysis/adaptive/measured-grid-replay",
                "report/adaptive-comparison",
            ):
                (root / folder / out.name).mkdir(parents=True)
            write_json(
                root / "results/adaptive-measured-grid" / out.name / "collection_metadata.json",
                {"schema_version": 1, "dataset_digest": "bound", "collection": {}},
            )
            report = root / "report/adaptive-comparison" / out.name
            for name in (
                "summary.csv",
                "per_seed.csv",
                "report.md",
                "measured-grid.png",
                "best-vs-evaluations.png",
                "regret-vs-evaluations.png",
                "comparison.png",
            ):
                (report / name).touch()
            manifest: dict[str, object] = {
                "complete_campaigns": 60,
                "logical_evaluations": 360,
                "real_solver_calls": 0,
                "seeds": list(range(20)),
                "dataset_digest": "bound",
            }
            table: dict[str, object] = {
                "schema": collection.SCHEMA_WIDTH_GAP_2D,
                "label": "OPENEMS_PRELIMINARY",
                "physically_validated": False,
                "dataset_digest": "bound",
            }

            def document(path: Path) -> dict[str, object]:
                return table if path.name == "dataset.json" else manifest

            with (
                patch.object(collection, "ROOT", root),
                patch.object(collection, "load_dataset", return_value=table),
                patch.object(collection, "obj", side_effect=document),
                patch.object(collection, "cli", return_value=1) as invoke,
            ):
                with self.assertRaisesRegex(CampaignError, "resumed report/seed 0 gate failed"):
                    collection.compare(out, [], [])
            self.assertEqual(invoke.call_count, 1)
            self.assertEqual(invoke.call_args.args[0][0], "replay-report")
            self.assertFalse((out / "comparison.json").exists())

    def test_export_classification_is_bound_without_changing_observations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fixture.TwoParameterComparisonTests().write_software_run(root / "run", range(15))
            dataset = collection.build_measured_dataset(
                [root / "run"],
                root / "dataset",
                repo_root=root,
                schema=collection.SCHEMA_WIDTH_GAP_2D,
            )
            before = collection.load_dataset(dataset / "dataset.json")
            self.assertIs(before["physically_validated"], False)
            after = collection.preliminary_export(dataset / "dataset.json")
            self.assertIs(after["physically_validated"], False)
            self.assertEqual(after["observations"], before["observations"])
            self.assertEqual(after["fidelity"], before["fidelity"])
            self.assertEqual(after["dataset_digest"], before["dataset_digest"])
            self.assertEqual(collection.preliminary_export(dataset / "dataset.json"), after)

    def test_changed_plan_cannot_start_or_resume(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = root / "runs/adaptive-docker/test-2d-remaining7"
            out.mkdir(parents=True)
            write_json(out / "plan.json", {"spec": {"budget": 7}})
            with patch.object(collection, "ROOT", root), patch.object(collection, "cli") as invoke:
                with self.assertRaisesRegex(CampaignError, "plan differs"):
                    collection.run_collection(out, {"budget": 8})
            invoke.assert_not_called()

    def test_unconfirmed_terminal_blocks_next_point(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "runs/adaptive-docker").mkdir(parents=True)
            out = root / "runs/adaptive-docker/test-2d-remaining7"
            with (
                patch.object(collection, "ROOT", root),
                patch.object(collection, "preflight", return_value={}),
                patch.object(collection, "cli", return_value=0) as invoke,
                patch.object(
                    collection, "confirmed_point", side_effect=CampaignError("cleanup unconfirmed")
                ),
            ):
                with self.assertRaisesRegex(CampaignError, "cleanup unconfirmed"):
                    collection.run_collection(out, {"test": "software-only"})
            self.assertEqual(invoke.call_count, 1)
            self.assertFalse((out / "point-02").exists())
            self.assertIsInstance(read_json(out / "status.json"), dict)
