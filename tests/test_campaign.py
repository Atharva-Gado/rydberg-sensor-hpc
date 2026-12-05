import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from campaign_common import alive, process_token
from campaign import _measured_sum, assigned_slots


class AssignmentTests(unittest.TestCase):
    def test_static_partition_coverage_and_balance(self):
        self.assertEqual(assigned_slots(4, 2, "static-block"), [0, 0, 1, 1])
        self.assertEqual(assigned_slots(4, 2, "static-cyclic"), [0, 1, 0, 1])
        for count in range(1, 18):
            for workers in range(1, 9):
                for strategy in ("static-block", "static-cyclic"):
                    slots = assigned_slots(count, workers, strategy)
                    self.assertEqual(len(slots), count)
                    loads = [slots.count(slot) for slot in range(workers)]
                    self.assertLessEqual(max(loads)-min(loads), 1)

    def test_null_wall_time_stays_null_in_the_summary(self):
        self.assertIsNone(_measured_sum([None]))
        self.assertEqual(_measured_sum([]), 0)
        self.assertEqual(_measured_sum([1, 2]), 3)


@unittest.skipUnless(sys.platform == "linux", "Executor integration tests require Linux")
class CampaignTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="rydberg-campaign-test-")
        self.root = Path(self.temporary.name)
        self.processes = []

    def tearDown(self):
        for p in self.processes:
            if p.poll() is None:
                p.terminate()
                p.wait(timeout=15)
        self.temporary.cleanup()

    def manifest(self, configs):
        path = self.root / f"cases-{len(list(self.root.glob('cases-*')))}.json"
        cases = [{"id": chr(65+i), "parameters": {"numerics": {"threads": 1},
                  "geometry": {"rail_width_mm": 2.0}, **config}} for i, config in enumerate(configs)]
        path.write_text(json.dumps({"schema_version": 1, "cases": cases}))
        return path

    def command(self, manifest, output, strategy="dynamic", extra=()):
        return [sys.executable, str(ROOT / "run_campaign.py"), str(manifest), "--output", str(output),
                "--strategy", strategy, "--workers", "2", "--threads", "1", "--cpu-budget", "2",
                "--evaluator", str(ROOT / "tests/fixture_evaluator.py"), *extra]

    def run_case(self, *args, **kwargs):
        result = subprocess.run(self.command(*args, **kwargs), capture_output=True, text=True, timeout=30)
        return result

    def start(self, *args, **kwargs):
        p = subprocess.Popen(self.command(*args, **kwargs), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.processes.append(p)
        return p

    def wait_for(self, output, predicate):
        deadline = time.monotonic()+10
        while time.monotonic() < deadline:
            if (output / "state.json").exists():
                state = json.loads((output / "state.json").read_text())
                if predicate(state):
                    return state
            time.sleep(0.02)
        self.fail("Timed out waiting for campaign state")

    def test_strategies_enforce_batch_barrier_and_dynamic_refill(self):
        manifest = self.manifest([{"delay": 0.7}, {"delay": 0.1}, {"delay": 0.7}, {"delay": 0.1}])
        keys = []
        for strategy in ("serial", "batch", "static-block", "static-cyclic", "dynamic"):
            output = self.root / strategy
            result = self.run_case(manifest, output, strategy)
            self.assertEqual(result.returncode, 0, result.stderr)
            timeline = json.loads((output / "timeline.json").read_text())
            times = {t["id"]: t for t in timeline}
            if strategy == "dynamic":
                self.assertLess(times["C"]["start_seconds"], times["A"]["end_seconds"])
            elif strategy == "batch":
                self.assertGreaterEqual(times["C"]["start_seconds"], max(times[t]["end_seconds"] for t in ("A", "B")))
            elif strategy == "static-block":
                self.assertEqual([times[t]["slot"] for t in "ABCD"], [0, 0, 1, 1])
                self.assertGreaterEqual(times["B"]["start_seconds"], times["A"]["end_seconds"])
                self.assertGreaterEqual(times["D"]["start_seconds"], times["C"]["end_seconds"])
            elif strategy == "static-cyclic":
                self.assertEqual([times[t]["slot"] for t in "ABCD"], [0, 1, 0, 1])
                self.assertLess(times["D"]["start_seconds"], times["A"]["end_seconds"])
                self.assertGreaterEqual(times["C"]["start_seconds"], times["A"]["end_seconds"])
            else:
                for a, b in zip(timeline, timeline[1:]):
                    self.assertGreaterEqual(b["start_seconds"], a["end_seconds"])
            events = sorted([(t["start_seconds"], 1) for t in timeline] + [(t["end_seconds"], -1) for t in timeline])
            count = 0
            for _, delta in events:
                count += delta
                self.assertLessEqual(count, 1 if strategy == "serial" else 2)
            summary = json.loads((output / "summary.json").read_text())
            self.assertEqual(summary["counts"]["completed"], 4)
            self.assertTrue(summary["cpu_measurement_complete"])
            self.assertGreater(summary["cpu_seconds"], 0)
            keys.append(summary["comparison_key"])
        self.assertEqual(len(set(keys)), 1)

    def test_static_block_has_no_cross_worker_barrier_and_resumes_assignment(self):
        manifest = self.manifest([{"delay": 1.3}, {}, {"delay": 0.1}, {"delay": 0.1}])
        output = self.root / "static-resume"
        p = self.start(manifest, output, "static-block")
        self.wait_for(output, lambda s: s["tasks"][3]["status"] == "completed")
        p.terminate()
        self.assertEqual(p.wait(timeout=15), 130)
        self.assertEqual(self.run_case(manifest, output, "static-block", extra=("--resume",)).returncode, 0)
        s = json.loads((output / "state.json").read_text())
        self.assertEqual([t["assigned_slot"] for t in s["tasks"]], [0, 0, 1, 1])
        self.assertEqual([len(t["attempts"]) for t in s["tasks"]], [2, 1, 1, 1])

    def test_explicit_cpu_pool_is_enforced(self):
        cpus = sorted(os.sched_getaffinity(0))[-2:]
        manifest = self.manifest([{}, {}])
        output = self.root / "cpu-pool"
        args = ("--cpu-list", ",".join(map(str, cpus)))
        self.assertEqual(self.run_case(manifest, output, extra=args).returncode, 0)
        s = json.loads((output / "state.json").read_text())
        self.assertEqual(s["settings"]["cpus"], cpus)
        self.assertEqual([t["attempts"][0]["cpus"] for t in s["tasks"]], [[cpus[0]], [cpus[1]]])
        bad = self.run_case(manifest, self.root / "bad-pool", extra=("--cpu-list", f"{cpus[0]},{cpus[0]}"))
        self.assertNotEqual(bad.returncode, 0)

    def test_failure_is_not_an_objective_and_retry_is_explicit(self):
        manifest = self.manifest([{"fail_first": True}, {}])
        output = self.root / "fail"
        self.assertEqual(self.run_case(manifest, output).returncode, 1)
        summary = json.loads((output / "summary.json").read_text())
        self.assertEqual(summary["counts"]["failed"], 1)
        feedback = json.loads((output / "feedback.json").read_text())["completed"]
        self.assertIsNone(feedback[0]["objective"])
        self.assertEqual(self.run_case(manifest, output, extra=("--resume",)).returncode, 1)
        self.assertEqual(self.run_case(manifest, output, extra=("--resume", "--retry-failed")).returncode, 0)
        state = json.loads((output / "state.json").read_text())
        self.assertEqual([len(t["attempts"]) for t in state["tasks"]], [2, 1])

    def test_missing_or_invalid_results_are_failed(self):
        manifest = self.manifest([{"missing_result": True}, {"value": None}])
        output = self.root / "invalid"
        self.assertEqual(self.run_case(manifest, output).returncode, 1)
        summary = json.loads((output / "summary.json").read_text())
        self.assertEqual(summary["counts"]["failed"], 2)
        self.assertIsNone(summary["best_objective"])

    def test_graceful_interrupt_resume_and_completed_results_preserved(self):
        manifest = self.manifest([{"delay": 0.1}, {"delay": 1.5, "spawn_child": True}, {"delay": 0.1}])
        output = self.root / "interrupt"
        p = self.start(manifest, output)
        self.wait_for(output, lambda s: s["tasks"][0]["status"] == "completed")
        p.terminate()
        self.assertEqual(p.wait(timeout=15), 130)
        state = json.loads((output / "state.json").read_text())
        self.assertEqual(state["tasks"][0]["status"], "completed")
        child_file = output / "cases/B/attempt-001/evaluation/child_pid"
        if child_file.exists():
            self.assertIsNone(process_token(int(child_file.read_text())))
        result = self.run_case(manifest, output, extra=("--resume",))
        self.assertEqual(result.returncode, 0, result.stderr)
        state = json.loads((output / "state.json").read_text())
        self.assertEqual(len(state["tasks"][0]["attempts"]), 1)
        self.assertEqual(len(state["tasks"][1]["attempts"]), 2)
        self.assertTrue(json.loads((output / "summary.json").read_text())["resumed"])

    def test_hard_controller_crash_adopts_workers_and_lock_prevents_duplicates(self):
        manifest = self.manifest([{"delay": 1.0}, {"delay": 1.0}])
        output = self.root / "adopt"
        p = self.start(manifest, output)
        self.wait_for(output, lambda s: all(t["status"] == "running" for t in s["tasks"]))
        second = self.run_case(manifest, output, extra=("--resume",))
        self.assertNotEqual(second.returncode, 0)
        self.assertIn("Another controller", second.stderr)
        p.kill()
        p.wait()
        result = self.run_case(manifest, output, extra=("--resume",))
        self.assertEqual(result.returncode, 0, result.stderr)
        state = json.loads((output / "state.json").read_text())
        self.assertEqual([len(t["attempts"]) for t in state["tasks"]], [1, 1])

    def test_resume_rejects_changed_workload_and_input_snapshot(self):
        manifest = self.manifest([{}])
        output = self.root / "immutable"
        self.assertEqual(self.run_case(manifest, output).returncode, 0)
        data = json.loads(manifest.read_text())
        data["cases"][0]["parameters"]["value"] = 4
        manifest.write_text(json.dumps(data))
        result = self.run_case(manifest, output, extra=("--resume",))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("same workload", result.stderr)
        del data["cases"][0]["parameters"]["value"]
        manifest.write_text(json.dumps(data))
        snapshot = output / "inputs/A.json"
        changed = json.loads(snapshot.read_text())
        changed["value"] = 9
        snapshot.write_text(json.dumps(changed))
        result = self.run_case(manifest, output, extra=("--resume",))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Input snapshot changed", result.stderr)

    def test_timeout_kills_ignoring_evaluator_and_descendants(self):
        manifest = self.manifest([{"delay": 30, "ignore_term": True, "spawn_child": True}])
        output = self.root / "timeout"
        result = self.run_case(manifest, output, extra=("--case-timeout", "1"))
        self.assertEqual(result.returncode, 1)
        record = json.loads((output / "cases/A/attempt-001/attempt.json").read_text())
        self.assertEqual(record["error"], "timeout")
        pid = int((output / "cases/A/attempt-001/evaluation/child_pid").read_text())
        self.assertIsNone(process_token(pid))

    def test_pending_input_changed_during_run_is_never_dispatched(self):
        manifest = self.manifest([{"delay": 0.7}, {"delay": 0.7}, {}])
        output = self.root / "changed-pending"
        p = self.start(manifest, output)
        self.wait_for(output, lambda s: s["tasks"][0]["status"] == "running")
        path = output / "inputs/C.json"
        value = json.loads(path.read_text())
        value["value"] = 999
        path.write_text(json.dumps(value))
        self.assertNotEqual(p.wait(timeout=15), 0)
        state = json.loads((output / "state.json").read_text())
        self.assertEqual(state["tasks"][2]["attempts"], [])


if __name__ == "__main__":
    unittest.main()
