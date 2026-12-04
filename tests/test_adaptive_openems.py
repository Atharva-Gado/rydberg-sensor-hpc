"""OpenEMS stage wrapper, report regeneration, and CLI checks."""

from __future__ import annotations

import csv
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Mapping, Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

from adaptive.contract import BASELINE_CONFIG_SHA256  # noqa: E402
from adaptive.errors import CampaignError, PreflightError, ResultRejected  # noqa: E402
from adaptive.openems_adapter import (  # noqa: E402
    CommandResult,
    SubprocessExecutor,
    evaluate_request,
    plan_commands,
    run_staged_evaluation,
    tell_envelope,
)
from adaptive.report import assert_comparable, write_report  # noqa: E402
from adaptive.simulator import run_simulation  # noqa: E402
from adaptive.state import ask, create_campaign, open_campaign, reconcile, status, tell  # noqa: E402
from adaptive.synthetic import BRANIN_DEFINITION  # noqa: E402

BASELINE = ROOT / "configs" / "slot_baseline.json"


class StubExecutor:
    def __init__(self, mode: str = "ok") -> None:
        self.mode = mode
        self.calls: list[list[str]] = []
        self.bin_dir = Path(tempfile.mkdtemp())
        script = self.bin_dir / "openEMS"
        script.write_text(
            "#!/bin/sh\n"
            "mode=${STUB_OPENEMS_MODE:-ok}\n"
            'if [ "$mode" = fail ]; then exit 1; fi\n'
            'if [ "$mode" = timeout ]; then sleep 5; exit 0; fi\n'
            "touch E_slot.h5\n"
            "exit 0\n",
            encoding="utf-8",
        )
        script.chmod(script.stat().st_mode | stat.S_IEXEC)

    def run(
        self,
        argv: Sequence[str],
        cwd: str | None,
        env: Mapping[str, str] | None,
        timeout: float | None,
    ) -> CommandResult:
        del timeout
        arguments = [str(item) for item in argv]
        self.calls.append(arguments)
        text = " ".join(arguments)
        if "prepare_slot.py" in text:
            completed = subprocess.run(
                arguments,
                cwd=cwd,
                capture_output=True,
                text=True,
                check=False,
            )
            return CommandResult(completed.returncode, completed.stdout, completed.stderr)
        if "build_slot('" in text:
            prepared = text.split("build_slot('", 1)[1].split("')", 1)[0]
            for name in ("reference", "silicon"):
                case = Path(prepared) / name
                case.mkdir(parents=True, exist_ok=True)
                (case / "slot.xml").write_text("<slot/>", encoding="utf-8")
            return CommandResult(0, "", "")
        if "run_slot.py" in text:
            run_env = os.environ.copy()
            if env:
                run_env.update(env)
            run_env["PATH"] = str(self.bin_dir) + os.pathsep + run_env.get("PATH", "")
            run_env["SLURM_CPUS_PER_TASK"] = "2"
            # The merged runner requires a Slurm job id. This stub allocation
            # lets the injected solver proceed; it is not a real job.
            run_env.setdefault("SLURM_JOB_ID", "fixture-allocation")
            if self.mode == "fail_reference" and any("reference" in item for item in arguments):
                run_env["STUB_OPENEMS_MODE"] = "fail"
            if self.mode == "timeout":
                run_env["STUB_OPENEMS_MODE"] = "timeout"
            completed = subprocess.run(
                arguments,
                cwd=cwd,
                env=run_env,
                capture_output=True,
                text=True,
                check=False,
            )
            return CommandResult(completed.returncode, completed.stdout, completed.stderr)
        if "compare_slot('" in text:
            output = text.rsplit(", '", 1)[1].split("')", 1)[0]
            payload = {
                "metrics": {
                    "field_cv": 0.2,
                    "mean_field_enhancement": 1.5,
                },
                "optimization_ready": False,
                "schema_version": 1,
                "status": "postprocessed_preliminary",
            }
            Path(output).write_text(json.dumps(payload), encoding="utf-8")
            Path(output + ".mat").write_bytes(b"stub")
            return CommandResult(0, "", "")
        return CommandResult(1, "", "unexpected command")


class _RecordingExecutor:
    def __init__(self, mode: str) -> None:
        self.mode = mode
        self.calls: list[list[str]] = []

    def run(
        self,
        argv: Sequence[str],
        cwd: str | None,
        env: Mapping[str, str] | None,
        timeout: float | None,
    ) -> CommandResult:
        del env, timeout
        arguments = [str(item) for item in argv]
        self.calls.append(arguments)
        text = " ".join(arguments)
        if "prepare_slot.py" in text:
            completed = subprocess.run(
                arguments,
                cwd=cwd,
                capture_output=True,
                text=True,
                check=False,
            )
            return CommandResult(completed.returncode, completed.stdout, completed.stderr)
        if "build_slot('" in text:
            prepared = text.split("build_slot('", 1)[1].split("')", 1)[0]
            for name in ("reference", "silicon"):
                case = Path(prepared) / name
                case.mkdir(parents=True, exist_ok=True)
                (case / "slot.xml").write_text("<slot/>", encoding="utf-8")
            return CommandResult(0, "", "")
        if self.mode == "timeout_expired" and "run_slot.py" in text:
            raise subprocess.TimeoutExpired(cmd=arguments, timeout=1)
        if self.mode == "contradictory" and "run_slot.py" in text and cwd is not None:
            payload = {
                "convergence_checked": False,
                "schema_version": 1,
                "solver_exit_code": 0,
                "status": "completed_unchecked",
            }
            Path(cwd, "execution.json").write_text(json.dumps(payload), encoding="utf-8")
            return CommandResult(17, "", "nonzero exit")
        return CommandResult(0, "", "")


def _comparison_row(data_class: str) -> dict[str, object]:
    return {
        "budget": 2,
        "data_class": data_class,
        "duration_model": "equal",
        "duration_seed": 1,
        "evaluator": "branin",
        "objective_definition": "a",
        "pool_size": 4,
        "problem": "branin",
        "table_digest": "1",
        "timing_basis": "simulator_logical",
        "warmup": 1,
    }


def _baseline_copy(path: Path) -> Path:
    path.write_text(BASELINE.read_text(encoding="utf-8"), encoding="utf-8")
    return path


def _openems_config(campaign_id: str) -> dict[str, object]:
    return {
        "approved": True,
        "baseline_config": str(BASELINE),
        "bo": {"chunk_size": 4, "fit_maxiter": 5, "mc_samples": 4, "torch_threads": 1},
        "budget": 1,
        "campaign_id": campaign_id,
        "concurrency": 1,
        "data_class": "OPENEMS_VALIDATED",
        "domain": {
            "approved": True,
            "variables": [{"lower": 0.5, "name": "slot_gap_mm", "unit": "mm", "upper": 0.75}],
        },
        "environment_profile": {"real_execution_enabled": False},
        "evaluator": "openems",
        "notes": "software contract fixture",
        "objective_definition": "Maximize mean_field_enhancement.",
        "objective_name": "mean_field_enhancement",
        "on_model_error": "pause",
        "policy": "sobol_fixed",
        "pool_size": 2,
        "resources": {"threads_per_evaluation": 2, "timeout_seconds": 30},
        "schema_version": 1,
        "seed": 0,
        "warmup": 1,
    }


def profile() -> dict[str, object]:
    return {
        "container_image": None,
        "container_runtime": None,
        "host_octave": "octave",
        "host_python": sys.executable,
        "threads": 2,
        "timeout_seconds": 30,
    }


class OpenEMSTests(unittest.TestCase):
    def tearDown(self) -> None:
        # Stub executors create temp bin dirs; the tests remove their own.
        return

    def test_candidate_reaches_params_and_baseline_is_unchanged(self) -> None:
        before = hashlib.sha256(BASELINE.read_bytes()).hexdigest()
        self.assertEqual(before, BASELINE_CONFIG_SHA256)
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "case"
            executor = StubExecutor()
            # 0.75 mm is a software propagation fixture, not an approved search bound.
            result = run_staged_evaluation(
                baseline_path=BASELINE,
                geometry={"slot_gap_mm": 0.75},
                work_dir=work,
                profile=profile(),
                executor=executor,
                allow_execution=True,
                env_overrides={"SLURM_CPUS_PER_TASK": "2"},
            )
            params = (work / "prepared" / "params.m").read_text(encoding="utf-8")
            stored = json.loads((work / "prepared" / "input.json").read_text(encoding="utf-8"))
            self.assertIn("gap = 0.75", params)
            self.assertEqual(stored["geometry"]["slot_gap_mm"], 0.75)
            self.assertEqual(hashlib.sha256(BASELINE.read_bytes()).hexdigest(), before)
            joined = "\n".join(" ".join(call) for call in executor.calls)
            self.assertIn("build_slot(", joined)
            self.assertNotIn("slot_case.m", joined)
            self.assertLess(joined.index("reference"), joined.index("silicon"))
            self.assertIn("compare_slot(", joined)
            self.assertIsNone(result["objective_value"])
            self.assertFalse(result["optimization_ready"])
            self.assertEqual(result["data_class"], "OPENEMS_PRELIMINARY")
            self.assertEqual(result["reference_status"], "completed_unchecked")
            self.assertNotEqual(result["reference_status"], "timeout")

    def test_failure_skips_extraction_and_timeout_is_distinct(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            failed = StubExecutor("fail_reference")
            result = run_staged_evaluation(
                baseline_path=BASELINE,
                geometry={"slot_gap_mm": 0.75},
                work_dir=Path(tmp) / "failed",
                profile=profile(),
                executor=failed,
                allow_execution=True,
            )
            joined = "\n".join(" ".join(call) for call in failed.calls)
            self.assertNotIn("compare_slot(", joined)
            self.assertIn("reference", joined)
            self.assertIn("silicon", joined)
            self.assertEqual(result["reference_status"], "solver_failed")
            timed = StubExecutor("timeout")
            timed_profile = profile()
            timed_profile["timeout_seconds"] = 1
            timed_result = run_staged_evaluation(
                baseline_path=BASELINE,
                geometry={"slot_gap_mm": 0.75},
                work_dir=Path(tmp) / "timeout",
                profile=timed_profile,
                executor=timed,
                allow_execution=True,
            )
            self.assertEqual(timed_result["reference_status"], "timeout")
            self.assertTrue(timed_result["timed_out"])
            self.assertEqual(timed_result["timeout_source"], "execution_record")
            self.assertNotEqual(timed_result["reference_status"], "completed_unchecked")
            timed_calls = "\n".join(" ".join(call) for call in timed.calls)
            self.assertNotIn("silicon", timed_calls)

    def test_contradictory_exit_and_outer_timeout_do_not_extract(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            contradictory = _RecordingExecutor(mode="contradictory")
            result = run_staged_evaluation(
                baseline_path=BASELINE,
                geometry={"slot_gap_mm": 0.75},
                work_dir=Path(tmp) / "contradictory",
                profile=profile(),
                executor=contradictory,
                allow_execution=True,
            )
            self.assertEqual(result["reference_status"], "contradictory_execution")
            self.assertIsNone(result["objective_value"])
            joined_calls = "\n".join(" ".join(call) for call in contradictory.calls)
            self.assertNotIn("compare_slot(", joined_calls)
            self.assertNotIn("silicon", joined_calls)
            self.assertIn("nonzero exit", str(result["reason"]))
            expired = _RecordingExecutor(mode="timeout_expired")
            expired_result = run_staged_evaluation(
                baseline_path=BASELINE,
                geometry={"slot_gap_mm": 0.75},
                work_dir=Path(tmp) / "expired",
                profile=profile(),
                executor=expired,
                allow_execution=True,
            )
            self.assertEqual(expired_result["status"], "timeout")
            self.assertTrue(expired_result["timed_out"])
            self.assertIsNone(expired_result["objective_value"])
            joined = "\n".join(" ".join(call) for call in expired.calls)
            self.assertNotIn("compare_slot(", joined)
            self.assertNotIn("silicon", joined)

    def test_container_solver_uses_guest_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "eval"
            container = profile()
            container["container_runtime"] = "apptainer"
            container["container_image"] = "octave.sif"
            container["container_python"] = "python3"
            container["container_octave"] = "octave"
            container["bind_mounts"] = [
                [str(ROOT), "/work"],
                [str(ROOT / "scripts"), "/py"],
                [tmp, "/cases"],
            ]
            commands = plan_commands(
                baseline_path=BASELINE,
                geometry={"slot_gap_mm": 0.5},
                work_dir=work,
                profile=container,
            )
            solver = next(command for command in commands if command.stage == "run_reference")
            argv = list(solver.argv)
            self.assertEqual(argv[0], "apptainer")
            self.assertIn("python3", argv)
            self.assertNotIn(sys.executable, argv)
            joined = " ".join(argv)
            self.assertIn("/py/run_slot.py", joined)
            self.assertIn("/cases/", joined)
            self.assertNotIn(str(ROOT / "scripts" / "run_slot.py"), joined)
            self.assertNotIn(str(work), joined)
            self.assertFalse(work.exists())
            other = dict(container)
            other["bind_mounts"] = [["/lab/work", "/work"]]
            with self.assertRaises(PreflightError):
                plan_commands(
                    baseline_path=BASELINE,
                    geometry={"slot_gap_mm": 0.5},
                    work_dir=Path("/lab/work-other/case"),
                    profile=other,
                )
            malformed = dict(container)
            malformed["bind_mounts"] = [["/lab/work"]]
            with self.assertRaises(PreflightError):
                plan_commands(
                    baseline_path=BASELINE,
                    geometry={"slot_gap_mm": 0.5},
                    work_dir=work,
                    profile=malformed,
                )

    def test_injected_bridge_consumes_a_preliminary_attempt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "bridge"
            campaign = create_campaign(
                {
                    "approved": True,
                    "baseline_config": str(BASELINE),
                    "bo": {"chunk_size": 4, "fit_maxiter": 5, "mc_samples": 4, "torch_threads": 1},
                    "budget": 2,
                    "campaign_id": "bridge",
                    "concurrency": 1,
                    "data_class": "OPENEMS_VALIDATED",
                    "domain": {
                        "approved": True,
                        "variables": [
                            {"lower": 0.5, "name": "slot_gap_mm", "unit": "mm", "upper": 0.75}
                        ],
                    },
                    "environment_profile": {
                        "real_execution_enabled": False,
                    },
                    "evaluator": "openems",
                    "notes": "software contract fixture, not an approved physical search",
                    "objective_definition": "Maximize mean_field_enhancement.",
                    "objective_name": "mean_field_enhancement",
                    "on_model_error": "pause",
                    "policy": "sobol_fixed",
                    "pool_size": 2,
                    "resources": {"threads_per_evaluation": 2, "timeout_seconds": 30},
                    "schema_version": 1,
                    "seed": 0,
                    "warmup": 1,
                },
                root,
            )
            request = ask(campaign, 1)[0]
            stage = evaluate_request(
                request=request,
                campaign_root=root,
                baseline_path=BASELINE,
                work_dir=Path(tmp) / "case",
                profile=profile(),
                executor=StubExecutor(),
                allow_execution=True,
            )
            recorded = tell(campaign, tell_envelope(request, stage))
            self.assertEqual(recorded["kind"], "ineligible")
            self.assertIsNone(recorded["accepted_objective"])
            current = status(campaign)
            self.assertEqual(current["pending"], 0)
            self.assertEqual(current["ineligible"], 1)
            self.assertEqual(current["accepted"], 0)
            self.assertIsNone(current["best_objective"])
            self.assertEqual(len(ask(campaign, 1)), 1)
            unrelated = tell_envelope(request, stage)
            unrelated["data_class"] = "DOCUMENT_EXAMPLE"
            unrelated["request_id"] = request["request_id"]
            self.assertEqual(ask(open_campaign(root), 1), [])
            # The second reservation is still pending; a wrong class must not close it.
            second = [
                item
                for item in json.loads((root / "snapshot.json").read_text())["requests"]
                if item["state"] == "pending"
            ][0]
            unrelated["request_id"] = second["request_id"]
            unrelated["candidate_id"] = second["candidate_id"]
            unrelated["input_digest"] = second["input_digest"]
            unrelated["parameters"] = second["parameters"]
            with self.assertRaises(ResultRejected):
                tell(open_campaign(root), unrelated)
            self.assertEqual(status(open_campaign(root))["pending"], 1)

    def test_plan_is_side_effect_free_and_rejects_quotes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "not created"
            commands = plan_commands(
                baseline_path=BASELINE,
                geometry={"slot_gap_mm": 0.5},
                work_dir=missing,
                profile=profile(),
            )
            self.assertFalse(missing.exists())
            build = next(command for command in commands if command.stage == "build_slot")
            self.assertIn("build_slot(", " ".join(build.argv))
            self.assertNotIn("slot_case.m", " ".join(build.argv))
            with self.assertRaises(PreflightError):
                plan_commands(
                    baseline_path=BASELINE,
                    geometry={"slot_gap_mm": 0.5},
                    work_dir=Path("/tmp/bad'path"),
                    profile=profile(),
                )
            with self.assertRaises(PreflightError):
                plan_commands(
                    baseline_path=BASELINE,
                    geometry={"not_a_geometry_key": 1.0},
                    work_dir=missing,
                    profile=profile(),
                )
            spaced = plan_commands(
                baseline_path=BASELINE,
                geometry={"slot_gap_mm": 0.5},
                work_dir=Path("/tmp/adaptive search/case"),
                profile=profile(),
            )
            self.assertIn("adaptive search", " ".join(spaced[1].argv))
            self.assertFalse(Path("/tmp/adaptive search/case").exists())

    def test_dry_run_cli_does_not_create_a_directory(self) -> None:
        env = os.environ.copy()
        env.pop("PYTHONPATH", None)
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "plan space"
            completed = subprocess.run(
                [
                    sys.executable,
                    "scripts/adaptive_search.py",
                    "openems-plan",
                    "--baseline",
                    "configs/slot_baseline.json",
                    "--geometry",
                    "slot_gap_mm=0.5",
                    "--work-dir",
                    str(work),
                    "--timeout-seconds",
                    "30",
                ],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertIn("build_slot(", completed.stdout)
            self.assertNotIn("slot_case.m", completed.stdout)
            self.assertIn("prepare_called=no", completed.stdout)
            self.assertFalse(work.exists())
            disabled = subprocess.run(
                [sys.executable, "scripts/adaptive_search.py", "openems-execute"],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(disabled.returncode, 2)
            self.assertIn("disabled", disabled.stderr)


class RequestBindingTests(unittest.TestCase):
    def test_unrelated_stage_does_not_release_the_other_reservation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "bound"
            campaign = create_campaign(
                {
                    "approved": True,
                    "baseline_config": str(BASELINE),
                    "bo": {"chunk_size": 4, "fit_maxiter": 5, "mc_samples": 4, "torch_threads": 1},
                    "budget": 2,
                    "campaign_id": "bound",
                    "concurrency": 1,
                    "data_class": "OPENEMS_VALIDATED",
                    "domain": {
                        "approved": True,
                        "variables": [
                            {"lower": 0.5, "name": "slot_gap_mm", "unit": "mm", "upper": 0.75}
                        ],
                    },
                    "environment_profile": {"real_execution_enabled": False},
                    "evaluator": "openems",
                    "notes": "software contract fixture",
                    "objective_definition": "Maximize mean_field_enhancement.",
                    "objective_name": "mean_field_enhancement",
                    "on_model_error": "pause",
                    "policy": "sobol_fixed",
                    "pool_size": 2,
                    "resources": {"threads_per_evaluation": 2, "timeout_seconds": 30},
                    "schema_version": 1,
                    "seed": 0,
                    "warmup": 1,
                },
                root,
            )
            first = ask(campaign, 1)[0]
            other = create_campaign(
                {
                    "approved": True,
                    "baseline_config": str(BASELINE),
                    "bo": {"chunk_size": 4, "fit_maxiter": 5, "mc_samples": 4, "torch_threads": 1},
                    "budget": 1,
                    "campaign_id": "other",
                    "concurrency": 1,
                    "data_class": "OPENEMS_VALIDATED",
                    "domain": {
                        "approved": True,
                        "variables": [
                            {"lower": 0.5, "name": "slot_gap_mm", "unit": "mm", "upper": 0.75}
                        ],
                    },
                    "environment_profile": {"real_execution_enabled": False},
                    "evaluator": "openems",
                    "notes": "software contract fixture",
                    "objective_definition": "Maximize mean_field_enhancement.",
                    "objective_name": "mean_field_enhancement",
                    "on_model_error": "pause",
                    "policy": "sobol_fixed",
                    "pool_size": 2,
                    "resources": {"threads_per_evaluation": 2, "timeout_seconds": 30},
                    "schema_version": 1,
                    "seed": 1,
                    "warmup": 1,
                },
                Path(tmp) / "other",
            )
            second = ask(other, 1)[0]
            stage = evaluate_request(
                request=first,
                campaign_root=root,
                baseline_path=BASELINE,
                work_dir=Path(tmp) / "case",
                profile=profile(),
                executor=StubExecutor(),
                allow_execution=True,
            )
            stored = json.loads(
                (Path(tmp) / "case" / "prepared" / "input.json").read_text(encoding="utf-8")
            )
            from adaptive.serialize import expect_dict

            parameters = expect_dict(first["parameters"], "parameters")
            self.assertEqual(stored["geometry"]["slot_gap_mm"], parameters["slot_gap_mm"])
            with self.assertRaises(ResultRejected):
                tell_envelope(second, stage)
            self.assertEqual(status(other)["pending"], 1)
            self.assertEqual(status(campaign)["pending"], 1)

    def test_changed_model_or_resources_do_not_run_or_release_the_slot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "frozen"
            campaign = create_campaign(_openems_config("frozen"), root)
            request = ask(campaign, 1)[0]
            executor = StubExecutor()

            def reject(baseline: Path, execution_profile: dict[str, object], name: str) -> None:
                work = Path(tmp) / name
                with self.assertRaises(PreflightError):
                    evaluate_request(
                        request=request,
                        campaign_root=root,
                        baseline_path=baseline,
                        work_dir=work,
                        profile=execution_profile,
                        executor=executor,
                        allow_execution=True,
                    )
                self.assertFalse(work.exists())
                self.assertEqual(status(campaign)["pending"], 1)

            material = _baseline_copy(Path(tmp) / "material.json")
            body = json.loads(material.read_text(encoding="utf-8"))
            body["material"]["silicon_relative_permittivity"] = 3.0
            material.write_text(json.dumps(body), encoding="utf-8")
            reject(material, profile(), "material")

            threads = _baseline_copy(Path(tmp) / "threads.json")
            body = json.loads(threads.read_text(encoding="utf-8"))
            body["numerics"]["threads"] = 4
            threads.write_text(json.dumps(body), encoding="utf-8")
            four_threads = profile()
            four_threads["threads"] = 4
            reject(threads, four_threads, "threads")

            frequency = _baseline_copy(Path(tmp) / "frequency.json")
            body = json.loads(frequency.read_text(encoding="utf-8"))
            body["excitation"]["center_frequency_hz"] = 1
            body["numerics"]["mesh_step_mm"] = 1.0
            frequency.write_text(json.dumps(body), encoding="utf-8")
            reject(frequency, profile(), "numerics")

            other_timeout = profile()
            other_timeout["timeout_seconds"] = 9
            reject(BASELINE, other_timeout, "timeout")
            self.assertEqual(executor.calls, [])

            relocated = Path(tmp) / "elsewhere" / "slot_baseline.json"
            relocated.parent.mkdir()
            shutil.copyfile(BASELINE, relocated)
            stage = evaluate_request(
                request=request,
                campaign_root=root,
                baseline_path=relocated,
                work_dir=Path(tmp) / "relocated",
                profile=profile(),
                executor=executor,
                allow_execution=True,
            )
            stored = json.loads(
                (Path(tmp) / "relocated" / "prepared" / "input.json").read_text(encoding="utf-8")
            )
            self.assertEqual(stored["material"]["silicon_relative_permittivity"], 11.7)
            self.assertEqual(stored["numerics"]["threads"], 2)
            self.assertEqual(status(campaign)["pending"], 1)
            recorded = tell(campaign, tell_envelope(request, stage))
            self.assertEqual(recorded["kind"], "ineligible")
            self.assertEqual(status(campaign)["pending"], 0)

    def test_launch_error_contradictory_and_compare_timeout_keep_their_text(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            class Broken(StubExecutor):
                def run(
                    self,
                    argv: Sequence[str],
                    cwd: str | None,
                    env: Mapping[str, str] | None,
                    timeout: float | None,
                ) -> CommandResult:
                    if argv and "run_slot.py" in " ".join(argv):
                        raise OSError("unique-launch-error")
                    return super().run(argv, cwd, env, timeout)

            broken = Broken()
            launched = run_staged_evaluation(
                baseline_path=BASELINE,
                geometry={"slot_gap_mm": 0.75},
                work_dir=Path(tmp) / "launch",
                profile=profile(),
                executor=broken,
                allow_execution=True,
            )
            self.assertEqual(launched["reference_status"], "launch_error")
            self.assertIn("unique-launch-error", str(launched["reason"]))
            self.assertNotIn("silicon", "\n".join(" ".join(call) for call in broken.calls))

            class CompareTimeout(StubExecutor):
                def run(
                    self,
                    argv: Sequence[str],
                    cwd: str | None,
                    env: Mapping[str, str] | None,
                    timeout: float | None,
                ) -> CommandResult:
                    if argv and "compare_slot" in " ".join(argv):
                        raise subprocess.TimeoutExpired(cmd=list(argv), timeout=1)
                    return super().run(argv, cwd, env, timeout)

            compared = run_staged_evaluation(
                baseline_path=BASELINE,
                geometry={"slot_gap_mm": 0.75},
                work_dir=Path(tmp) / "compare",
                profile=profile(),
                executor=CompareTimeout(),
                allow_execution=True,
            )
            self.assertEqual(compared["status"], "timeout")
            self.assertTrue(compared["timed_out"])
            self.assertIn("TimeoutExpired", str(compared["reason"]))

    def test_relative_plan_is_resolved_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            previous = Path.cwd()
            os.chdir(tmp)
            try:
                commands = plan_commands(
                    baseline_path=BASELINE,
                    geometry={"slot_gap_mm": 0.5},
                    work_dir=Path("relative-case"),
                    profile=profile(),
                )
            finally:
                os.chdir(previous)
            reference = next(command for command in commands if command.stage == "run_reference")
            prepared = (Path(tmp) / "relative-case" / "prepared" / "reference").resolve()
            self.assertEqual(reference.cwd, str(prepared))
            self.assertIn(str(prepared), reference.argv)
            relative = "relative-case/prepared/reference"
            self.assertFalse(any(item == relative for item in reference.argv))

    def test_timeout_collects_the_child_process_group(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "grandchild"
            parent = Path(tmp) / "parent.py"
            parent.write_text(
                "import os, sys, time\n"
                "from pathlib import Path\n"
                "marker = Path(sys.argv[1])\n"
                "pid = os.fork()\n"
                "if pid == 0:\n"
                "    time.sleep(0.35)\n"
                "    marker.write_text('alive')\n"
                "    os._exit(0)\n"
                "time.sleep(2)\n",
                encoding="utf-8",
            )
            result = SubprocessExecutor().run(
                [sys.executable, str(parent), str(marker)],
                None,
                None,
                0.12,
            )
            time_left = 0.5
            import time

            time.sleep(time_left)
            self.assertTrue(result.timed_out)
            self.assertFalse(marker.exists())

    def test_timeout_collects_a_resistant_child_and_an_early_leader_exit(self) -> None:
        import time

        with tempfile.TemporaryDirectory() as tmp:
            resistant = Path(tmp) / "resistant.py"
            resistant.write_text(
                "import signal, sys, time\n"
                "from pathlib import Path\n"
                "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                "time.sleep(0.8)\n"
                "Path(sys.argv[1]).write_text('survived')\n",
                encoding="utf-8",
            )
            parent = Path(tmp) / "parent.py"
            parent.write_text(
                "import subprocess, sys, time\n"
                "subprocess.Popen(\n"
                "    [sys.executable, sys.argv[1], sys.argv[2]],\n"
                "    stdout=subprocess.DEVNULL,\n"
                "    stderr=subprocess.DEVNULL,\n"
                ")\n"
                "time.sleep(2)\n",
                encoding="utf-8",
            )
            marker = Path(tmp) / "resistant-marker"
            unrelated = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(2)"],
            )
            try:
                result = SubprocessExecutor().run(
                    [sys.executable, str(parent), str(resistant), str(marker)],
                    None,
                    None,
                    0.12,
                )
                time.sleep(0.7)
                self.assertTrue(result.timed_out)
                self.assertIn("process group collected after timeout", result.stderr)
                self.assertFalse(marker.exists())
                self.assertIsNone(unrelated.poll())
            finally:
                unrelated.kill()
                unrelated.wait(timeout=1)

            early = Path(tmp) / "early.py"
            early.write_text(
                "import os, subprocess, sys\n"
                "subprocess.Popen(\n"
                "    [sys.executable, sys.argv[1], sys.argv[2]],\n"
                "    stdout=subprocess.DEVNULL,\n"
                "    stderr=subprocess.DEVNULL,\n"
                ")\n"
                "os._exit(0)\n",
                encoding="utf-8",
            )
            early_marker = Path(tmp) / "early-marker"
            early_result = SubprocessExecutor().run(
                [sys.executable, str(early), str(resistant), str(early_marker)],
                None,
                None,
                0.2,
            )
            time.sleep(0.7)
            self.assertFalse(early_result.timed_out)
            self.assertFalse(early_marker.exists())


class ReportTests(unittest.TestCase):
    def test_report_reruns_from_a_copy_and_rejects_mixed_classes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            study = Path(tmp) / "study"
            campaign_dir = study / "campaigns" / "branin-s0-sobol_fixed-dynamic-c1"
            campaign_dir.parent.mkdir(parents=True)
            create_campaign(
                {
                    "approved": True,
                    "bo": {"chunk_size": 4, "fit_maxiter": 5, "mc_samples": 4, "torch_threads": 1},
                    "budget": 2,
                    "campaign_id": "branin-s0-sobol_fixed-dynamic-c1",
                    "concurrency": 1,
                    "data_class": "SYNTHETIC",
                    "domain": {
                        "approved": True,
                        "variables": [
                            {"lower": -5.0, "name": "x1", "unit": "dimensionless", "upper": 10.0},
                            {"lower": 0.0, "name": "x2", "unit": "dimensionless", "upper": 15.0},
                        ],
                    },
                    "evaluator": "branin",
                    "notes": "SYNTHETIC",
                    "objective_definition": BRANIN_DEFINITION,
                    "objective_name": "negated_branin",
                    "on_model_error": "pause",
                    "policy": "sobol_fixed",
                    "pool_size": 4,
                    "resources": {"threads_per_evaluation": 1, "timeout_seconds": None},
                    "schema_version": 1,
                    "seed": 0,
                    "warmup": 1,
                },
                campaign_dir,
            )
            from adaptive.state import open_campaign

            run_simulation(
                open_campaign(campaign_dir),
                durations={f"c{index:04d}": 1.0 for index in range(4)},
                scheduling="dynamic",
                evaluate=lambda values: 0.2,
            )
            manifest = {
                "campaigns": [
                    {
                        "campaign_id": "branin-s0-sobol_fixed-dynamic-c1",
                        "comparison": "primary",
                        "concurrency": 1,
                        "duration_model": "equal",
                        "duration_seed": 1,
                        "host_seconds": 0.0,
                        "initial_wait": 0.0,
                        "policy": "sobol_fixed",
                        "problem": "branin",
                        "relative_path": "campaigns/branin-s0-sobol_fixed-dynamic-c1",
                        "scheduling": "dynamic",
                        "seed": 0,
                        "submit_time": 0.0,
                        "table_digest": json.loads((campaign_dir / "pool.json").read_text())[
                            "table_digest"
                        ],
                        "timing_basis": "simulator_logical",
                    }
                ],
                "label": "SYNTHETIC",
                "study_id": "tiny",
                "targets": {"branin": -1.0},
                "timing_basis": "simulator_logical",
            }
            (study / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            copied = Path(tmp) / "copied"
            shutil.copytree(study, copied)
            report = write_report(copied)
            self.assertTrue((report / "per_seed.csv").is_file())
            self.assertTrue((report / "best_branin_c1.png").is_file())
            text = (report / "summary.json").read_text(encoding="utf-8")
            self.assertIn("SYNTHETIC", text)
            with self.assertRaises(CampaignError):
                synthetic = _comparison_row("SYNTHETIC")
                physical = _comparison_row("OPENEMS_VALIDATED")
                assert_comparable([synthetic, physical], vary="policy")
            campaign_copy = copied / "campaigns" / "branin-s0-sobol_fixed-dynamic-c1"
            snapshot = (campaign_copy / "snapshot.json").read_bytes()
            provenance_path = campaign_copy / "provenance.json"
            provenance = json.loads(provenance_path.read_text(encoding="utf-8"))
            provenance["algorithm_source_digest"] = "0" * 64
            provenance_path.write_text(json.dumps(provenance), encoding="utf-8")
            historical = Path(tmp) / "historical"
            write_report(copied, historical)
            self.assertEqual((campaign_copy / "snapshot.json").read_bytes(), snapshot)
            summary_text = (historical / "summary.json").read_text(encoding="utf-8")
            self.assertIn("manifest_only", summary_text)

    def test_partial_and_unmatched_studies_are_not_aggregated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            study = Path(tmp) / "study"
            campaign_dir = study / "campaigns" / "partial"
            campaign_dir.parent.mkdir(parents=True)
            create_campaign(
                {
                    "approved": True,
                    "bo": {"chunk_size": 4, "fit_maxiter": 5, "mc_samples": 4, "torch_threads": 1},
                    "budget": 32,
                    "campaign_id": "partial",
                    "concurrency": 1,
                    "data_class": "SYNTHETIC",
                    "domain": {
                        "approved": True,
                        "variables": [
                            {"lower": -5.0, "name": "x1", "unit": "dimensionless", "upper": 10.0},
                            {"lower": 0.0, "name": "x2", "unit": "dimensionless", "upper": 15.0},
                        ],
                    },
                    "evaluator": "branin",
                    "notes": "SYNTHETIC",
                    "objective_definition": BRANIN_DEFINITION,
                    "objective_name": "negated_branin",
                    "on_model_error": "pause",
                    "policy": "sobol_fixed",
                    "pool_size": 32,
                    "resources": {"threads_per_evaluation": 1, "timeout_seconds": None},
                    "schema_version": 1,
                    "seed": 0,
                    "warmup": 1,
                },
                campaign_dir,
            )
            run_simulation(
                open_campaign(campaign_dir),
                durations={f"c{index:04d}": 1.0 for index in range(32)},
                scheduling="dynamic",
                evaluate=lambda _values: 1.0,
            )
            events = campaign_dir / "events.jsonl"
            lines = events.read_text(encoding="utf-8").splitlines()
            self.assertEqual(json.loads(lines[-1])["type"], "result")
            events.write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")
            snapshot = campaign_dir / "snapshot.json"
            snapshot.unlink()
            digest = json.loads((campaign_dir / "pool.json").read_text())["table_digest"]
            manifest = {
                "campaigns": [
                    {
                        "campaign_id": "partial",
                        "comparison": "primary",
                        "concurrency": 1,
                        "duration_high": 10,
                        "duration_low": 1,
                        "duration_model": "equal",
                        "duration_seed": 1,
                        "host_seconds": 0.0,
                        "policy": "sobol_fixed",
                        "problem": "branin",
                        "relative_path": "campaigns/partial",
                        "scheduling": "dynamic",
                        "seed": 0,
                        "submit_time": 0.0,
                        "table_digest": digest,
                        "timing_basis": "simulator_logical",
                    }
                ],
                "label": "SYNTHETIC",
                "study_id": "partial",
                "targets": {"branin": -1.0},
                "timing_basis": "simulator_logical",
            }
            (study / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            report = write_report(study, Path(tmp) / "report")
            self.assertFalse(snapshot.exists())
            text = (report / "per_seed.csv").read_text(encoding="utf-8")
            self.assertIn("partial", text)
            with (report / "per_seed.csv").open(encoding="utf-8") as handle:
                row = next(csv.DictReader(handle))
            self.assertEqual(row["issued"], "32")
            self.assertEqual(row["terminal"], "31")
            self.assertEqual(row["pending"], "1")
            self.assertEqual(row["state"], "running")
            self.assertEqual((report / "aggregate.csv").read_text(encoding="utf-8"), "")
            shutil.copy(
                ROOT / "configs" / "adaptive" / "synthetic_demo.json",
                study / "study_config.json",
            )
            covered = write_report(study, Path(tmp) / "covered")
            excluded = (covered / "excluded.csv").read_text(encoding="utf-8")
            self.assertIn("missing_campaign", excluded)
            self.assertEqual((covered / "aggregate.csv").read_text(encoding="utf-8"), "")
            summary = json.loads((covered / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["coverage"], "incomplete")

    def test_threads_and_duration_limits_must_match(self) -> None:
        left = _comparison_row("SYNTHETIC")
        right = _comparison_row("SYNTHETIC")
        left["threads_per_evaluation"] = 1
        right["threads_per_evaluation"] = 64
        left["duration_low"] = 1
        right["duration_low"] = 1
        left["duration_high"] = 10
        right["duration_high"] = 100
        left["timeout_seconds"] = None
        right["timeout_seconds"] = None
        with self.assertRaises(CampaignError):
            assert_comparable([left, right], vary="policy")

    def test_write_report_rejects_mismatched_resources_and_duplicate_events(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            study = Path(tmp) / "study"
            sobol = _finished_campaign(
                study / "campaigns" / "branin-s0-sobol_fixed-dynamic-c1",
                "branin-s0-sobol_fixed-dynamic-c1",
                "sobol_fixed",
                threads=1,
            )
            random = _finished_campaign(
                study / "campaigns" / "branin-s0-random_fixed-dynamic-c1",
                "branin-s0-random_fixed-dynamic-c1",
                "random_fixed",
                threads=64,
            )
            _write_manifest(study, [sobol, random])
            report = write_report(study, Path(tmp) / "threads")
            excluded = (report / "excluded.csv").read_text(encoding="utf-8")
            self.assertIn("cross_policy_identity", excluded)
            self.assertEqual((report / "aggregate.csv").read_text(encoding="utf-8"), "")
            ordinary = json.loads((report / "prefix_best.json").read_text(encoding="utf-8"))
            self.assertEqual(ordinary["rows"], [])

            capped = Path(tmp) / "capped"
            campaign = _finished_campaign(
                capped / "campaigns" / "branin-s0-sobol_fixed-dynamic-c2",
                "branin-s0-sobol_fixed-dynamic-c2",
                "sobol_fixed",
                threads=1,
                concurrency=2,
            )
            campaign["concurrency"] = 4
            _write_manifest(capped, [campaign])
            labeled = write_report(capped, Path(tmp) / "cap")
            cap_text = (labeled / "excluded.csv").read_text(encoding="utf-8")
            self.assertIn("concurrency", cap_text)
            with (labeled / "per_seed.csv").open(encoding="utf-8") as handle:
                cap_row = next(csv.DictReader(handle))
            self.assertEqual(cap_row["concurrency"], "2")

            duplicated = Path(tmp) / "duplicated"
            source = _finished_campaign(
                duplicated / "campaigns" / "branin-s0-sobol_fixed-dynamic-c1",
                "branin-s0-sobol_fixed-dynamic-c1",
                "sobol_fixed",
                threads=1,
            )
            events = duplicated / "campaigns" / "branin-s0-sobol_fixed-dynamic-c1" / "events.jsonl"
            lines = events.read_text(encoding="utf-8").splitlines()
            earlier = next(
                json.loads(line) for line in lines if json.loads(line).get("type") == "result"
            )
            last = json.loads(lines[-1])
            last["payload"] = earlier["payload"]
            lines[-1] = json.dumps(last, sort_keys=True, separators=(",", ":"))
            events.write_text("\n".join(lines) + "\n", encoding="utf-8")
            _write_manifest(duplicated, [source])
            replay = write_report(duplicated, Path(tmp) / "duplicate")
            with (replay / "per_seed.csv").open(encoding="utf-8") as handle:
                duplicate_row = next(csv.DictReader(handle))
            self.assertEqual(duplicate_row["state"], "invalid")
            self.assertNotEqual(duplicate_row["aggregate_eligible"], "True")

            reconciled = Path(tmp) / "reconciled"
            root = reconciled / "campaigns" / "branin-s0-sobol_fixed-dynamic-c1"
            root.parent.mkdir(parents=True)
            create_campaign(
                _campaign_payload("branin-s0-sobol_fixed-dynamic-c1", "sobol_fixed", 1, 1),
                root,
            )
            pending = ask(open_campaign(root), 1)[0]
            reconcile(open_campaign(root), str(pending["request_id"]), "fail", "clock missing")
            digest = json.loads((root / "pool.json").read_text(encoding="utf-8"))["table_digest"]
            _write_manifest(
                reconciled,
                [_manifest_row("branin-s0-sobol_fixed-dynamic-c1", "sobol_fixed", 1, str(digest))],
            )
            quiet = write_report(reconciled, Path(tmp) / "reconcile")
            with (quiet / "per_seed.csv").open(encoding="utf-8") as handle:
                quiet_row = next(csv.DictReader(handle))
            self.assertEqual(quiet_row["timing_computable"], "False")
            self.assertEqual(quiet_row["makespan_first_start_to_last_end"], "")

    def test_elapsed_curve_keeps_known_times_and_drops_unknown_clocks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            study = Path(tmp) / "study"
            mixed_id = "branin-s0-sobol_fixed-dynamic-c1"
            mixed = study / "campaigns" / mixed_id
            mixed.parent.mkdir(parents=True)
            create_campaign(_campaign_payload(mixed_id, "sobol_fixed", 1, 1), mixed)
            failed = ask(open_campaign(mixed), 1)[0]
            reconcile(open_campaign(mixed), str(failed["request_id"]), "fail", "clock missing")
            accepted = ask(open_campaign(mixed), 1)[0]
            tell(open_campaign(mixed), _synthetic_envelope(accepted, -1.25, known_time=1.0))
            unknown_id = "branin-s1-sobol_fixed-dynamic-c1"
            unknown = study / "campaigns" / unknown_id
            payload = _campaign_payload(unknown_id, "sobol_fixed", 1, 1)
            payload["seed"] = 1
            payload["budget"] = 2
            create_campaign(payload, unknown)
            timed = ask(open_campaign(unknown), 1)[0]
            tell(open_campaign(unknown), _synthetic_envelope(timed, -1.0, known_time=2.0))
            diagnostic = ask(open_campaign(unknown), 1)[0]
            tell(open_campaign(unknown), _synthetic_envelope(diagnostic, 5.0, known_time=None))
            rows = [
                _manifest_row(
                    mixed_id,
                    "sobol_fixed",
                    1,
                    str(
                        json.loads((mixed / "pool.json").read_text(encoding="utf-8"))[
                            "table_digest"
                        ]
                    ),
                ),
                _manifest_row(
                    unknown_id,
                    "sobol_fixed",
                    1,
                    str(
                        json.loads((unknown / "pool.json").read_text(encoding="utf-8"))[
                            "table_digest"
                        ]
                    ),
                ),
            ]
            rows[1]["seed"] = 1
            _write_manifest(study, rows)
            report = write_report(study, Path(tmp) / "report")
            series = json.loads((report / "prefix_best.json").read_text(encoding="utf-8"))["rows"]
            by_id = {row["campaign_id"]: row for row in series}
            mixed_row = by_id[mixed_id]
            self.assertEqual(mixed_row["elapsed_time"], [1.0])
            self.assertEqual(mixed_row["elapsed_best"], [-1.25])
            self.assertEqual(len(mixed_row["completion_best"]), len(mixed_row["completion_order"]))
            self.assertEqual(len(mixed_row["completion_best"]), 2)
            self.assertNotIn(0.0, mixed_row["elapsed_time"])
            unknown_row = by_id[unknown_id]
            self.assertEqual(unknown_row["elapsed_time"], [2.0])
            self.assertEqual(unknown_row["elapsed_best"], [-1.0])
            self.assertNotIn(5.0, unknown_row["elapsed_best"])
            self.assertNotIn(0.0, unknown_row["elapsed_time"])
            self.assertEqual(unknown_row["completion_best"][-1], 5.0)
            self.assertTrue((report / "best_time_branin_c1.png").is_file())


def _synthetic_envelope(
    request: dict[str, object],
    value: float,
    known_time: float | None,
) -> dict[str, object]:
    timestamps: dict[str, object]
    if known_time is None:
        timestamps = {"clock": "unknown"}
    else:
        timestamps = {"clock": "simulator_logical", "completed": known_time, "started": 0.0}
    return {
        "campaign_id": request["campaign_id"],
        "candidate_id": request["candidate_id"],
        "config_digest": request["config_digest"],
        "data_class": "SYNTHETIC",
        "input_digest": request["input_digest"],
        "objective_definition": request["objective_definition"],
        "objective_name": request["objective_name"],
        "objective_value": value,
        "optimization_ready": False,
        "parameters": request["parameters"],
        "request_id": request["request_id"],
        "schema_version": 1,
        "status": "completed",
        "timestamps": timestamps,
        "validation_state": "synthetic_exact",
    }


def _campaign_payload(
    campaign_id: str,
    policy: str,
    threads: int,
    concurrency: int,
) -> dict[str, object]:
    return {
        "approved": True,
        "bo": {"chunk_size": 4, "fit_maxiter": 5, "mc_samples": 4, "torch_threads": 1},
        "budget": 2,
        "campaign_id": campaign_id,
        "concurrency": concurrency,
        "data_class": "SYNTHETIC",
        "domain": {
            "approved": True,
            "variables": [
                {"lower": -5.0, "name": "x1", "unit": "dimensionless", "upper": 10.0},
                {"lower": 0.0, "name": "x2", "unit": "dimensionless", "upper": 15.0},
            ],
        },
        "evaluator": "branin",
        "notes": "SYNTHETIC",
        "objective_definition": BRANIN_DEFINITION,
        "objective_name": "negated_branin",
        "on_model_error": "pause",
        "policy": policy,
        "pool_size": 4,
        "resources": {"threads_per_evaluation": threads, "timeout_seconds": None},
        "schema_version": 1,
        "seed": 0,
        "warmup": concurrency,
    }


def _finished_campaign(
    root: Path,
    campaign_id: str,
    policy: str,
    *,
    threads: int,
    concurrency: int = 1,
) -> dict[str, object]:
    root.parent.mkdir(parents=True, exist_ok=True)
    create_campaign(_campaign_payload(campaign_id, policy, threads, concurrency), root)
    run_simulation(
        open_campaign(root),
        durations={f"c{index:04d}": 1.0 for index in range(4)},
        scheduling="dynamic",
        evaluate=lambda values: 0.2,
    )
    digest = json.loads((root / "pool.json").read_text(encoding="utf-8"))["table_digest"]
    return _manifest_row(campaign_id, policy, concurrency, str(digest))


def _manifest_row(
    campaign_id: str,
    policy: str,
    concurrency: int,
    digest: str,
) -> dict[str, object]:
    return {
        "campaign_id": campaign_id,
        "comparison": "primary",
        "concurrency": concurrency,
        "duration_model": "equal",
        "duration_seed": 1,
        "host_seconds": 0.0,
        "policy": policy,
        "problem": "branin",
        "relative_path": f"campaigns/{campaign_id}",
        "scheduling": "dynamic",
        "seed": 0,
        "submit_time": 0.0,
        "table_digest": digest,
        "timing_basis": "simulator_logical",
    }


def _write_manifest(study: Path, campaigns: list[dict[str, object]]) -> None:
    study.mkdir(parents=True, exist_ok=True)
    payload = {
        "campaigns": campaigns,
        "label": "SYNTHETIC",
        "study_id": "integrity",
        "targets": {"branin": -1.0},
        "timing_basis": "simulator_logical",
    }
    (study / "manifest.json").write_text(json.dumps(payload), encoding="utf-8")


if __name__ == "__main__":
    unittest.main()
