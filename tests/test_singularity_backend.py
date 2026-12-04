"""Injected transport only: no Singularity, Slurm, Docker or solver processes."""

from __future__ import annotations

import contextlib
import io
import json
import os
import socket
import tempfile
import unittest
from pathlib import Path
from typing import cast
from unittest.mock import patch

from scripts import adaptive_search
from tests.test_docker_executor import FakeRuntime, score_container

from adaptive.docker_gateway import DockerPaused
from adaptive.scheduler_loop import (
    AdaptiveSession,
    preliminary_fixture_baseline,
    preliminary_fixture_config,
    prepare_execution,
    reopen_execution,
)
from adaptive.singularity_gateway import (
    CpuPlacement,
    SingularityGateway,
    SingularityRuntime,
    allocation,
    digest,
    preflight,
    read_object,
)
from adaptive.state import create_campaign, journal_view

ROOT = Path(__file__).resolve().parents[1]


def fixture_placement(groups: list[list[int]]) -> CpuPlacement:
    return {
        "node": socket.gethostname(),
        "controller_cpus": [99],
        "worker_groups": groups,
        "topology": [
            {"cpu": cpu, "socket": 0, "core": cpu} for group in [[99], *groups] for cpu in group
        ],
    }


class SoftwareRuntime(FakeRuntime):
    def __init__(self, profile: dict[str, object]) -> None:
        super().__init__()
        self.profile = profile


class SingularityTests(unittest.TestCase):
    def test_plan_without_euler_is_not_ready_and_writes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "run"
            with (
                patch("subprocess.Popen", side_effect=AssertionError("process launch")),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                result = adaptive_search.main(
                    [
                        "integration-run",
                        "--backend",
                        "singularity",
                        "--config",
                        str(ROOT / "configs/adaptive/euler_2d_seed0_bo.json"),
                        "--profile",
                        str(ROOT / "configs/profiles/euler_singularity.example.json"),
                        "--out",
                        str(out),
                        "--dry-run",
                    ]
                )
            self.assertEqual(result, 0)
            self.assertFalse(out.exists())
            with contextlib.redirect_stdout(io.StringIO()):
                doctor = adaptive_search.main(
                    [
                        "integration-doctor",
                        "--backend",
                        "singularity",
                        "--config",
                        str(ROOT / "configs/adaptive/euler_2d_seed0_bo.json"),
                        "--profile",
                        str(ROOT / "configs/profiles/euler_singularity.example.json"),
                    ]
                )
            self.assertEqual(doctor, 2)

    def test_digest_mismatch_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sif = Path(tmp) / "image.sif"
            sif.write_bytes(b"image")
            config = read_object(ROOT / "configs/adaptive/euler_2d_seed0_bo.json")
            config["environment_profile"] = {
                "real_execution_enabled": True,
                "singularity": {"sif": str(sif), "sif_sha256": "0" * 64},
            }
            with self.assertRaisesRegex(ValueError, "digest mismatch"):
                preflight(config, inspect=False)

    def test_allocation_affinity_memory_and_login_boundaries(self) -> None:
        resources = {
            "workers": 2,
            "threads_per_evaluation": 2,
            "cpu_budget": 4,
            "memory": "4g",
            "memory_budget": "8g",
        }
        profile = {"controller_cpus": 1, "controller_memory_mib": 2048}
        with (
            patch("sys.platform", "linux"),
            patch("os.sched_getaffinity", return_value=set(range(5)), create=True),
            patch("adaptive.singularity_gateway._topology_id", side_effect=range(10)),
            patch.dict(
                os.environ,
                {
                    "SLURM_JOB_ID": "1",
                    "SLURM_STEP_ID": "0",
                    "SLURMD_NODENAME": socket.gethostname(),
                    "SLURM_CPUS_PER_TASK": "5",
                    "SLURM_MEM_PER_NODE": "10240",
                },
                clear=True,
            ),
        ):
            self.assertEqual(allocation(profile, resources)["worker_groups"], [[1, 2], [3, 4]])
            with patch.dict(os.environ, {"SLURM_CPUS_PER_TASK": "4"}):
                with self.assertRaisesRegex(ValueError, "affinity"):
                    allocation(profile, resources)
            with patch.dict(os.environ, {"SLURM_MEM_PER_NODE": "8192"}):
                with self.assertRaisesRegex(ValueError, "allocation memory"):
                    allocation(profile, resources)
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, "Slurm allocation"):
                allocation(profile, resources)

    def test_runtime_argv_binds_env_and_ambiguous_launch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sif = root / "image.sif"
            sif.write_bytes(b"image")
            profile: dict[str, object] = {"sif": str(sif), "sif_sha256": digest(sif)}
            resources = {"threads_per_evaluation": 2, "memory": "4g"}
            placement = fixture_placement([[1, 2], [3, 4]])
            with patch("adaptive.singularity_gateway.allocation", return_value=placement):
                runtime = SingularityRuntime(root / "execution", profile, resources)
            runtime.root.mkdir(parents=True)
            (runtime.root / "identity.json").write_text(
                json.dumps({"execution_id": "test", "cpu_placement": placement})
            )
            work = root / "work"
            work.mkdir()
            argv = [
                "docker",
                "create",
                "--name",
                "owned",
                "--label",
                "rydberg.execution=test",
                "-v",
                f"{root}/source:/repo:ro",
                "-v",
                f"{root}/inputs:/inputs:ro",
                "-v",
                f"{work}:/work",
                "-e",
                "OMP_NUM_THREADS=2",
                "-e",
                "OPENBLAS_NUM_THREADS=2",
                "sha256:" + digest(sif),
                "python3",
                "/repo/scripts/evaluate_slot.py",
                "/inputs/req.json",
                "/work/evaluation",
            ]
            with patch("adaptive.singularity_gateway.boot_id", return_value="fixture-boot"):
                identifier = runtime.create(argv)
            item = read_object(runtime.record(identifier))
            command = cast(list[str], item["command"])
            self.assertIn("--cleanenv", command)
            self.assertIn(f"{work}:/work:rw", command)
            self.assertIn(f"{root}/source:/repo:ro", command)
            self.assertIn("OMP_NUM_THREADS=2", command)
            self.assertEqual(item["cpus"], [1, 2])
            with (
                patch(
                    "adaptive.singularity_gateway.allocation", side_effect=ValueError("bad sysfs")
                ),
                patch("subprocess.Popen", side_effect=AssertionError("unexpected launch")),
            ):
                with self.assertRaisesRegex(DockerPaused, "bad sysfs"):
                    runtime.start_container(identifier)
            self.assertEqual(read_object(runtime.record(identifier))["status"], "created")
            with (
                patch("adaptive.singularity_gateway.allocation", return_value=placement),
                patch(
                    "subprocess.Popen", side_effect=OSError("injected launch interruption")
                ) as launch,
            ):
                with self.assertRaises(OSError):
                    runtime.start_container(identifier)
                self.assertEqual(launch.call_args.args[0][:3], ["taskset", "-c", "1,2"])
            with self.assertRaises(DockerPaused):
                runtime.start_container(identifier)
            self.assertEqual(
                runtime.find_containers("owned", {"rydberg.execution": "test"}),
                [{"id": identifier}],
            )
            with patch("adaptive.singularity_worker.owned_group", return_value=False):
                self.assertEqual(runtime.stop(identifier), "unconfirmed")
                with self.assertRaises(DockerPaused):
                    runtime.inspect_container(identifier)

    def test_shared_controller_terminal_tell_once_and_resume(self) -> None:
        for exit_code in [0, 1, "cancel", "timeout"]:
            with self.subTest(exit_code=exit_code), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                sif = root / "test.sif"
                sif.write_bytes(b"fixture")
                profile: dict[str, object] = {"sif": str(sif), "sif_sha256": digest(sif)}
                runtime = SoftwareRuntime(profile)
                campaign = root / "campaign"
                config = preliminary_fixture_config(2)
                create_campaign(config, campaign)
                baseline = preliminary_fixture_baseline()
                gateway = SingularityGateway(
                    runtime,
                    image_id="sha256:" + digest(sif),
                    campaign_id=str(config["campaign_id"]),
                    source_dir=root / "source",
                    cpus=1,
                    omp_threads=1,
                    memory="256m",
                )
                session = prepare_execution(
                    campaign,
                    root / "execution",
                    baseline,
                    data_origin="INJECTED_SOFTWARE_TEST",
                    gateway=gateway,
                )
                controller = session.controller
                try:
                    session.sync(controller)
                    tasks = cast(list[dict[str, object]], controller.state["tasks"])
                    controller.launch(tasks[0], 0, starter=session.starter)
                    identifier = runtime.created[0]
                    score_container(runtime.containers[identifier], 1.25)
                    if exit_code == "cancel":
                        session.cancel_running()
                        controller.dispatch_once(session)
                        self.assertEqual(runtime.stopped, [identifier])
                    elif exit_code == "timeout":
                        with patch("adaptive.docker_gateway._past_deadline", return_value=True):
                            controller.dispatch_once(session)
                    else:
                        runtime.containers[identifier].update(
                            exit_code=exit_code, running=False, status="exited"
                        )
                        controller.dispatch_once(session)
                finally:
                    session.close()
                before = journal_view(campaign)
                self.assertEqual(before["accepted"], 1 if exit_code == 0 else 0)
                created = len(runtime.created)
                identity = (root / "execution/identity.json").read_bytes()
                reopened = reopen_execution(
                    campaign,
                    root / "execution",
                    baseline,
                    data_origin="INJECTED_SOFTWARE_TEST",
                    gateway=gateway,
                )
                try:
                    reopened.sync(reopened.controller)
                finally:
                    reopened.close()
                self.assertEqual(len(runtime.created), created)
                self.assertEqual(journal_view(campaign)["accepted"], before["accepted"])
                self.assertEqual((root / "execution/identity.json").read_bytes(), identity)

    def test_two_workers_refill_and_pass_pending_to_existing_bo(self) -> None:
        from adaptive.bo import select_qlognei

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sif = root / "fixture.sif"
            sif.write_bytes(b"fixture")
            profile: dict[str, object] = {"sif": str(sif), "sif_sha256": digest(sif)}
            runtime = SoftwareRuntime(profile)
            config = preliminary_fixture_config(2)
            create_campaign(config, root / "campaign")
            gateway = SingularityGateway(
                runtime,
                image_id="sha256:" + digest(sif),
                campaign_id=str(config["campaign_id"]),
                source_dir=root / "source",
                cpus=1,
                omp_threads=1,
                memory="256m",
            )
            session = prepare_execution(
                root / "campaign",
                root / "execution",
                preliminary_fixture_baseline(),
                data_origin="INJECTED_SOFTWARE_TEST",
                gateway=gateway,
            )
            try:
                with patch("adaptive.bo.select_qlognei", wraps=select_qlognei) as selection:
                    session.controller.dispatch_once(session)
                    self.assertEqual(len(runtime.created), 2)
                    for _ in range(12):
                        active = session.controller.active()
                        if not active:
                            break
                        self.assertLessEqual(len(active), 2)
                        identifier = str(active[0]["attempts"][-1]["container_id"])
                        score_container(
                            runtime.containers[identifier], 1 + len(runtime.removed) / 10
                        )
                        runtime.containers[identifier].update(
                            exit_code=0, running=False, status="exited"
                        )
                        session.controller.dispatch_once(session)
                    self.assertGreater(selection.call_count, 0)
                    self.assertTrue(
                        any(call.kwargs.get("pending_x") for call in selection.call_args_list)
                    )
                    self.assertEqual(journal_view(root / "campaign")["accepted"], config["budget"])
            finally:
                session.close()

    def test_success_is_isolated_if_frozen_sif_is_unusable(self) -> None:
        for failure in ("changed", "missing", "unreadable"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                sif = root / "image.sif"
                sif.write_bytes(b"original")
                profile: dict[str, object] = {"sif": str(sif), "sif_sha256": digest(sif)}
                runtime = SoftwareRuntime(profile)
                session = self.make_single_attempt(root, profile, runtime)
                try:
                    session.controller.dispatch_once(session)
                    identifier = runtime.created[0]
                    identity = root / "execution/identity.json"
                    frozen_identity = identity.read_bytes()
                    score_container(runtime.containers[identifier], 1.25)
                    runtime.containers[identifier].update(
                        exit_code=0, running=False, status="exited"
                    )
                    if failure == "changed":
                        sif.write_bytes(b"changed")
                    elif failure == "missing":
                        sif.unlink()

                    def read_digest(path: Path, image: Path = sif, state: str = failure) -> str:
                        if path == image and state == "unreadable":
                            raise PermissionError("fixture denied")
                        return digest(path)

                    with patch("adaptive.singularity_gateway.digest", side_effect=read_digest):
                        session.controller.dispatch_once(session)
                    self.assertTrue(session.paused)
                    self.assertIn(
                        {
                            "changed": "digest changed",
                            "missing": "is missing",
                            "unreadable": "not readable",
                        }[failure],
                        session.pause_reason,
                    )
                    viewed = journal_view(root / "campaign")
                    self.assertEqual((viewed["accepted"], viewed["pending"]), (0, 1))
                    record = read_object(root / "execution/bridge.json")
                    request = cast(dict[str, dict[str, object]], record["requests"])["req-0000"]
                    self.assertEqual(request["phase"], "isolated")
                    self.assertEqual(request["diagnostic"], session.pause_reason)
                    self.assertEqual(identity.read_bytes(), frozen_identity)
                    sif.write_bytes(b"original")
                    session.controller.dispatch_once(session)
                    self.assertEqual(journal_view(root / "campaign")["accepted"], 0)
                finally:
                    session.close()

    def make_single_attempt(
        self, root: Path, profile: dict[str, object], runtime: SoftwareRuntime | SingularityRuntime
    ) -> AdaptiveSession:
        config = preliminary_fixture_config(1)
        config.update(budget=1, warmup=1)
        campaign = root / "campaign"
        create_campaign(config, campaign)
        gateway = SingularityGateway(
            runtime,
            image_id=f"sha256:{profile['sif_sha256']}",
            campaign_id=str(config["campaign_id"]),
            source_dir=root / "source",
            cpus=1,
            omp_threads=1,
            memory="256m",
        )
        return prepare_execution(
            campaign,
            root / "execution",
            preliminary_fixture_baseline(),
            data_origin="INJECTED_SOFTWARE_TEST",
            gateway=gateway,
        )

    def test_public_cancel_with_changed_or_missing_sif_checks_process_ownership(self) -> None:
        for image_state, owned in (("changed", True), ("missing", True), ("changed", False)):
            with self.subTest(image=image_state, owned=owned), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                sif = root / "image.sif"
                sif.write_bytes(b"original")
                profile: dict[str, object] = {"sif": str(sif), "sif_sha256": digest(sif)}
                executions: list[tuple[Path, Path]] = []
                for name, pid in (("target", 1001), ("other", 1002)):
                    run = root / name
                    run.mkdir()
                    with patch(
                        "adaptive.singularity_gateway.allocation",
                        return_value=fixture_placement([[0]]),
                    ):
                        runtime = SingularityRuntime(
                            run / "execution",
                            profile,
                            {"threads_per_evaluation": 1, "memory": "256m"},
                        )
                    session = self.make_single_attempt(run, profile, runtime)
                    try:
                        with (
                            patch.object(runtime, "start_container"),
                            patch("adaptive.singularity_gateway.boot_id", return_value="boot"),
                        ):
                            session.controller.dispatch_once(session)
                    finally:
                        session.close()
                    record = next((run / "execution/.singularity").glob("*.json"))
                    item = read_object(record)
                    Path(str(item["work"]), "process.log").write_text("software fixture\n")
                    item.update(status="running", pid=pid, token="expected")
                    record.write_text(json.dumps(item))
                    executions.append((run, record))
                target, target_record = executions[0]
                other, other_record = executions[1]
                other_before = other_record.read_bytes()
                identity = target / "execution/identity.json"
                identity_before = identity.read_bytes()
                if image_state == "changed":
                    sif.write_bytes(b"replacement")
                else:
                    sif.unlink()

                def finish(pid: int, _sig: int, record_path: Path = target_record) -> None:
                    self.assertEqual(pid, 1001)
                    item = read_object(record_path)
                    item.update(exit_code=143, group_reaped=True, status="exited")
                    record_path.write_text(json.dumps(item))

                def read_cancel_digest(path: Path, image: Path = sif) -> str:
                    if path == image:
                        self.fail("cancel read SIF")
                    return digest(path)

                output = io.StringIO()
                with (
                    patch("adaptive.singularity_worker.boot_id", return_value="boot"),
                    patch(
                        "adaptive.singularity_worker.token",
                        return_value="expected" if owned else "reused-pid",
                    ),
                    patch("os.killpg", side_effect=finish) as signal_group,
                    patch("subprocess.Popen", side_effect=AssertionError("unexpected launch")),
                    patch(
                        "adaptive.singularity_gateway.allocation",
                        side_effect=AssertionError("cancel checked topology"),
                    ),
                    patch(
                        "adaptive.singularity_gateway.digest",
                        side_effect=read_cancel_digest,
                    ),
                    contextlib.redirect_stdout(output),
                ):
                    result = adaptive_search.main(
                        [
                            "integration-cancel",
                            "--backend",
                            "singularity",
                            "--run",
                            str(target),
                        ]
                    )
                self.assertEqual(result, 0 if owned else 2)
                self.assertEqual(
                    json.loads(output.getvalue())["settlement"],
                    "confirmed" if owned else "unconfirmed",
                )
                self.assertEqual(signal_group.call_count, int(owned))
                self.assertEqual(other_record.read_bytes(), other_before)
                self.assertEqual(journal_view(other / "campaign")["pending"], 1)
                viewed = journal_view(target / "campaign")
                self.assertEqual((viewed["accepted"], viewed["pending"]), (0, int(not owned)))
                self.assertEqual(identity.read_bytes(), identity_before)
