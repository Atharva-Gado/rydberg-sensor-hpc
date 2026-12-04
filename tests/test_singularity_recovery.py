"""Exercise continuation on an entirely local, software-only preemption fixture."""

from __future__ import annotations

import contextlib
import io
import json
import os
import platform
import tempfile
import time
import unittest
from datetime import UTC, datetime
from pathlib import Path
from subprocess import CompletedProcess
from types import SimpleNamespace
from typing import cast
from unittest.mock import patch

from scripts import adaptive_search
from tests.test_docker_executor import score_container
from tests.test_singularity_backend import fixture_placement

from adaptive.errors import PreflightError
from adaptive.scheduler_loop import AdaptiveSession, open_evaluator_execution
from adaptive.singularity_gateway import (
    SingularityGateway,
    SingularityRuntime,
    digest,
    profile_config,
    read_object,
)
from adaptive.singularity_recovery import Accounting, preempted_accounting
from adaptive.state import ask, journal_view, open_campaign, read_events
from adaptive.trial_report import write_trial_report

ROOT = Path(__file__).resolve().parents[1]
OLD_JOB = "131901"
NEW_JOB = "132005"


def simulate_start(runtime: SingularityRuntime, container_id: str) -> None:
    path = runtime.record(container_id)
    data = read_object(path)
    data.update(status="running", pid=124, token="fixture-token")
    path.write_text(json.dumps(data))
    (Path(str(data["work"])) / "process.log").write_text("fixture process output\n")


def finish_running(execution: Path, code: int) -> None:
    for path in (execution / ".singularity").glob("*.json"):
        data = read_object(path)
        if data.get("status") != "running":
            continue
        if code == 0:
            work = Path(str(data["work"]))
            index = int(work.parent.name.removeprefix("req-"))
            score_container({"argv": ["-v", f"{work}:/work"]}, 3.0 + index / 10)
        data.update(status="exited", exit_code=code, group_reaped=True)
        path.write_text(json.dumps(data))


def allocation_fixture(node: str, job: str) -> contextlib.ExitStack:
    scope = contextlib.ExitStack()
    groups = [[2, 3], [4, 5]] if job == OLD_JOB else [[11, 12], [13, 14]]
    placement = fixture_placement(groups)
    placement["node"] = node
    scope.enter_context(patch.dict(os.environ, {"SLURM_JOB_ID": job}))
    scope.enter_context(patch("adaptive.singularity_gateway.socket.gethostname", return_value=node))
    scope.enter_context(patch("adaptive.singularity_gateway.allocation", return_value=placement))
    scope.enter_context(patch("adaptive.singularity_gateway.boot_id", return_value=f"boot-{node}"))
    scope.enter_context(patch.object(SingularityRuntime, "start_container", simulate_start))
    scope.enter_context(patch("shutil.which", return_value="/fixture/command"))
    scope.enter_context(patch("os.killpg", side_effect=AssertionError("unexpected signal")))
    scope.enter_context(patch("subprocess.Popen", side_effect=AssertionError("unexpected launch")))
    return scope


def selector(**kw: object) -> object:
    choices = cast(list[int], kw["candidate_indices"])
    return SimpleNamespace(
        candidate_index=choices[0],
        acquisition=1.0,
        metadata={},
        fit_seconds=0.0,
        acquisition_seconds=0.0,
    )


def terminal_state(session: AdaptiveSession, status: str) -> None:
    session.controller.state.update(status=status, finished_at=time.time())
    session.controller.save()


def make_preempted(root: Path) -> tuple[Path, Accounting]:
    platform.platform()  # Cache the platform probe before intercepting worker launches.
    run = (root / "run").resolve()
    sif = root / "fixture.sif"
    sif.write_text("fake image")
    profile_path = root / "profile.json"
    profile = {"sif": str(sif), "sif_sha256": digest(sif)}
    profile_path.write_text(json.dumps(profile))
    config = profile_config(
        read_object(ROOT / "configs/adaptive/euler_2d_seed0_bo.json"), profile_path
    )
    resources = cast(dict[str, object], config["resources"])
    with (
        allocation_fixture("old-node", OLD_JOB),
        patch("adaptive.bo.select_qlognei", side_effect=selector),
    ):
        runtime = SingularityRuntime(run / "execution", profile, resources)
        session = open_evaluator_execution(
            run,
            config,
            runtime=runtime,
            image_id="sha256:" + digest(sif),
            baseline=read_object(ROOT / str(config["baseline_config"])),
            gateway_type=SingularityGateway,
            max_failed_evaluations=2,
            max_wall_seconds=90000,
        )
        try:
            session.controller.dispatch_once(session)
            for _ in range(4):
                finish_running(run / "execution", 0)
                session.controller.dispatch_once(session)
            finish_running(run / "execution", 143)
            session.controller.dispatch_once(session)
            terminal_state(session, "interrupted")
        finally:
            session.close()
    state = read_object(run / "execution/state.json")
    accounting: Accounting = {
        "node": "old-node",
        "job_id": OLD_JOB,
        "state": "PREEMPTED",
        "user": "fixture",
        "started_at": float(cast(float, state["started_at"])) - 10,
        "ended_at": float(cast(float, state["finished_at"])) + 1,
    }
    return run, accounting


def invoke_cli(*argv: str) -> tuple[int, str, str]:
    out, error = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(error):
        result = adaptive_search.main(list(argv))
    return result, out.getvalue(), error.getvalue()


def invoke(run: Path, *extra: str) -> tuple[int, str, str]:
    return invoke_cli("integration-continue", "--run", str(run), "--preempted-job", OLD_JOB, *extra)


EXEMPTIONS = ("--preempted-request", "req-0008", "--preempted-request", "req-0009")


class SingularityRecoveryTests(unittest.TestCase):
    def test_new_node_continues_fourteen_attempts_and_combines_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run, accounting = make_preempted(Path(tmp))
            campaign = run / "campaign"
            initial = journal_view(campaign)
            self.assertEqual(
                [initial[key] for key in ("issued", "accepted", "failed_or_ineligible", "pending")],
                [10, 8, 2, 0],
            )
            journal = campaign / "events.jsonl"
            original = journal.read_bytes()
            previous = {
                path: digest(path) for path in (run / "execution").rglob("*") if path.is_file()
            }
            epoch = run / "epochs/epoch-0001/execution"
            runtime_config = campaign / "config.json"
            pool = campaign / "pool.json"
            originals = (runtime_config.read_bytes(), pool.read_bytes())
            observed: list[tuple[object, int, int]] = []

            def inspect_bo(**kw: object) -> object:
                observed.append(
                    (
                        kw["seed"],
                        len(cast(list[object], kw["train_y"])),
                        len(cast(list[object], kw["pending_x"])),
                    )
                )
                return selector(**kw)

            restarted = False

            def drive(session: AdaptiveSession) -> int:
                try:
                    self.assertEqual(session.execution_root, epoch)
                    if not restarted:
                        session.controller.dispatch_once(session)
                        return 0
                    with (
                        patch("adaptive.singularity_worker.owned_group", return_value=True),
                        patch(
                            "adaptive.scheduler_loop.ask", side_effect=AssertionError("extra ask")
                        ),
                        patch(
                            "adaptive.scheduler_loop.tell", side_effect=AssertionError("extra tell")
                        ),
                        patch.object(
                            SingularityRuntime, "create", side_effect=AssertionError("extra create")
                        ),
                    ):
                        session.controller.dispatch_once(session)
                    self.assertEqual(journal.read_bytes(), settled)
                    for _ in range(7):
                        finish_running(epoch, 0)
                        session.controller.dispatch_once(session)
                    self.assertFalse(session.paused)
                    terminal_state(session, "completed")
                    return 0
                finally:
                    session.close()

            with (
                allocation_fixture("new-node", NEW_JOB),
                patch(
                    "adaptive.singularity_recovery.preempted_accounting", return_value=accounting
                ),
                patch("adaptive.bo.select_qlognei", side_effect=inspect_bo),
                patch("scripts.adaptive_search._drive", side_effect=drive) as run_steps,
            ):
                rejected, _, error = invoke(run, "--dry-run")
                self.assertNotEqual(rejected, 0)
                self.assertIn("original failure guard", error)
                preview, output, error = invoke(run, *EXEMPTIONS, "--dry-run")
                self.assertEqual(preview, 0, error)
                self.assertEqual(json.loads(output)["remaining_attempts"], 14)
                self.assertFalse(epoch.exists())
                self.assertEqual(journal.read_bytes(), original)
                code, _, error = invoke(run, *EXEMPTIONS)
                self.assertEqual(code, 0, error)
                settled = journal.read_bytes()
                repeated, _, error = invoke(run, *EXEMPTIONS)
                self.assertNotEqual(repeated, 0)
                self.assertIn("already used", error)
                self.assertEqual(journal.read_bytes(), settled)
                self.assertEqual(run_steps.call_count, 1)
                partial_out = Path(tmp) / "partial"
                with patch("adaptive.trial_report._write_plot"):
                    write_trial_report(campaign, run / "execution", partial_out)
                self.assertEqual(
                    read_object(partial_out / "summary.json")["comparison_status"], "incomplete"
                )
                resume = ("integration-resume", "--backend", "singularity", "--run", str(run))
                with patch.dict(os.environ, {"SLURM_JOB_ID": "132006"}):
                    code, _, error = invoke_cli(*resume)
                    self.assertEqual(code, 1)
                    self.assertIn("execution's own allocation", error)
                with allocation_fixture("different-node", NEW_JOB):
                    code, _, error = invoke_cli(*resume)
                    self.assertEqual(code, 1)
                    self.assertIn("current CPU placement differs", error)
                incomplete = run / "epochs/epoch-0002/execution"
                incomplete.mkdir(parents=True)
                try:
                    code, _, error = invoke_cli(*resume)
                    self.assertEqual(code, 1)
                    self.assertIn("incomplete execution epoch", error)
                finally:
                    incomplete.rmdir()
                    incomplete.parent.rmdir()
                self.assertEqual(run_steps.call_count, 1)
                self.assertEqual(journal.read_bytes(), settled)
                code, output, error = invoke_cli("integration-status", "--run", str(run))
                self.assertEqual(code, 0, error)
                self.assertEqual(json.loads(output)["execution"], str(epoch))
                with patch("scripts.adaptive_search._integration_cancel", return_value=0) as cancel:
                    code, _, error = invoke_cli(
                        "integration-cancel", "--backend", "singularity", "--run", str(run)
                    )
                    self.assertEqual(code, 0, error)
                    cancel.assert_called_once_with(campaign, epoch)
                restarted = True
                code, _, error = invoke_cli(*resume)
                self.assertEqual(code, 0, error)
                self.assertEqual(run_steps.call_count, 2)
                settled = journal.read_bytes()
            self.assertEqual(observed[:2], [(10010, 8, 0), (10011, 8, 1)])
            self.assertTrue(settled.startswith(original))
            self.assertTrue(all(digest(path) == prior for path, prior in previous.items()))
            self.assertEqual((runtime_config.read_bytes(), pool.read_bytes()), originals)
            view = journal_view(campaign)
            self.assertEqual(
                [view[k] for k in ("issued", "accepted", "failed_or_ineligible")], [24, 22, 2]
            )
            self.assertEqual(len(list((epoch / ".singularity").glob("*.json"))), 14)
            for record in (epoch / ".singularity").glob("*.json"):
                self.assertIn(read_object(record)["cpus"], [[11, 12], [13, 14]])
            results = [event for event in read_events(campaign) if event["type"] == "result"]
            self.assertEqual(len(results), 24)
            summary_out = Path(tmp) / "report"
            code, _, error = invoke_cli(
                "integration-report", "--run", str(run), "--out", str(summary_out)
            )
            self.assertEqual(code, 0, error)
            summary = read_object(summary_out / "summary.json")
            self.assertEqual(
                [
                    summary[k]
                    for k in ("attempts", "failed", "preemption_cancelled", "comparison_status")
                ],
                [24, 2, 2, "complete"],
            )
            epochs = cast(list[dict[str, object]], summary["epochs"])
            self.assertEqual(
                [entry["execution"] for entry in epochs], [str(run / "execution"), str(epoch)]
            )
            self.assertGreater(
                float(cast(float, summary["calendar_elapsed_seconds"])),
                float(cast(float, summary["controller_active_seconds"])),
            )
            self.assertIn("preemption_cancelled", (summary_out / "evaluations.csv").read_text())

    def test_pending_unknown_or_changed_evidence_never_creates_an_epoch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run, accounting = make_preempted(Path(tmp))
            campaign, execution = run / "campaign", run / "execution"
            record = next((execution / ".singularity").glob("*.json"))
            config = campaign / "config.json"
            source = run / "source/scripts/evaluate_slot.py"
            result = execution / "cases/req-0000/attempt-001/evaluation/result.json"
            mutations: list[tuple[Path, bytes, str]] = [
                (
                    record,
                    json.dumps(read_object(record) | {"group_reaped": False}).encode(),
                    "unconfirmed",
                ),
                (config, config.read_bytes() + b" ", "journal is not intact"),
                (source, source.read_bytes() + b"\n# changed", "source"),
                (Path(tmp) / "fixture.sif", b"changed", "SIF"),
                (result, b"{}", "accepted evaluator result"),
            ]
            with (
                allocation_fixture("new-node", NEW_JOB),
                patch(
                    "adaptive.singularity_recovery.preempted_accounting", return_value=accounting
                ),
            ):
                for path, modified, explanation in mutations:
                    with self.subTest(path=path.name):
                        before = path.read_bytes()
                        path.write_bytes(modified)
                        code, _, error = invoke(run, *EXEMPTIONS)
                        path.write_bytes(before)
                        self.assertNotEqual(code, 0)
                        self.assertIn(explanation, error)
                        self.assertFalse((run / "epochs").exists())
                (execution / ".singularity/unknown.json").write_text("{}")
                code, _, error = invoke(run, *EXEMPTIONS)
                self.assertNotEqual(code, 0)
                self.assertIn("unknown or missing", error)
                (execution / ".singularity/unknown.json").unlink()
                terminal = execution / "cases/req-0008/attempt-001/daemon_terminal.json"
                stamp = terminal.stat()
                os.utime(terminal, (stamp.st_atime, accounting["ended_at"] - 180))
                code, _, error = invoke(run, *EXEMPTIONS)
                self.assertNotEqual(code, 0)
                self.assertIn("no corroborated preemption cancellation", error)
                self.assertFalse((run / "epochs").exists())
                with patch("adaptive.bo.select_qlognei", side_effect=selector):
                    ask(open_campaign(campaign), 1)
                code, _, error = invoke(run, *EXEMPTIONS)
                self.assertNotEqual(code, 0)
                self.assertIn("fully settled", error)
                self.assertFalse((run / "epochs").exists())

    def test_failure_guard_continuation_preserves_failures_and_budget(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run, accounting = make_preempted(Path(tmp))
            accounting["state"] = "FAILED"
            campaign = run / "campaign"
            journal = campaign / "events.jsonl"
            before = journal.read_bytes()
            stop = run / "execution/stop.json"
            original_stop = stop.read_bytes()
            epoch = run / "epochs/epoch-0001/execution"
            args = ("integration-continue", "--run", str(run), "--guard-stopped-job", OLD_JOB)

            def drive(session: AdaptiveSession) -> int:
                session.controller.dispatch_once(session)
                return 0

            with (
                allocation_fixture("new-node", NEW_JOB),
                patch("adaptive.singularity_recovery.preempted_accounting",
                      return_value=accounting) as lookup,
                patch("adaptive.bo.select_qlognei", side_effect=selector),
                patch("scripts.adaptive_search._drive", side_effect=drive) as dispatch,
            ):
                code, _, _ = invoke_cli(*args, "--new-failure-limit", "2", "--dry-run")
                self.assertNotEqual(code, 0)
                code, output, error = invoke_cli(*args, "--new-failure-limit", "24", "--dry-run")
                self.assertEqual(code, 0, error)
                self.assertEqual(lookup.call_args.kwargs["expected_state"], "FAILED")
                plan = json.loads(output)
                self.assertEqual(plan["remaining_attempts"], 14)
                self.assertEqual(plan["failure_guard_count_before"], 2)
                self.assertEqual(plan["failure_guard_exemptions"], [])
                self.assertEqual(plan["failure_guard_override"]["previous_limit"], 2)
                self.assertFalse(epoch.exists())
                self.assertEqual(journal.read_bytes(), before)
                dispatch.assert_not_called()
                code, _, error = invoke_cli(*args, "--new-failure-limit", "24")
                self.assertEqual(code, 0, error)
                dispatch.assert_called_once()
                self.assertEqual(read_object(epoch / "identity.json")["max_failed_evaluations"], 24)
                self.assertEqual(journal_view(campaign)["issued"], 12)
                self.assertEqual(stop.read_bytes(), original_stop)
                self.assertTrue(journal.read_bytes().startswith(before))

    def test_slurm_accounting_disambiguates_reused_job_id(self) -> None:
        reused = "131901|COMPLETED|smahajan29|euler153|2026-02-18T11:17:15|2026-02-18T11:19:33"
        expected = "131901|PREEMPTED|ylee965|euler09|2026-11-27T23:11:14|2026-11-28T03:13:02"
        historical = reused.replace("smahajan29|euler153", "ylee965|euler09")
        started = datetime(2026, 11, 27, 23, 11, 15, tzinfo=UTC).timestamp()
        finished = datetime(2026, 11, 28, 3, 13, 3, tzinfo=UTC).timestamp()
        for rows in ([reused, expected], [expected, historical, reused]):
            reply = CompletedProcess([], 0, stdout="\n".join(rows), stderr="")
            with (
                patch(
                    "adaptive.singularity_recovery.pwd.getpwuid",
                    return_value=SimpleNamespace(pw_name="ylee965"),
                ),
                patch("subprocess.run", return_value=reply) as query,
            ):
                chosen = preempted_accounting(
                    OLD_JOB,
                    node="euler09",
                    controller_started=started,
                    controller_finished=finished,
                )
            self.assertEqual(
                chosen,
                {
                    "job_id": OLD_JOB,
                    "user": "ylee965",
                    "node": "euler09",
                    "state": "PREEMPTED",
                    "started_at": started - 1,
                    "ended_at": finished - 1,
                },
            )
            self.assertIn("--duplicates", query.call_args.args[0])
            self.assertEqual(query.call_args.kwargs["env"]["TZ"], "UTC")

    def test_slurm_accounting_rejects_missing_ambiguous_or_non_preempted_matches(self) -> None:
        match = "131901|PREEMPTED|ylee965|euler09|2026-11-27T23:11:14|2026-11-28T03:13:02"
        completed = match.replace("PREEMPTED", "COMPLETED")
        started = datetime(2026, 11, 27, 23, 11, 15, tzinfo=UTC).timestamp()
        finished = datetime(2026, 11, 28, 3, 13, 3, tzinfo=UTC).timestamp()
        for rows, message in (
            ("", "0 records match"),
            (match + "\n" + completed, "2 records match"),
            (match.replace("ylee965", "wrong"), "0 records match"),
            (match.replace("euler09", "euler01"), "0 records match"),
            (match.replace("131901", "131902"), "0 records match"),
            (match.replace("2026-11-28T03:13:02", "2026-11-28T00:00:00"), "0 records match"),
            (match.rsplit("|", 1)[0], "malformed Slurm accounting"),
            (match.replace("euler09", ""), "malformed Slurm accounting"),
            (match.replace("2026-11-28T03:13:02", "Unknown"), "invalid Slurm accounting time"),
            (completed, "expected PREEMPTED"),
        ):
            with (
                self.subTest(rows=rows),
                patch(
                    "adaptive.singularity_recovery.pwd.getpwuid",
                    return_value=SimpleNamespace(pw_name="ylee965"),
                ),
                patch("subprocess.run", return_value=CompletedProcess([], 0, stdout=rows)),
                self.assertRaisesRegex(PreflightError, message),
            ):
                preempted_accounting(
                    OLD_JOB,
                    node="euler09",
                    controller_started=started,
                    controller_finished=finished,
                )

    def test_continue_preview_with_reused_job_id_does_not_dispatch(self) -> None:
        reused = "131901|COMPLETED|smahajan29|euler153|2026-02-18T11:17:15|2026-02-18T11:19:33"
        with tempfile.TemporaryDirectory() as tmp:
            run, accounting = make_preempted(Path(tmp))
            report = [
                datetime.fromtimestamp(stamp, tz=UTC).strftime("%Y-%m-%dT%H:%M:%S")
                for stamp in (accounting["started_at"], accounting["ended_at"])
            ]
            current = f"{OLD_JOB}|PREEMPTED|ylee965|old-node|{report[0]}|{report[1]}"
            reply = CompletedProcess([], 0, stdout=f"{reused}\n{current}\n", stderr="")
            journal = run / "campaign/events.jsonl"
            original = journal.read_bytes()
            with (
                allocation_fixture("new-node", NEW_JOB),
                patch(
                    "adaptive.singularity_recovery.pwd.getpwuid",
                    return_value=SimpleNamespace(pw_name="ylee965"),
                ),
                patch("subprocess.run", return_value=reply),
                patch(
                    "scripts.adaptive_search._drive",
                    side_effect=AssertionError("preview dispatched work"),
                ),
            ):
                code, output, error = invoke(run, *EXEMPTIONS, "--dry-run")
            self.assertEqual(code, 0, error)
            preview = json.loads(output)
            self.assertEqual(preview["remaining_attempts"], 14)
            self.assertEqual(preview["previous_job"]["node"], "old-node")
            self.assertFalse((run / "epochs").exists())
            self.assertEqual(journal.read_bytes(), original)
