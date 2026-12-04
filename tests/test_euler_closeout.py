"""CPU topology and batch entry verification using only local fixtures."""

from __future__ import annotations

import contextlib
import io
import json
import os
import socket
import subprocess
import tempfile
import unittest
from functools import partial
from pathlib import Path
from typing import cast
from unittest.mock import patch

from scripts import adaptive_search

from adaptive.docker_gateway import DockerPaused
from adaptive.singularity_gateway import (
    SingularityRuntime,
    allocation,
    digest,
    preflight,
    profile_config,
    read_object,
)
from adaptive.state import create_campaign
from adaptive.trial_report import write_trial_report

ROOT = Path(__file__).resolve().parents[1]
PROFILE = ROOT / "configs/profiles/euler_singularity.example.json"
CONFIG = ROOT / "configs/adaptive/euler_2d_seed0_bo.json"
GOOD_CORES = {cpu: (1, cpu - 89) for cpu in range(162, 167)}
HISTORICAL_CORES = {161: (1, 72), 162: (1, 73), 166: (1, 77), 329: (1, 72), 330: (1, 73)}


def fixture_sysfs(root: Path, cores: dict[int, tuple[int, int]]) -> None:
    for cpu, (package, core) in cores.items():
        path = root / f"cpu{cpu}" / "topology"
        path.mkdir(parents=True, exist_ok=True)
        (path / "physical_package_id").write_text(f"{package}\n")
        (path / "core_id").write_text(f"{core}\n")


def fixture_step(cores: dict[int, tuple[int, int]]) -> contextlib.ExitStack:
    stack = contextlib.ExitStack()
    stack.enter_context(patch("adaptive.singularity_gateway.sys.platform", "linux"))
    stack.enter_context(patch("os.sched_getaffinity", return_value=set(cores), create=True))
    stack.enter_context(
        patch.dict(
            os.environ,
            {
                "SLURM_JOB_ID": "131664",
                "SLURM_STEP_ID": "0",
                "SLURMD_NODENAME": socket.gethostname(),
                "SLURM_JOB_PARTITION": "interactive",
                "SLURM_CPUS_PER_TASK": "5",
                "SLURM_MEM_PER_NODE": "10240",
            },
            clear=True,
        )
    )
    return stack


class EulerCloseoutTests(unittest.TestCase):
    def test_physical_conflict_is_rejected_and_valid_groups_are_reported(self) -> None:
        resources = cast(dict[str, object], read_object(CONFIG)["resources"])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fixture_sysfs(root, HISTORICAL_CORES)
            with fixture_step(HISTORICAL_CORES):
                with self.assertRaisesRegex(ValueError, "physical core overlap"):
                    allocation({}, resources, sysfs=root)
            cores = dict(GOOD_CORES)
            cores[166] = (0, cores[162][1])  # Same core ID on a distinct socket.
            fixture_sysfs(root, cores)
            with fixture_step(cores):
                placement = allocation({}, resources, sysfs=root)
                document = profile_config(read_object(CONFIG), PROFILE)
                with patch(
                    "adaptive.singularity_gateway.allocation",
                    side_effect=partial(allocation, sysfs=root),
                ):
                    planned = preflight(document, inspect=False)
            self.assertEqual(placement["controller_cpus"], [162])
            self.assertEqual(placement["worker_groups"], [[163, 164], [165, 166]])
            self.assertEqual(placement["topology"][-1], {"cpu": 166, "socket": 0, "core": 73})
            self.assertEqual(planned["cpu_placement"], placement)
            self.assertEqual(planned["worker_cpus"], [163, 164, 165, 166])

    def test_public_run_refuses_invalid_topology_and_insufficient_allocation(self) -> None:
        for fault in ("missing", "unreadable", "invalid", "short", "wide", "unbound"):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                fixture_sysfs(root, GOOD_CORES)
                sif = root / "fixture.sif"
                sif.write_bytes(b"fixture")
                profile = root / "profile.json"
                profile.write_text(json.dumps({"sif": str(sif), "sif_sha256": digest(sif)}))
                broken = root / "cpu162/topology/core_id"
                if fault == "missing":
                    broken.unlink()
                elif fault == "unreadable":
                    broken.unlink()
                    broken.mkdir()
                elif fault == "invalid":
                    broken.write_text("-1\n")
                out = root / "run"
                output, error = io.StringIO(), io.StringIO()
                with (
                    fixture_step(GOOD_CORES),
                    patch(
                        "adaptive.singularity_gateway.allocation",
                        side_effect=partial(allocation, sysfs=root),
                    ),
                    patch("subprocess.Popen", side_effect=AssertionError("unexpected launch")),
                    contextlib.redirect_stdout(output),
                    contextlib.redirect_stderr(error),
                ):
                    if fault == "short":
                        os.environ["SLURM_MEM_PER_NODE"] = "9216"
                    elif fault == "wide":
                        os.environ["SLURM_CPUS_PER_TASK"] = "4"
                    elif fault == "unbound":
                        os.environ["SLURM_STEP_ID"] = "batch"
                    code = adaptive_search.main(
                        [
                            "integration-run",
                            "--backend",
                            "singularity",
                            "--config",
                            str(CONFIG),
                            "--profile",
                            str(profile),
                            "--out",
                            str(out),
                        ]
                    )
                plan = json.loads(output.getvalue())
                self.assertFalse(plan["execution_ready"])
                expected = {
                    "missing": "missing or unreadable",
                    "unreadable": "missing or unreadable",
                    "invalid": "invalid CPU topology",
                    "short": "allocation memory",
                    "wide": "affinity is wider",
                    "unbound": "CPU-bound srun step",
                }
                self.assertTrue(any(expected[fault] in message for message in plan["limitations"]))
                self.assertNotEqual(code, 0)
                self.assertFalse(out.exists())

    def test_resume_requires_previously_frozen_placement(self) -> None:
        resources = cast(dict[str, object], read_object(CONFIG)["resources"])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fixture_sysfs(root, GOOD_CORES)
            identity = root / "identity.json"
            sif = root / "fixture.sif"
            sif.write_bytes(b"fixture")
            profile = {"sif": str(sif), "sif_sha256": digest(sif)}
            with (
                fixture_step(GOOD_CORES),
                patch(
                    "adaptive.singularity_gateway.allocation",
                    side_effect=partial(allocation, sysfs=root),
                ),
            ):
                identity.write_text("{}")
                with self.assertRaisesRegex(DockerPaused, "legacy Singularity run"):
                    SingularityRuntime(root, profile, resources)
                self.assertEqual(identity.read_text(), "{}")
                placement = allocation(profile, resources, sysfs=root)
                frozen = json.dumps(
                    {
                        "cpu_placement": placement,
                        "slurm_allocation": {"SLURM_JOB_ID": "131664"},
                    }
                )
                identity.write_text(frozen)
                SingularityRuntime(root, profile, resources)
                with patch.dict(os.environ, {"SLURM_JOB_ID": "999"}):
                    with self.assertRaisesRegex(DockerPaused, "own allocation"):
                        SingularityRuntime(root, profile, resources)
                fixture_sysfs(root, {166: (1, 91)})
                with self.assertRaisesRegex(DockerPaused, "differs from the frozen"):
                    SingularityRuntime(root, profile, resources)
                self.assertEqual(identity.read_text(), frozen)
                sif.unlink()
                runtime = SingularityRuntime(root, profile, resources, cancel_only=True)
                with self.assertRaisesRegex(DockerPaused, "cancel-only"):
                    runtime.create([])
                with self.assertRaisesRegex(DockerPaused, "cancel-only"):
                    runtime.start_container("unused")

    def test_formal_configs_use_matching_campaign_pools_and_distinct_seeds(self) -> None:
        identities: set[object] = set()
        pools: set[object] = set()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for seed in range(3):
                pair: list[dict[str, object]] = []
                configs: list[dict[str, object]] = []
                for suffix, policy in (("bo", "bo_async"), ("sobol", "sobol_fixed")):
                    path = CONFIG.with_name(f"euler_2d_seed{seed}_{suffix}.json")
                    document = profile_config(read_object(path), PROFILE)
                    self.assertEqual(document["seed"], seed)
                    self.assertEqual(document["policy"], policy)
                    self.assertEqual(document["budget"], 24)
                    identities.add(document["campaign_id"])
                    configs.append(
                        {
                            key: value
                            for key, value in document.items()
                            if key not in {"campaign_id", "policy", "notes"}
                        }
                    )
                    campaign = root / f"{seed}-{suffix}"
                    create_campaign(document, campaign)
                    pool = read_object(campaign / "pool.json")
                    self.assertEqual(len(cast(list[object], pool["candidates"])), 64)
                    self.assertEqual(len(cast(list[object], pool["warmup_ids"])), 6)
                    pair.append(pool)
                self.assertEqual(configs[0], configs[1])
                self.assertEqual(pair[0], pair[1])
                pools.add(pair[0]["table_digest"])
        self.assertEqual(len(identities), 6)
        self.assertEqual(len(pools), 3)

    def test_partial_formal_report_marks_incomplete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            campaign, execution = root / "campaign", root / "execution"
            create_campaign(read_object(CONFIG), campaign)
            execution.mkdir()
            (execution / "identity.json").write_text(
                json.dumps(
                    {
                        "budget": 24,
                        "backend": "singularity",
                        "cpu_placement": {"fixture": True},
                    }
                )
            )
            (execution / "stop.json").write_text(json.dumps({"reason": "wall-clock limit reached"}))
            out = root / "report"
            write_trial_report(campaign, execution, out)
            self.assertEqual(read_object(out / "summary.json")["comparison_status"], "incomplete")
            self.assertIn("Comparison status: incomplete", (out / "report.md").read_text())

    def test_batch_binds_one_step_and_propagates_guards_and_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            venv = root / "venv with space"
            (venv / "bin").mkdir(parents=True)
            cli = venv / "bin/python"
            cli.write_text("""#!/bin/bash
printf '%s %s\\n' "$FAKE_STEP" "$*" >> "$TRACE"
case " $* " in
  *" integration-doctor "*) exit "$DOCTOR_CODE" ;;
  *) if [[ $CLI_CODE == signal ]]; then kill -TERM "$$"; fi
     exit "$CLI_CODE" ;;
esac
""")
            cli.chmod(0o755)
            mock_srun = root / "srun"
            mock_srun.write_text("""#!/bin/bash
printf 'srun %s\\n' "${*:1:4}" >> "$TRACE"
shift 4
export FAKE_STEP=$$
exec "$@"
""")
            mock_srun.chmod(0o755)
            trace = root / "trace"
            env = dict(
                os.environ,
                PATH=f"{root}:{os.environ['PATH']}",
                TRACE=str(trace),
                REPO=str(ROOT),
                VENV=str(venv),
                RUN=str(root / "example run"),
                CONFIG="config with space.json",
                PROFILE="profile with space.json",
                SLURM_JOB_ID="1",
                SLURM_CPUS_PER_TASK="5",
                SLURM_RESTART_COUNT="0",
                MAX_WALL_SECONDS="90000",
                MAX_FAILED_EVALUATIONS="2",
            )
            script = ROOT / "scripts/euler_adaptive.sbatch"
            for action, doctor, cli_code, expected in (
                ("run", "0", "17", 17),
                ("run", "42", "0", 42),
                ("resume", "0", "17", 17),
                ("run", "0", "signal", -15),
            ):
                with self.subTest(action=action, doctor=doctor, cli=cli_code):
                    trace.write_text("")
                    result = subprocess.run(
                        ["/bin/bash", str(script)],
                        capture_output=True,
                        check=False,
                        env=dict(env, ACTION=action, DOCTOR_CODE=doctor, CLI_CODE=cli_code),
                    )
                    self.assertEqual(result.returncode, expected, result.stderr)
                    binding, *calls = trace.read_text().splitlines()
                    self.assertEqual(
                        binding,
                        "srun --ntasks=1 --cpus-per-task=5 --hint=nomultithread --cpu-bind=threads",
                    )
                    self.assertEqual(len(calls), 2 if action == "run" and doctor == "0" else 1)
                    if action == "run":
                        self.assertIn("integration-doctor", calls[0])
                    if len(calls) == 2:
                        self.assertEqual(calls[0].split()[0], calls[1].split()[0])
                    if doctor == "0":
                        self.assertIn(f"integration-{action}", calls[-1])
                        self.assertIn(
                            "--max-wall-seconds 90000 --max-failed-evaluations 2", calls[-1]
                        )
            for action in ("continue-preview", "continue"):
                trace.write_text("")
                result = subprocess.run(
                    ["/bin/bash", str(script)],
                    capture_output=True,
                    check=False,
                    env=dict(
                        env,
                        ACTION=action,
                        PREEMPTED_JOB="131901",
                        PREEMPTED_REQUESTS="req-0008 req-0009",
                        CLI_CODE="17",
                        MAX_WALL_SECONDS="",
                        MAX_FAILED_EVALUATIONS="",
                    ),
                )
                self.assertEqual(result.returncode, 17, result.stderr)
                binding, call = trace.read_text().splitlines()
                self.assertIn("--hint=nomultithread --cpu-bind=threads", binding)
                self.assertIn("integration-continue", call)
                self.assertIn("--preempted-job 131901", call)
                self.assertIn("--preempted-request req-0008 --preempted-request req-0009", call)
                self.assertEqual("--dry-run" in call, action == "continue-preview")
                self.assertNotIn("--max-wall-seconds", call)
            trace.write_text("")
            rejected_guard = subprocess.run(
                ["/bin/bash", str(script)],
                capture_output=True,
                check=False,
                env=dict(env, ACTION="continue", PREEMPTED_JOB="131901"),
            )
            self.assertEqual(rejected_guard.returncode, 2)
            self.assertIn(b"inherits the original guards", rejected_guard.stderr)
            self.assertEqual(trace.read_text(), "")
            trace.write_text("")
            rejected = subprocess.run(
                ["/bin/bash", str(script)],
                capture_output=True,
                check=False,
                env=dict(env, SLURM_RESTART_COUNT="1"),
            )
            self.assertEqual(rejected.returncode, 2)
            self.assertEqual(trace.read_text(), "")
