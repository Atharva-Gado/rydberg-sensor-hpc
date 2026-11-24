"""Bounds and the read-only report for the preliminary openEMS trial."""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from typing import cast

from adaptive.state import ask, create_campaign, tell
from adaptive.trial_report import write_trial_report

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "configs" / "adaptive" / "mac_real_trial.json"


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


class RealTrialTests(unittest.TestCase):
    def test_report_is_preliminary_and_does_not_rewrite_the_journal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            document = cast(dict[str, object], json.loads(CONFIG.read_text(encoding="utf-8")))
            document["baseline_config"] = str(
                ROOT / "configs" / "adaptive" / "mac_real_trial_baseline.json"
            )
            campaign = create_campaign(document, root / "campaign")
            scores = [1.1, 1.4, 1.2, 1.3, 1.5]
            last = None
            for value in scores:
                request = ask(campaign, 1)[0]
                if value == 1.5:
                    self.assertEqual(request["selection_reason"], "qlognei")
                told = tell(campaign, _envelope(request, value))
                self.assertEqual(told["kind"], "accept")
                last = request
            failed = ask(campaign, 1)[0]
            self.assertEqual(tell(campaign, _envelope(failed, None))["kind"], "failure")
            assert last is not None
            request_id = str(last["request_id"])
            execution = root / "execution"
            attempt = execution / "cases" / request_id / "attempt-001" / "evaluation"
            attempt.mkdir(parents=True)
            (attempt / "result.json").write_text(json.dumps({
                "metrics": {"field_cv": 0.2, "mean_field_enhancement": 1.5},
                "objective": {"value": 1.5},
            }), encoding="utf-8")
            started = 1_000.0
            (execution / "state.json").write_text(json.dumps({
                "finished_at": started + 50,
                "started_at": started,
                "status": "completed_with_failures",
                "tasks": [{
                    "attempts": [{"dispatched_at": started + 10, "wall_seconds": 30}],
                    "id": request_id,
                }],
            }), encoding="utf-8")
            (execution / "events.jsonl").write_text(
                json.dumps({"event": "finished", "id": request_id, "time": started + 40}) + "\n",
                encoding="utf-8",
            )
            (execution / "identity.json").write_text(json.dumps({
                "config_digest": "digest",
                "data_origin": "OPENEMS_PRELIMINARY",
                "image_id": "sha256:pinned",
                "source_sha256": "source",
            }), encoding="utf-8")
            journal = (campaign.root / "events.jsonl").read_bytes()
            identity = (execution / "identity.json").read_bytes()
            result = (attempt / "result.json").read_bytes()
            out = root / "report"
            write_trial_report(campaign.root, execution, out)
            self.assertEqual((campaign.root / "events.jsonl").read_bytes(), journal)
            self.assertEqual((execution / "identity.json").read_bytes(), identity)
            self.assertEqual((attempt / "result.json").read_bytes(), result)
            text = (out / "report.md").read_text(encoding="utf-8")
            self.assertIn("PRELIMINARY", text)
            self.assertIn("observations 4", text)
            self.assertNotIn("SYNTHETIC", text)
            self.assertNotIn("FAKE", text)
            summary = cast(dict[str, object], json.loads((out / "summary.json").read_text()))
            self.assertEqual(summary["best_observed"], 1.5)
            self.assertFalse(summary["physically_validated"])
            self.assertTrue(summary["model_based_selection_executed"])
            self.assertEqual(summary["label"], "PRELIMINARY")
            csv_text = (out / "evaluations.csv").read_text(encoding="utf-8")
            self.assertIn(request_id, csv_text)
            self.assertIn(",failure,", csv_text)
            self.assertTrue((out / "progress.png").is_file())
            self.assertGreater((out / "progress.png").stat().st_size, 1000)
            digest = hashlib.sha256(journal).hexdigest()
            again = hashlib.sha256((campaign.root / "events.jsonl").read_bytes()).hexdigest()
            self.assertEqual(again, digest)


if __name__ == "__main__":
    unittest.main()
