import copy
import hashlib
import json
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from campaign_common import digest
from report_single_run_study import audit_evaluations, report, validate_mesh_comparison
from finish_single_run_study import finish


class SingleRunReportTests(unittest.TestCase):
    def plans(self):
        root = Path(__file__).resolve().parents[1]
        return (json.loads((root / "benchmarks/scheduling-v3/plan.json").read_text()),
                json.loads((root / "benchmarks/scheduling-v2/plan.json").read_text()))

    def test_mesh_only_changes_and_same_workload_are_required(self):
        fine, coarse = self.plans()
        validate_mesh_comparison(fine, coarse)
        fine["workloads"]["grouped"]["cases"][0]["parameters"]["geometry"]["slot_gap_mm"] = 1
        with self.assertRaisesRegex(ValueError, "beyond the two mesh"):
            validate_mesh_comparison(fine, coarse)
        fine, coarse = self.plans()
        fine["workloads"]["grouped"]["cases"].reverse()
        with self.assertRaisesRegex(ValueError, "sequences"):
            validate_mesh_comparison(fine, coarse)

    def trial(self, entry, seconds):
        return {**entry, "summary": {"host": "fixture", "makespan_seconds": seconds,
                "n_cases": 12, "cpu_seconds": seconds*24, "cpu_utilization": .5,
                "slot_utilization": .8, "successful_throughput_per_hour": 43200/seconds,
                "mean_queue_wait_seconds": 10,
                "settings": {"pipeline_sha256": {"solver": "fixture"}, "runtime_manifest_sha256": "fixture"}}}

    def inputs(self):
        fine, coarse = self.plans()
        trials = [self.trial(t, 100 + i) for i, t in enumerate(fine["trials"])]
        old = [self.trial(t, 10 + i) for i, t in enumerate(coarse["trials"])]
        consistency = [{"case_id": "fixture", "relative_difference": 0}]
        return fine, coarse, trials, old, consistency

    def test_report_uses_individual_observations(self):
        fine, coarse, trials, old, consistency = self.inputs()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch("report_single_run_study.collect", side_effect=[(fine, trials, consistency), (coarse, old, consistency)]), \
                 patch("report_single_run_study.audit_evaluations", return_value=[{"fixture": True}]):
                result = report(root, root / "report", root / "coarse")
            self.assertEqual(result["measurement_kind"], "single_observation_per_configuration")
            self.assertEqual(result["trials"][0]["makespan_seconds"], 100)
            self.assertNotIn("mean_seconds", result["trials"][0])
            text = (root / "report/report.md").read_text()
            self.assertNotIn("Mean ± SD", text)
            self.assertIn("individual observations", text)
            self.assertNotIn("| shuffled | 12 × 4 |", text)
            self.assertNotIn("Fixed-budget resource allocation", text)
            self.assertIn("## Supplementary allocation test", text)
            self.assertIn("| 12 × 4 | 1 |", text)
            self.assertNotIn("resources.png", text)
            self.assertEqual(len(result["reported_trial_ids"]), 12)
            self.assertEqual(len(result["supplementary_trial_ids"]), 1)
            self.assertEqual(len(result["trials"]), 13)
            self.assertTrue(result["objective_check"]["passed"])

    def test_duplicate_configurations_and_drift_are_not_hidden(self):
        fine, coarse, trials, old, consistency = self.inputs()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch("report_single_run_study.collect", return_value=(fine, trials + [trials[0]], consistency)):
                with self.assertRaisesRegex(ValueError, "one campaign"):
                    report(root, root / "duplicate", root / "coarse")
            consistency[0]["relative_difference"] = .001
            for allow in (False, True):
                with patch("report_single_run_study.collect", side_effect=[(fine, trials, consistency), (coarse, old, consistency)]), \
                     patch("report_single_run_study.audit_evaluations", return_value=[{"fixture": True}]):
                    if not allow:
                        with self.assertRaisesRegex(ValueError, "objective check failed"):
                            report(root, root / "strict", root / "coarse")
                        self.assertFalse((root / "strict").exists())
                    else:
                        result = report(root, root / "flagged", root / "coarse", allow_drift=True)
                        self.assertFalse(result["objective_check"]["passed"])
                        self.assertIn("**FAIL**", (root / "flagged/report.md").read_text())

    def test_raw_audit_checks_inputs_and_solver_stopping_in_archives(self):
        fine, _, trials, _, _ = self.inputs()
        trial = trials[0]
        case = fine["workloads"][trial["order"]]["cases"][0]
        cfg = copy.deepcopy(case["parameters"]); cfg["numerics"]["threads"] = trial["threads"]
        trial["rows"] = [{"case_id": case["id"], "wall_seconds": 10, "cpu_seconds": 40, "objective": 2}]
        value = {"input": cfg, "status": "completed_preliminary", "objective": {"value": 2},
                 "cases": {mode: {"logged_stopping_check_passed": True, "final_timesteps": 100}
                           for mode in ("reference", "silicon")}}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); campaign = root / trial["id"]
            snapshot = campaign / "inputs" / f"{case['id']}.json"
            result = campaign / "cases" / case["id"] / "attempt-001/evaluation/result.json"
            for path, data in ((snapshot, cfg), (result, value)):
                path.parent.mkdir(parents=True, exist_ok=True); path.write_text(json.dumps(data))
            self.assertEqual(len(audit_evaluations(root, fine, [trial])), 1)
            with tarfile.open(campaign / "raw-records.tar.gz", "w:gz") as archive:
                for path in (snapshot, result): archive.add(path, arcname=str(path.relative_to(campaign)))
            snapshot.unlink(); result.unlink()
            self.assertEqual(len(audit_evaluations(root, fine, [trial])), 1)
            value["cases"]["silicon"]["logged_stopping_check_passed"] = False
            result.write_text(json.dumps(value))
            with self.assertRaisesRegex(ValueError, "stopping check"):
                audit_evaluations(root, fine, [trial])

    def terminal_fixture(self, root, status):
        study = root / "study"; study.mkdir()
        verification = root / "verification"; verification.mkdir()
        runner = b"fixture runner"
        (verification / "executed-run_scheduling_study.py").write_bytes(runner)
        (study / "study-status.json").write_text(json.dumps({
            "status": status, "records": [], "runner_sha256": hashlib.sha256(runner).hexdigest()}))
        return study, verification

    def test_failed_study_is_archived_without_a_success_report_or_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); study, verification = self.terminal_fixture(root, "failed")
            with patch("finish_single_run_study.report") as reporting, patch("finish_single_run_study.subprocess.run") as export:
                code = finish(study, root / "coarse", root / "report", root / "evidence", verification, root / "status.json")
            self.assertEqual(code, 1); reporting.assert_not_called()
            self.assertEqual(export.call_count, 1)
            self.assertTrue(export.call_args.args[0][1].endswith("export_scheduling_evidence.py"))
            self.assertEqual(json.loads((root / "status.json").read_text())["status"], "failed")

    def test_finalizer_overrides_only_the_objective_check(self):
        for error in ("Strict 0.01% objective check failed; explicit timing-only override required.", "Raw evaluator inputs differ from the plan."):
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory); study, verification = self.terminal_fixture(root, "completed")
                result = {"total_evaluations": 156, "raw_input_objective_and_stopping_audit_passed": True,
                          "objective_check": {"passed": False}, "plan_sha256": "fixture"}
                with patch("finish_single_run_study.report", side_effect=[ValueError(error), result]) as reporting, \
                     patch("finish_single_run_study.subprocess.run"):
                    code = finish(study, root / "coarse", root / "report", root / "evidence", verification, root / "status.json")
                if error.startswith("Strict"):
                    self.assertEqual(code, 0); self.assertEqual(reporting.call_count, 2)
                    self.assertTrue(reporting.call_args.kwargs["allow_drift"])
                    self.assertFalse(json.loads((verification / "final-audit.json").read_text())["objective_check"]["passed"])
                else:
                    self.assertEqual(code, 1); self.assertEqual(reporting.call_count, 1)
                    self.assertTrue((verification / "report-error.json").exists())


if __name__ == "__main__":
    unittest.main()
