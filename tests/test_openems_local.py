"""Docker launcher boundaries. Injected results are not openEMS runs."""

from __future__ import annotations

import json
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import cast

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "optimization"))

import openems_local
from adaptive.evaluator_bridge import assess_single_result
from openems_local import create_argv, main, single_request

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "configs" / "slot_baseline.json"


class _Handle:
    def __init__(self, docker: FakeDocker) -> None:
        self.docker = docker
        self.closed = False

    def poll(self) -> int | None:
        if self.docker.poll_error:
            raise OSError("injected poll I/O error")
        if self.docker.hang:
            return None
        return self.docker.client_code

    def wait(self, timeout: float) -> int:
        if self.docker.wait_error:
            raise OSError("injected attach wait I/O error")
        if self.docker.hang:
            time.sleep(min(timeout, 0.01))
            raise subprocess.TimeoutExpired(["docker"], timeout)
        return self.docker.client_code

    def close(self) -> None:
        self.closed = True
        if self.docker.close_error:
            raise OSError("injected handle close I/O error")


class FakeDocker:
    def __init__(self, architecture: str = "arm64", free: int = 8 * 1024**3) -> None:
        self.architecture = architecture
        self.free = free
        self.calls: list[list[str]] = []
        self.stopped: list[str] = []
        self.removed: list[str] = []
        self.hang = False
        self.fail_create = False
        self.attach_error = False
        self.inspect_error = False
        self.inspect_timeout: str | None = None
        self.inspect_count = 0
        self.wait_error = False
        self.poll_error = False
        self.close_error = False
        self.progress_error = False
        self.daemon_running = True
        self.daemon_exit: int | None = None
        self.removed: list[str] = []
        self.client_code = 0
        self.bad_result = False

    def image(self, name: str) -> dict[str, object]:
        self.calls.append(["image", name])
        if name == "missing":
            raise openems_local.CommandError("Image missing was not found.")
        return {"Architecture": self.architecture, "Id": "sha256:frozen", "Os": "linux"}

    def diagnostic(self, image_id: str, repo: Path) -> tuple[int, str, str]:
        self.calls.append(["diagnostic", image_id, str(repo)])
        stdout = "\n".join([
            "DIAGNOSTIC_CONTAINER",
            "python 3.10.12",
            "affinity 8",
            "cgroup 2",
            "available 2",
            "budget_guard=rejected",
            "packages-ok",
            "package_exit 0",
            "DF_BEGIN",
            "overlay 1 1 8000000000 1% /",
            "DF_END",
        ])
        return 0, stdout, ""

    def create(self, argv: list[str]) -> str:
        self.calls.append(argv)
        if self.fail_create:
            raise openems_local.CommandError("create failed")
        return "container-123"

    def open_attach(self, container_id: str, stdout_path: Path, stderr_path: Path) -> _Handle:
        self.calls.append(["attach", container_id])
        if self.attach_error:
            raise OSError("attach failed")
        stdout_path.write_text("Running: reference\n", encoding="utf-8")
        if self.progress_error:
            stdout_path.chmod(0)
        stderr_path.write_text("", encoding="utf-8")
        if self.bad_result:
            evaluation = stdout_path.parent / "evaluation"
            evaluation.mkdir()
            (evaluation / "result.json").write_text("{", encoding="utf-8")
        return _Handle(self)

    def inspect_container(self, container_id: str) -> dict[str, object]:
        self.calls.append(["inspect", container_id])
        self.inspect_count += 1
        timed = self.inspect_timeout == "first" or (
            self.inspect_timeout == "second" and self.inspect_count > 1
        )
        if timed:
            raise subprocess.TimeoutExpired(["docker", "inspect", container_id], 20)
        if self.inspect_error:
            raise openems_local.CommandError("daemon unreachable")
        status = "running" if self.daemon_running else "exited"
        return {
            "exit_code": self.daemon_exit,
            "running": self.daemon_running,
            "status": status,
        }

    def stop(self, container_id: str) -> str:
        self.stopped.append(container_id)
        self.hang = False
        self.daemon_running = False
        self.daemon_exit = 137
        return "stopped"

    def remove(self, container_id: str) -> str:
        self.removed.append(container_id)
        return "removed"

    def host_free(self, path: Path) -> int:
        del path
        return self.free


class LauncherTests(unittest.TestCase):
    def test_dry_run_prints_the_plan_without_creating_a_run(self) -> None:
        docker = FakeDocker()
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "fresh"
            code = main([
                "smoke", "--image", "rydberg-openems:arm64", "--baseline", str(BASELINE),
                "--output", str(output), "--dry-run",
            ], docker)
            self.assertEqual(code, 0)
            self.assertFalse(output.exists())
            self.assertEqual([call[0] for call in docker.calls], ["image"])

    def test_missing_image_and_wrong_architecture_stop(self) -> None:
        self.assertEqual(main(["doctor", "--image", "missing"], FakeDocker()), 2)
        self.assertEqual(main(["smoke", "--dry-run", "--image", "missing"], FakeDocker()), 2)
        docker = FakeDocker(architecture="amd64")
        self.assertEqual(main(["smoke", "--dry-run"], docker), 2)
        self.assertFalse(any(call[0] == "diagnostic" for call in docker.calls))

    def test_existing_output_is_refused_before_create(self) -> None:
        docker = FakeDocker()
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "already"
            output.mkdir()
            code = main(["smoke", "--output", str(output)], docker)
            self.assertEqual(code, 2)
            self.assertFalse(any(call and call[0] == "docker" for call in docker.calls))

    def test_paths_with_spaces_stay_single_arguments(self) -> None:
        output = Path("/tmp/sensor out/run 1")
        argv = create_argv(
            output, "sha256:frozen", "run-1",
            cpus=2, memory="4g", reference_timeout=1800, silicon_timeout=7200, cpu_budget=2,
        )
        mounted = f"{output}:/out"
        self.assertIn(mounted, argv)
        self.assertEqual(argv.count(mounted), 1)
        self.assertIn(f"{ROOT}:/repo:ro", argv)
        self.assertEqual(argv[argv.index("--execution-mode") + 1], "local")

    def test_timeout_stops_only_the_owned_container(self) -> None:
        docker = FakeDocker()
        code = main([
            "smoke", "--dry-run", "--case-timeout", "10",
            "--reference-timeout", "1800", "--silicon-timeout", "7200",
        ], docker)
        self.assertEqual(code, 2)
        self.assertEqual(docker.stopped, [])
        docker.hang = True
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            outcome = openems_local.follow(
                docker,
                "container-123",
                root / "stdout.log",
                root / "stderr.log",
                time.monotonic() + 0.05,
                30,
            )
        self.assertEqual(outcome["cleanup"], "terminal")
        self.assertEqual(outcome["container_exit"], 137)
        self.assertIsNone(outcome["client_exit"])
        self.assertEqual(docker.stopped, ["container-123"])
        self.assertEqual(docker.removed, ["container-123"])

    def test_low_disk_stops_before_a_container(self) -> None:
        docker = FakeDocker(free=10)
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "full"
            code = main(["smoke", "--output", str(output)], docker)
            self.assertEqual(code, 2)
            self.assertFalse(output.exists())


class BridgeTests(unittest.TestCase):
    def test_success_is_eligible_but_not_trained(self) -> None:
        frozen = json.loads(BASELINE.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_success(root, frozen, 1.25)
            report = assess_single_result(
                root / "result.json",
                frozen,
                2,
                single_request("fixture", frozen),
                attempt_id="attempt-1",
                data_origin="mac-docker",
                evaluation_dir=root,
            )
            self.assertTrue(report["parsed"])
            self.assertTrue(report["eligible"])
            self.assertFalse(report["accepted"])
            self.assertFalse(report["trained"])
            self.assertIn("not ingested or trained", str(report["reason"]))
            self.assertNotIn("accepted for exploratory", str(report["reason"]))

    def test_bad_results_are_not_eligible(self) -> None:
        frozen = json.loads(BASELINE.read_text(encoding="utf-8"))
        request = single_request("fixture", frozen)
        missing = assess_single_result(
            None, frozen, 2, request, attempt_id="a", data_origin="mac-docker",
        )
        self.assertFalse(missing["parsed"])
        self.assertFalse(missing["eligible"])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_success(root, frozen, True)
            parsed = assess_single_result(
                root / "result.json", frozen, 2, request,
                attempt_id="a", data_origin="mac-docker", evaluation_dir=root,
            )
            self.assertTrue(parsed["parsed"])
            self.assertFalse(parsed["eligible"])
            changed = dict(frozen)
            changed["numerics"] = dict(frozen["numerics"])
            changed["numerics"]["threads"] = 1
            self._write_success(root, frozen, 1.25)
            mismatched = assess_single_result(
                root / "result.json", changed, 2, single_request("other", changed),
                attempt_id="a", data_origin="mac-docker", evaluation_dir=root,
            )
            self.assertFalse(mismatched["eligible"])

    def _write_success(self, root: Path, frozen: dict[str, object], value: object) -> None:
        for mode in ("reference", "silicon"):
            case = root / mode
            case.mkdir(parents=True, exist_ok=True)
            (case / "E_slot.h5").write_bytes(b"field")
            (case / "solver.log").write_text("openEMS v0.0.35\n", encoding="utf-8")
        (root / "metrics.json").write_text(
            json.dumps({"metrics": {"mean_field_enhancement": value}}),
            encoding="utf-8",
        )
        (root / "result.json").write_text(json.dumps({
            "cases": {
                "reference": {
                    "logged_stopping_check_passed": True,
                    "solver_exit_code": 0,
                    "threads": 2,
                },
                "silicon": {
                    "logged_stopping_check_passed": True,
                    "solver_exit_code": 0,
                    "threads": 2,
                },
            },
            "input": frozen,
            "metrics": {"mean_field_enhancement": value},
            "objective": {
                "direction": "maximize",
                "name": "mean_field_enhancement",
                "units": "dimensionless",
                "value": value,
            },
            "optimization_ready": False,
            "schema_version": 1,
            "status": "completed_preliminary",
        }), encoding="utf-8")


    def test_schema_and_damaged_files_do_not_become_success(self) -> None:
        frozen = json.loads(BASELINE.read_text(encoding="utf-8"))
        request = single_request("fixture", frozen)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_success(root, frozen, 1.25)
            for schema in (None, 2, True):
                document = json.loads((root / "result.json").read_text(encoding="utf-8"))
                if schema is None:
                    document.pop("schema_version")
                else:
                    document["schema_version"] = schema
                (root / "result.json").write_text(json.dumps(document), encoding="utf-8")
                parsed = assess_single_result(
                    root / "result.json", frozen, 2, request,
                    attempt_id="a", data_origin="mac-docker", evaluation_dir=root,
                )
                self.assertFalse(parsed["eligible"])
                self.assertFalse(parsed["accepted"])
                self.assertFalse(parsed["trained"])
            (root / "result.json").write_text("{", encoding="utf-8")
            damaged = assess_single_result(
                root / "result.json", frozen, 2, request,
                attempt_id="a", data_origin="mac-docker", evaluation_dir=root,
            )
            self.assertFalse(damaged["parsed"])
            (root / "metrics.json").write_text("{", encoding="utf-8")
            self._write_success(root, frozen, 1.25)
            (root / "metrics.json").write_text("{", encoding="utf-8")
            metrics = assess_single_result(
                root / "result.json", frozen, 2, request,
                attempt_id="a", data_origin="mac-docker", evaluation_dir=root,
            )
            self.assertFalse(metrics["eligible"])
            self.assertIn("metrics.json", str(metrics["reason"]))

    def test_full_input_identity_rejects_hidden_changes(self) -> None:
        frozen = json.loads(BASELINE.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_success(root, frozen, 1.25)
            same = openems_local.compare_archived(frozen, root / "result.json")
            self.assertTrue(same["comparable"])
            self.assertIsInstance(same["difference"], float)
            self.assertTrue(same["no_approved_tolerance"])
            self.assertEqual(same["differences"], [])
            changes = {
                "material.silicon_relative_permittivity": (
                    "material",
                    "silicon_relative_permittivity",
                    1.0,
                ),
                "excitation.cutoff_frequency_hz": ("excitation", "cutoff_frequency_hz", 1.0),
                "sampling.z_fraction_of_height": ("sampling", "z_fraction_of_height", 0.1),
                "numerics.pml_cells": ("numerics", "pml_cells", 4),
                "geometry.rail_width_mm": ("geometry", "rail_width_mm", 2.5),
                "numerics.air_clearance_mm": ("numerics", "air_clearance_mm", 9.0),
                "sampling.x_edge_margin_mm": ("sampling", "x_edge_margin_mm", 0.5),
            }
            for label, (section, key, value) in changes.items():
                changed = json.loads(json.dumps(frozen))
                changed[section][key] = value
                report = openems_local.compare_archived(changed, root / "result.json")
                self.assertFalse(report["comparable"], label)
                entries = cast(list[dict[str, str]], report["differences"])
                archived = [item["path"] for item in entries if item["source"] == "archived"]
                current = [item["path"] for item in entries if item["source"] == "current"]
                self.assertIn(label, archived)
                self.assertIn(label, current)
                self.assertIsNone(report["difference"])
                self.assertIsNone(report["relative_difference"])
            (root / "result.json").write_text("{", encoding="utf-8")
            broken = openems_local.compare_archived(frozen, root / "result.json")
            self.assertFalse(broken["comparable"])
            self.assertIsNone(broken["difference"])

    def test_current_result_must_qualify_before_a_numeric_difference(self) -> None:
        frozen = json.loads(BASELINE.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_success(root, frozen, 1.25)
            document = json.loads((root / "result.json").read_text(encoding="utf-8"))
            document["input"]["material"]["silicon_relative_permittivity"] = 2.0
            (root / "result.json").write_text(json.dumps(document), encoding="utf-8")
            mismatched = openems_local.compare_archived(frozen, root / "result.json")
            self.assertFalse(mismatched["comparable"])
            self.assertIsNone(mismatched["difference"])
            self.assertIsNone(mismatched["relative_difference"])
            self.assertIsNone(mismatched["current_objective"])
            entries = cast(list[dict[str, str]], mismatched["differences"])
            self.assertIn(
                {"path": "material.silicon_relative_permittivity", "source": "current"},
                entries,
            )
            self.assertNotIn("archived", {item["source"] for item in entries})

            self._write_success(root, frozen, 1.25)
            document = json.loads((root / "result.json").read_text(encoding="utf-8"))
            document["schema_version"] = 2
            (root / "result.json").write_text(json.dumps(document), encoding="utf-8")
            schema = openems_local.compare_archived(frozen, root / "result.json")
            self.assertFalse(schema["comparable"])
            self.assertIsNone(schema["difference"])
            self.assertIn("schema_version", str(schema["reason"]))

            self._write_success(root, frozen, 1.25)
            document = json.loads((root / "result.json").read_text(encoding="utf-8"))
            document["status"] = "failed"
            document["objective"]["value"] = None
            (root / "result.json").write_text(json.dumps(document), encoding="utf-8")
            failed = openems_local.compare_archived(frozen, root / "result.json")
            self.assertFalse(failed["comparable"])
            self.assertIsNone(failed["difference"])
            self.assertIsNone(failed["relative_difference"])

            self._write_success(root, frozen, 1.25)
            document = json.loads((root / "result.json").read_text(encoding="utf-8"))
            document.pop("objective")
            (root / "result.json").write_text(json.dumps(document), encoding="utf-8")
            missing = openems_local.compare_archived(frozen, root / "result.json")
            self.assertFalse(missing["comparable"])
            self.assertIsNone(missing["difference"])


class CleanupTests(unittest.TestCase):
    def test_attach_failure_client_mismatch_and_unreachable_daemon(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "attach"
            docker = FakeDocker()
            docker.attach_error = True
            code = main(["smoke", "--output", str(output)], docker)
            launch = json.loads((output / "launch.json").read_text(encoding="utf-8"))
            self.assertEqual(code, 1)
            self.assertNotEqual(launch["status"], "running")
            self.assertEqual(docker.stopped, ["container-123"])
            self.assertNotIn("other-container", docker.stopped)
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "client"
            docker = FakeDocker()
            docker.client_code = 1
            code = main(["smoke", "--output", str(output)], docker)
            launch = json.loads((output / "launch.json").read_text(encoding="utf-8"))
            self.assertEqual(code, 1)
            self.assertTrue(launch["contradiction"])
            self.assertEqual(launch["client_exit"], 1)
            self.assertEqual(launch["container_exit"], 137)
            self.assertEqual(launch["status"], "failed")
            self.assertNotEqual(launch["cleanup"], "exited")
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "gone"
            docker = FakeDocker()
            docker.inspect_error = True
            code = main(["smoke", "--output", str(output)], docker)
            launch = json.loads((output / "launch.json").read_text(encoding="utf-8"))
            self.assertEqual(code, 1)
            self.assertEqual(launch["status"], "cleanup_unconfirmed")
            self.assertEqual(docker.stopped, [])
            self.assertEqual(docker.removed, [])
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "done"
            docker = FakeDocker()
            docker.daemon_running = False
            docker.daemon_exit = 0
            docker.bad_result = True
            code = main(["smoke", "--output", str(output)], docker)
            launch = json.loads((output / "launch.json").read_text(encoding="utf-8"))
            self.assertEqual(code, 1)
            self.assertEqual(docker.stopped, [])
            self.assertEqual(launch["status"], "failed")
            self.assertFalse(launch["bridge"]["accepted"])
            self.assertFalse(launch["bridge"]["trained"])

    def test_inspect_timeout_does_not_escape_or_remove(self) -> None:
        self._assert_terminal_cleanup(
            {"inspect_timeout": "first"},
            status="cleanup_unconfirmed",
            stopped=[],
            removed=[],
            error_part="inspect failed",
        )

    def test_post_stop_inspect_timeout_keeps_the_container(self) -> None:
        self._assert_terminal_cleanup(
            {"inspect_timeout": "second"},
            status="cleanup_unconfirmed",
            stopped=["container-123"],
            removed=[],
            error_part="inspect failed after stop",
        )

    def test_attach_wait_io_error_still_settles_once(self) -> None:
        self._assert_terminal_cleanup(
            {"hang": True, "wait_error": True},
            status="failed",
            stopped=["container-123"],
            removed=["container-123"],
            error_part="injected attach wait I/O error",
        )
        self._assert_terminal_cleanup(
            {"hang": True, "wait_error": True, "inspect_timeout": "first"},
            status="cleanup_unconfirmed",
            stopped=[],
            removed=[],
            error_part="injected attach wait I/O error",
            cleanup_error_part="inspect failed",
        )

    def test_progress_and_close_io_errors_still_settle(self) -> None:
        self._assert_terminal_cleanup(
            {"hang": True, "progress_error": True},
            status="failed",
            stopped=["container-123"],
            removed=["container-123"],
            error_part="Permission",
        )
        self._assert_terminal_cleanup(
            {"daemon_running": False, "daemon_exit": 0, "close_error": True},
            status="failed",
            stopped=[],
            removed=["container-123"],
            error_part="injected handle close I/O error",
        )

    def _assert_terminal_cleanup(
        self,
        flags: dict[str, object],
        *,
        status: str,
        stopped: list[str],
        removed: list[str],
        error_part: str,
        cleanup_error_part: str | None = None,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "case"
            docker = FakeDocker()
            for key, value in flags.items():
                setattr(docker, key, value)
            code = main(["smoke", "--output", str(output)], docker)
            stdout = output / "stdout.log"
            if stdout.is_file():
                stdout.chmod(0o644)
            launch = json.loads((output / "launch.json").read_text(encoding="utf-8"))
            self.assertEqual(code, 1)
            self.assertEqual(launch["status"], status)
            self.assertNotEqual(launch["status"], "running")
            self.assertIn("ended_at", launch)
            self.assertIn(error_part, str(launch["error"]))
            self.assertEqual(docker.stopped, stopped)
            self.assertEqual(docker.removed, removed)
            self.assertEqual(launch["cleanup"] == "terminal", status == "failed")
            if cleanup_error_part is None:
                self.assertIsNone(launch["cleanup_error"])
            else:
                self.assertIn(cleanup_error_part, str(launch["cleanup_error"]))
                self.assertIn(error_part, str(launch["error"]))

    def test_signals_settle_the_owned_container_once(self) -> None:
        for name in ("SIGTERM", "SIGINT"):
            with self.subTest(signal_name=name):
                self._signal_child(name)

    def _signal_child(self, signal_name: str) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = root / "child.py"
            script.write_text(
                "import json, sys, time\n"
                "from pathlib import Path\n"
                "sys.path[:0] = [sys.argv[1], sys.argv[2]]\n"
                "import openems_local\n"
                "class Docker:\n"
                "    def __init__(self):\n"
                "        self.stopped = []\n"
                "        self.running = True\n"
                "    def inspect_container(self, container_id):\n"
                "        status = 'running' if self.running else 'exited'\n"
                "        code = None if self.running else 143\n"
                "        return {'running': self.running, 'status': status, 'exit_code': code}\n"
                "    def stop(self, container_id):\n"
                "        self.stopped.append(container_id)\n"
                "        self.running = False\n"
                "        return 'stopped'\n"
                "    def remove(self, container_id):\n"
                "        return 'removed'\n"
                "    def open_attach(self, container_id, stdout_path, stderr_path):\n"
                "        class Handle:\n"
                "            def poll(self):\n"
                "                return None\n"
                "            def wait(self, timeout):\n"
                "                time.sleep(min(timeout, 0.05))\n"
                "                raise __import__('subprocess').TimeoutExpired('docker', timeout)\n"
                "            def close(self):\n"
                "                return None\n"
                "        return Handle()\n"
                "docker = Docker()\n"
                "Path(sys.argv[3]).write_text('ready', encoding='utf-8')\n"
                "stdout = Path(sys.argv[4])\n"
                "stderr = Path(sys.argv[5])\n"
                "deadline = time.monotonic() + 30\n"
                "outcome = openems_local.follow(\n"
                "    docker, 'owned', stdout, stderr, deadline, 60)\n"
                "Path(sys.argv[6]).write_text(json.dumps({'stopped': docker.stopped,"
                " 'signal': outcome['signal'], 'cleanup': outcome['cleanup']}))\n",
                encoding="utf-8",
            )
            proc = subprocess.Popen(
                [
                    sys.executable,
                    str(script),
                    str(ROOT / "scripts"),
                    str(ROOT / "optimization"),
                    str(root / "ready"),
                    str(root / "stdout.log"),
                    str(root / "stderr.log"),
                    str(root / "result.json"),
                ]
            )
            deadline = time.monotonic() + 10
            while not (root / "ready").is_file():
                if proc.poll() is not None or time.monotonic() > deadline:
                    self.fail("signal child exited before ready")
                time.sleep(0.05)
            proc.send_signal(signal.SIGTERM if signal_name == "SIGTERM" else signal.SIGINT)
            proc.wait(timeout=5)
            saved = json.loads((root / "result.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["stopped"], ["owned"])
            self.assertEqual(saved["signal"], signal_name)
            self.assertEqual(saved["cleanup"], "terminal")


class LiveContainerTests(unittest.TestCase):
    def test_linux_container_rejects_threads_above_the_quota(self) -> None:
        docker = openems_local.RealDocker()
        try:
            image = docker.image("rydberg-openems:arm64")
        except (openems_local.CommandError, OSError, json.JSONDecodeError):
            self.skipTest("rydberg-openems:arm64 is not available")
        image_id = cast(str, image["Id"])
        code, stdout, stderr = docker.diagnostic(image_id, ROOT)
        parsed = openems_local.parse_diagnostic(stdout)
        if code != 0:
            self.fail(stderr)
        self.assertEqual(parsed["cgroup"], 2)
        self.assertEqual(parsed["budget_guard"], "rejected")
        self.assertIsInstance(parsed["affinity"], int)
        self.assertTrue(parsed.get("packages_ok"))

    def test_sleep_container_stop_uses_only_its_own_id(self) -> None:
        docker = openems_local.RealDocker()
        name = f"rydberg-cleanup-{time.strftime('%H%M%S')}"
        try:
            created = docker.create([
                "docker", "create", "--name", name,
                "--label", "rydberg.role=cleanup-test",
                "rydberg-openems:arm64", "sleep", "60",
            ])
        except (openems_local.CommandError, OSError):
            self.skipTest("Docker image is not available for a sleep container")
        started = subprocess.run(["docker", "start", created], check=False, capture_output=True)
        if started.returncode != 0:
            docker.remove(created)
            self.skipTest("sleep container did not start")
        view = docker.inspect_container(created)
        self.assertTrue(view["running"])
        self.assertEqual(docker.stop(created), "stopped")
        after = docker.inspect_container(created)
        self.assertFalse(after["running"])
        self.assertEqual(docker.remove(created), "removed")


if __name__ == "__main__":
    unittest.main()
