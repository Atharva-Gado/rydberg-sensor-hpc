import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from campaign import export_results
from compare_campaigns import load_and_validate


class ReportTests(unittest.TestCase):
    def state(self, strategy):
        tasks = []
        for index, (start, end, cpu) in enumerate(((10, 18, 6), (12, 16, 3))):
            tasks.append({"id": f"case{index}", "parameters": {"geometry": {"rail_width_mm": 2.0}},
                          "queued_at": 10, "status": "completed", "attempts": [
                              {"status": "completed", "dispatched_at": start, "started_at": start,
                               "ended_at": end, "wall_seconds": end-start, "cpu_seconds": cpu,
                               "objective": 3.0, "cpus": [index], "slot": index}]})
        return {"started_at": 10, "finished_at": 20, "label": "test", "status": "completed",
                "settings": {"workers": 2, "cpu_budget": 4, "strategy": strategy},
                "comparison_key": "same", "host": "fixture", "resume_count": 0, "tasks": tasks}

    def test_measured_cpu_and_slot_utilization_are_distinct(self):
        with tempfile.TemporaryDirectory() as directory:
            s = export_results(Path(directory), self.state("dynamic"))
            self.assertAlmostEqual(s["slot_utilization"], 0.6)
            self.assertAlmostEqual(s["cpu_utilization"], 0.225)
            self.assertEqual(s["makespan_seconds"], 10)
            self.assertEqual(s["mean_queue_wait_seconds"], 1)
            self.assertEqual(s["successful_throughput_per_hour"], 720)

    def test_comparison_rejects_mismatched_or_interrupted_campaigns(self):
        with tempfile.TemporaryDirectory() as directory:
            paths = []
            for strategy in ("serial", "batch", "dynamic"):
                path = Path(directory) / strategy
                path.mkdir()
                state = self.state(strategy)
                (path / "state.json").write_text(json.dumps(state))
                export_results(path, state)
                paths.append(path)
            load_and_validate(paths)
            path = paths[-1] / "summary.json"
            original = json.loads(path.read_text())
            for change in ({"comparison_key": "different"}, {"resumed": True},
                           {"failed_attempts": 1}, {"cpu_measurement_complete": False}):
                with self.subTest(change=change):
                    path.write_text(json.dumps({**original, **change}))
                    with self.assertRaises(ValueError):
                        load_and_validate(paths)
                    with self.assertRaises(ValueError):
                        load_and_validate(paths, allow_objective_drift=True)

    def test_objective_mismatch_is_not_a_successful_comparison(self):
        with tempfile.TemporaryDirectory() as directory:
            paths = []
            for strategy in ("serial", "batch", "dynamic"):
                path = Path(directory) / strategy
                path.mkdir()
                state = self.state(strategy)
                if strategy == "dynamic":
                    state["tasks"][0]["attempts"][0]["objective"] = 3.1
                (path / "state.json").write_text(json.dumps(state))
                export_results(path, state)
                paths.append(path)
            with self.assertRaisesRegex(ValueError, "Objective differs"):
                load_and_validate(paths)
            _, differences = load_and_validate(paths, allow_objective_drift=True)
            self.assertGreater(max(d["relative_difference"] for d in differences), 1e-4)


if __name__ == "__main__":
    unittest.main()
