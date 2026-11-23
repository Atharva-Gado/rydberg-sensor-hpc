"""Check the fake batch workflow, including rejection of the removed HFSS mode.

Runs the Mac fake campaign, a known 10-second schedule, and the failure
cases that must stay out of the speedup table. Exits 0 only if every check
passes.

    python scripts/verify_workflow.py
"""

import csv
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from workflow import COMPARISON_TIME_DEFINITION, comparison_group, load_manifest, write_timed_run

ROOT = Path(__file__).resolve().parent.parent
WIDTHS = [0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0]
EPOCH = 1_700_000_000.0
FAILURES: list[str] = []


def main() -> int:
    snapshot_fake = (ROOT / "results" / "fake_sweep.csv").read_bytes()
    snapshot_sweep = (ROOT / "results" / "sweep.csv").read_bytes()
    _reset_generated()
    try:
        _check_readme()
        _check_single_process(snapshot_fake)
        _check_removed_hfss()
        _check_known_schedule()
        _check_ambiguous_baseline()
        _check_mac_campaign(snapshot_fake)
        _check_real_failures()
        _check_legacy_collect(snapshot_fake)
        _check_submit_script()
        _check_docs()
        _check_user_entry(snapshot_fake)
    finally:
        fake_now = (ROOT / "results" / "fake_sweep.csv").read_bytes()
        sweep_now = (ROOT / "results" / "sweep.csv").read_bytes()
        check(fake_now == snapshot_fake, "results/fake_sweep.csv is unchanged")
        check(sweep_now == snapshot_sweep, "results/sweep.csv is unchanged")
    if FAILURES:
        print(f"\n{len(FAILURES)} check(s) failed")
        return 1
    print("\nverified")
    return 0


def _check_readme() -> None:
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    check("docs/USER_GUIDE.md" in text, "README links to the user guide")
    check(
        "python3 scripts/sweep.py smoke --mode fake --cluster euler "
        "--partition instruction --time 00:30:00 --mem 2G" in text,
        "README starts from the Euler fake smoke command",
    )
    check("instruction" in text, "README marks instruction as an example")


def _check_single_process(snapshot_fake: bytes) -> None:
    result = run(["scripts/run_one.py", "0.5"])
    check(
        result.stdout
        == "slot 0.5 mm | rails 4.75 mm | mean |E| 3.0 | max |E| 6.3 | max/mean 2.1 | FAKE\n",
        "single fake row matches the existing example",
    )
    run(["scripts/run_one.py", "--list", "simulations/slot_widths.csv"])
    check(
        (ROOT / "results" / "fake_sweep.csv").read_bytes() == snapshot_fake,
        "fake --list rewrites the same example table",
    )
    refused = run(["scripts/run_one.py", "0"], ok=(1,))
    check("ERROR" in refused.stdout and "FAKE" not in refused.stdout, "width 0 is ERROR")


def _check_removed_hfss() -> None:
    """Reject the removed mode and flags before any run directory or scheduler call."""
    phrase = "will not fall back to fake"
    with _temp_dir() as temp:
        before_names = _run_names()
        missing = temp / "missing.csv"
        refused = run(
            ["scripts/run_one.py", "0.5", "--mode", "hfss", "--output", str(missing)],
            ok=(1,),
        )
        check(phrase in refused.stderr, "run_one rejects hfss mode")
        check("FAKE" not in refused.stdout, "run_one hfss does not print a fake row")
        check(not missing.exists(), "run_one hfss does not write an output table")
        configured = run(
            [
                "scripts/run_one.py",
                "0.5",
                "--config",
                str(temp / "unused.json"),
                "--output",
                str(missing),
            ],
            ok=(1,),
        )
        check(phrase in configured.stderr, "run_one rejects a config flag")
        check(not missing.exists(), "run_one config flag does not write an output table")

        runs = temp / "runs"
        sweep = run(
            [
                "scripts/run_sweep.py",
                "--mode",
                "hfss",
                "--concurrency",
                "1",
                "--run-id",
                "removed-sweep",
                "--runs-root",
                str(runs),
            ],
            ok=(1,),
        )
        check(phrase in sweep.stderr, "run_sweep rejects hfss mode")
        check(not (runs / "removed-sweep").exists(), "run_sweep hfss creates no run")
        prepared = run(
            [
                "scripts/prepare_run.py",
                "--run-id",
                "removed-prepare",
                "--mode",
                "hfss",
                "--concurrency",
                "1",
                "--runs-root",
                str(runs),
            ],
            ok=(1,),
        )
        check("did not create a run directory" in prepared.stderr, "prepare_run rejects hfss")
        check(not (runs / "removed-prepare").exists(), "prepare_run hfss creates no directory")
        flagged = run(
            [
                "scripts/prepare_run.py",
                "--run-id",
                "removed-flag",
                "--mode",
                "fake",
                "--concurrency",
                "1",
                "--hfss-module",
                "not-a-module",
                "--runs-root",
                str(runs),
            ],
            ok=(1,),
        )
        check(phrase in flagged.stderr, "prepare_run rejects the removed module flag")
        check(not (runs / "removed-flag").exists(), "prepare_run flag creates no directory")
        for label, module_args in (
            ("empty module", ["--hfss-module", ""]),
            ("equals module", ["--hfss-module="]),
            ("repeated empty module", ["--hfss-module", "removed", "--hfss-module", ""]),
        ):
            prepared_empty = run(
                [
                    "scripts/prepare_run.py",
                    "--run-id",
                    "removed-empty",
                    "--mode",
                    "fake",
                    "--concurrency",
                    "1",
                    *module_args,
                    "--runs-root",
                    str(runs),
                ],
                ok=(1,),
            )
            check(phrase in prepared_empty.stderr, f"prepare_run rejects {label}")
            check(
                not (runs / "removed-empty").exists(),
                f"prepare_run {label} creates no directory",
            )

        env, log = _fake_slurm(temp / "tools")
        cases = (
            (["smoke", "--mode", "hfss"], "hfss smoke"),
            (["smoke", "--mode", "hfss", "--cluster", "euler"], "hfss euler smoke"),
            (["smoke", "--mode", "hfss", "--cluster", "chtc"], "hfss chtc smoke"),
            (["benchmark", "--mode", "hfss", "--caps", "1"], "hfss benchmark"),
            (["smoke", "--mode", "fake", "--hfss-module", "not-a-module"], "nonempty module"),
            (["smoke", "--mode", "fake", "--hfss-module", ""], "empty module"),
            (["smoke", "--mode", "fake", "--hfss-module="], "equals module"),
            (
                ["smoke", "--mode", "fake", "--hfss-module", "removed", "--hfss-module", ""],
                "repeated empty module",
            ),
            (["smoke", "--mode", "fake", "--hfss-module=", "--dry-run"], "dry-run equals module"),
            (
                [
                    "benchmark",
                    "--mode",
                    "fake",
                    "--caps",
                    "1",
                    "--hfss-module",
                    "removed",
                    "--hfss-module",
                    "",
                    "--dry-run",
                ],
                "dry-run repeated empty module",
            ),
            (
                ["smoke", "--mode", "fake", "--config", str(temp / "unused.json")],
                "removed config",
            ),
        )
        for extra, label in cases:
            if log.exists():
                log.unlink()
            result = run(
                [
                    "scripts/sweep.py",
                    *extra,
                    "--partition",
                    "instruction",
                    "--time",
                    "00:30:00",
                    "--mem",
                    "2G",
                    "--runs-root",
                    str(runs),
                ],
                ok=(1,),
                env=env,
            )
            check(
                "did not create a run directory" in result.stderr,
                f"{label} rejects removed input",
            )
            check("did not submit" in result.stderr, f"{label} does not submit")
            check(phrase in result.stderr, f"{label} does not fall back to fake")
            check("submitted=no" not in result.stdout, f"{label} is not a successful plan")
            check("DRY_RUN=1" not in result.stdout, f"{label} does not print a plan")
            check(not log.exists(), f"{label} does not call sbatch")
            check(not runs.exists() or not any(runs.iterdir()), f"{label} creates no run")
        if log.exists():
            log.unlink()
        allowed = run(
            [
                "scripts/sweep.py",
                "smoke",
                "--mode",
                "fake",
                "--partition",
                "instruction",
                "--time",
                "00:30:00",
                "--mem",
                "2G",
                "--runs-root",
                str(runs),
                "--dry-run",
            ],
            env=env,
        )
        check("mode=fake" in allowed.stdout, "valid fake dry-run keeps its mode")
        check("submitted=no" in allowed.stdout, "valid fake dry-run prints its plan")
        check(not log.exists(), "valid fake dry-run does not call sbatch")
        check(not runs.exists() or not any(runs.iterdir()), "valid fake dry-run creates no run")
        kept = run(
            [
                "scripts/prepare_run.py",
                "--run-id",
                "kept-fake",
                "--mode",
                "fake",
                "--concurrency",
                "1",
                "--runs-root",
                str(runs),
            ]
        )
        check("RUN_DIR=" in kept.stdout, "valid fake prepare still creates a run")
        check((runs / "kept-fake" / "manifest.json").is_file(), "valid fake manifest exists")
        submit = subprocess.run(
            [
                "bash",
                "slurm/submit_sweep.sh",
                "--run-id",
                "removed-submit",
                "--mode",
                "hfss",
                "--concurrency",
                "1",
                "--partition",
                "instruction",
                "--time",
                "00:30:00",
                "--mem",
                "2G",
            ],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=False,
        )
        check(submit.returncode != 0, "submit script rejects hfss mode")
        check(phrase in submit.stderr, "submit script does not fall back to fake")
        check("submitting" not in submit.stderr, "submit script does not reach sbatch")
        check(_run_names() == before_names, "removed commands create no default run")


def _check_known_schedule() -> None:
    with _temp_dir() as temp:
        runs = temp / "runs"
        _schedule(runs, "synth-c1", 1)
        _schedule(runs, "synth-c2", 2)
        _schedule(runs, "synth-c4", 4)
        _schedule(runs, "synth-missing", 1, skip_tasks={8})
        _schedule(runs, "synth-failed", 4, fail_tasks={8})
        _schedule(runs, "synth-no-start", 2, drop_start_tasks={1})
        output = ROOT / "analysis" / "synthetic-speedup"
        run(
            [
                "scripts/analyze_runs.py",
                "--runs",
                str(runs / "synth-c1"),
                str(runs / "synth-c2"),
                str(runs / "synth-c4"),
                str(runs / "synth-missing"),
                str(runs / "synth-failed"),
                str(runs / "synth-no-start"),
                "--output",
                str(output),
            ]
        )
        comparison = _rows(output / "comparison.csv")
        by_id = {row["run_id"]: row for row in comparison}
        check(
            set(by_id) == {"synth-c1", "synth-c2", "synth-c4"},
            "only complete timed runs are compared",
        )
        _expect_metrics(by_id["synth-c1"], first_s=80, submit_s=85, speedup=1, throughput=0.1)
        _expect_metrics(by_id["synth-c2"], first_s=40, submit_s=45, speedup=2, throughput=0.2)
        _expect_metrics(by_id["synth-c4"], first_s=20, submit_s=25, speedup=4, throughput=0.4)
        check(
            by_id["synth-c4"]["comparison_time"] == "first_start_to_last_end",
            "speedup names its clock",
        )
        check(by_id["synth-c4"]["baseline_run_id"] == "synth-c1", "concurrency 1 is the baseline")
        check(by_id["synth-c4"]["data_label"] == "FAKE", "synthetic comparison is labeled FAKE")

        summary = {row["run_id"]: row for row in _rows(output / "summary.csv")}
        missing = summary["synth-missing"]
        check(
            missing["first_start_to_last_end_s"] == "not_computable", "missing job has no makespan"
        )
        check(missing["submit_to_last_end_s"] == "not_computable", "missing job has no submit span")
        check(
            missing["speedup_first_start_to_last_end"] == "not_computable",
            "missing job has no speedup",
        )
        check("missing task 8" in missing["exclude_reason"], "missing task is named")
        check(
            missing["first_start_to_last_end_s"] != "70",
            "seven finished jobs are not a faster batch",
        )
        failed = summary["synth-failed"]
        check(failed["complete"] == "false", "failed job keeps the run incomplete")
        check(
            float(failed["first_start_to_last_end_s"]) == 20,
            "failed run still keeps its timestamps",
        )
        check(
            failed["speedup_first_start_to_last_end"] == "not_computable",
            "failed run is not a speedup",
        )
        check("injected failure" in failed["exclude_reason"], "injected failure is visible")
        quiet = summary["synth-no-start"]
        check(quiet["complete"] == "true", "a full physics table can still lack a start time")
        check(
            quiet["first_start_to_last_end_s"] == "not_computable",
            "missing start is not computable",
        )
        check(float(quiet["submit_to_last_end_s"]) == 45, "submit span can be reported on its own")
        check(
            quiet["speedup_first_start_to_last_end"] == "not_computable",
            "speedup is not taken from submit span",
        )

        failed_rows = _rows(runs / "synth-failed" / "sweep.csv")
        check(len(failed_rows) == 8, "partial sweep keeps every returned row")
        check(
            sum(row["status"] == "FAKE" for row in failed_rows) == 7,
            "successful placeholder rows remain",
        )
        errors = [row for row in failed_rows if row["status"] == "ERROR"]
        check(
            len(errors) == 1 and errors[0]["mean_E_V_per_m"] == "", "failed sweep row has no field"
        )
        check(
            len(_rows(runs / "synth-missing" / "sweep.csv")) == 7,
            "missing job is absent from the sweep",
        )

        report = json.loads((output / "report.json").read_text(encoding="utf-8"))
        check(
            report["comparison_time_definition"] == COMPARISON_TIME_DEFINITION,
            "report repeats the clock definition",
        )
        check(
            report["comparison_time"] == "first_start_to_last_end",
            "report names the comparison clock",
        )
        titles = [chart["title"] for chart in report["charts"]]
        check(
            any("FAKE" in title and "synthetic" in title for title in titles),
            "synthetic chart is marked FAKE",
        )
        chart = output / report["charts"][0]["file"]
        check(
            chart.is_file() and chart.stat().st_size > 5000,
            "synthetic comparison chart was written",
        )


def _check_ambiguous_baseline() -> None:
    with _temp_dir() as temp:
        runs = temp / "runs"
        _schedule(runs, "amb-c1a", 1)
        _schedule(runs, "amb-c1b", 1)
        _schedule(runs, "amb-c2", 2)
        output = temp / "analysis"
        run(
            [
                "scripts/analyze_runs.py",
                "--runs",
                str(runs / "amb-c1a"),
                str(runs / "amb-c1b"),
                str(runs / "amb-c2"),
                "--output",
                str(output),
            ]
        )
        check(_rows(output / "comparison.csv") == [], "two baselines produce no speedup table")
        reasons = [row["exclude_reason"] for row in _rows(output / "excluded.csv")]
        check(len(reasons) == 3, "ambiguous runs are excluded")
        check(
            all("more than once" in reason for reason in reasons), "duplicate baseline is explained"
        )


def _check_mac_campaign(snapshot_fake: bytes) -> None:
    for concurrency, run_id in ((1, "mac-fake-c1"), (2, "mac-fake-c2"), (4, "mac-fake-c4")):
        result = run(
            [
                "scripts/run_sweep.py",
                "--mode",
                "fake",
                "--concurrency",
                str(concurrency),
                "--run-id",
                run_id,
                "--list",
                "simulations/slot_widths.csv",
            ]
        )
        check("data_label=FAKE" in result.stdout, f"{run_id} announces FAKE")
        check(
            (ROOT / "runs" / run_id / "sweep.csv").read_bytes() == snapshot_fake,
            f"{run_id} physics table matches the example",
        )
        collection = json.loads(
            (ROOT / "runs" / run_id / "collection.json").read_text(encoding="utf-8")
        )
        check(collection["complete"] is True, f"{run_id} is complete")
        check(collection["data_label"] == "FAKE", f"{run_id} collection is labeled FAKE")
    output = ROOT / "analysis" / "mac-fake"
    run(
        [
            "scripts/analyze_runs.py",
            "--runs",
            "runs/mac-fake-c1",
            "runs/mac-fake-c2",
            "runs/mac-fake-c4",
            "--output",
            str(output),
        ]
    )
    comparison = _rows(output / "comparison.csv")
    check(len(comparison) == 3, "mac campaign compares three caps")
    check(all(row["data_label"] == "FAKE" for row in comparison), "mac comparison is labeled FAKE")
    check(
        all(row["speedup_first_start_to_last_end"] != "not_computable" for row in comparison),
        "mac wall-clock speedup was recorded",
    )
    check(
        all(float(row["first_start_to_last_end_s"]) > 0 for row in comparison),
        "mac batch duration is positive",
    )
    report = json.loads((output / "report.json").read_text(encoding="utf-8"))
    title = report["charts"][0]["title"]
    check(
        "FAKE" in title and "synthetic" not in title, "mac chart is marked FAKE and not synthetic"
    )
    chart = output / "comparison.png"
    check(chart.is_file() and chart.stat().st_size > 5000, "mac comparison chart was written")


def _check_real_failures() -> None:
    with _temp_dir() as temp:
        runs = temp / "runs"
        short = temp / "short.csv"
        _write_list(short, [0.5, 0.0])
        failed = run(
            [
                "scripts/run_sweep.py",
                "--mode",
                "fake",
                "--concurrency",
                "1",
                "--run-id",
                "width-failed",
                "--list",
                str(short),
                "--runs-root",
                str(runs),
            ],
            ok=(2,),
        )
        check(
            "FAKE" in failed.stdout and "ERROR" in failed.stdout,
            "a failed width still prints the good row",
        )
        rows = _rows(runs / "width-failed" / "sweep.csv")
        check(
            [row["status"] for row in rows] == ["FAKE", "ERROR"],
            "partial sweep keeps the good row and the error",
        )
        check(rows[0]["mean_E_V_per_m"] == "3.0", "the good row is still the placeholder")
        check(rows[1]["mean_E_V_per_m"] == "", "the failed row has no field")
        alone = temp / "failed-analysis"
        run(
            [
                "scripts/analyze_runs.py",
                "--runs",
                str(runs / "width-failed"),
                "--output",
                str(alone),
            ]
        )
        summary = _rows(alone / "summary.csv")[0]
        check(summary["comparable"] == "false", "failed campaign is not compared")
        check(
            summary["speedup_first_start_to_last_end"] == "not_computable",
            "failed campaign speedup is not computable",
        )

        run(
            [
                "scripts/run_sweep.py",
                "--mode",
                "fake",
                "--concurrency",
                "1",
                "--run-id",
                "drop-one",
                "--list",
                "simulations/slot_widths.csv",
                "--runs-root",
                str(runs),
            ]
        )
        shutil.rmtree(runs / "drop-one" / "jobs" / "0008")
        collected = run(["scripts/collect.py", "--run", str(runs / "drop-one")], ok=(2,))
        check("missing task 8" in collected.stderr, "collect names the missing job")
        check(
            len(_rows(runs / "drop-one" / "sweep.csv")) == 7,
            "collect keeps the seven finished rows",
        )
        dropped = temp / "dropped-analysis"
        run(
            [
                "scripts/analyze_runs.py",
                "--runs",
                str(runs / "drop-one"),
                "--output",
                str(dropped),
            ]
        )
        dropped_row = _rows(dropped / "summary.csv")[0]
        check(
            dropped_row["first_start_to_last_end_s"] == "not_computable",
            "deleted job is not a shorter batch",
        )
        check(
            dropped_row["speedup_first_start_to_last_end"] == "not_computable",
            "deleted job has no speedup",
        )

        duplicate_target = runs / "drop-one" / "jobs" / "0001" / "result.csv"
        original = duplicate_target.read_text(encoding="utf-8")
        duplicate_target.write_text(original + original.splitlines()[-1] + "\n", encoding="utf-8")
        duplicated = run(["scripts/collect.py", "--run", str(runs / "drop-one")], ok=(2,))
        check("duplicate" in duplicated.stderr, "a repeated result row is marked duplicate")

        job_list = temp / "job-one.csv"
        _write_list(job_list, [0.5])
        prepared = run(
            [
                "scripts/prepare_run.py",
                "--run-id",
                "job-cli",
                "--mode",
                "fake",
                "--concurrency",
                "1",
                "--list",
                str(job_list),
                "--runs-root",
                str(runs),
            ]
        )
        job_dir = _run_dir_from(prepared.stdout)
        job = run(["scripts/run_job.py", "--run", str(job_dir), "--task", "1"])
        check("FAKE" in job.stdout, "run_job prints FAKE")
        job_row = _only_row(job_dir / "jobs" / "0001" / "result.csv")
        check(
            job_row["status"] == "FAKE" and job_row["mean_E_V_per_m"] == "3.0",
            "run_job writes the placeholder row",
        )
        check((job_dir / "jobs" / "0001" / "log.txt").is_file(), "run_job writes a log")
        check((job_dir / "jobs" / "0001" / "meta.json").is_file(), "run_job writes timing metadata")
        missing_task = run(["scripts/run_job.py", "--run", str(job_dir), "--task", "2"], ok=(1,))
        check("outside" in missing_task.stderr, "an unknown task id is rejected")


def _check_legacy_collect(snapshot_fake: bytes) -> None:
    with _temp_dir() as temp:
        parts = temp / "parts"
        parts.mkdir()
        for index, width in enumerate(WIDTHS, start=1):
            run(
                [
                    "scripts/run_one.py",
                    str(width),
                    "--output",
                    str(parts / f"slot_{index}.csv"),
                ]
            )
        merged = temp / "sweep.csv"
        run(["scripts/collect.py", "--parts", str(parts), "--output", str(merged)])
        check(merged.read_bytes() == snapshot_fake, "legacy collect rebuilds the example table")


def _check_submit_script() -> None:
    script = ROOT / "slurm" / "submit_sweep.sh"
    array = ROOT / "slurm" / "sweep_array.sh"
    subprocess.run(["bash", "-n", str(script)], cwd=ROOT, check=True)
    subprocess.run(["bash", "-n", str(array)], cwd=ROOT, check=True)
    print("PASS shell syntax")
    result = subprocess.run(
        [
            "bash",
            str(script),
            "--run-id",
            "submit-should-not-create",
            "--mode",
            "fake",
            "--concurrency",
            "1",
        ],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    check(result.returncode != 0, "submit script fails closed without sbatch")
    check("sbatch" in result.stderr, "submit script explains that sbatch is missing")
    check(
        not (ROOT / "runs" / "submit-should-not-create").exists(),
        "missing sbatch does not create a run",
    )


def _schedule(
    runs: Path,
    run_id: str,
    concurrency: int,
    *,
    skip_tasks: set[int] | None = None,
    fail_tasks: set[int] | None = None,
    drop_start_tasks: set[int] | None = None,
) -> None:
    write_timed_run(
        runs_root=runs,
        run_id=run_id,
        concurrency=concurrency,
        widths=WIDTHS,
        job_seconds=10.0,
        queue_seconds=5.0,
        submitted_epoch=EPOCH,
        skip_tasks=skip_tasks,
        fail_tasks=fail_tasks,
        drop_start_tasks=drop_start_tasks,
    )


def _expect_metrics(
    row: dict[str, str],
    *,
    first_s: float,
    submit_s: float,
    speedup: float,
    throughput: float,
) -> None:
    run_id = row["run_id"]
    check(
        float(row["first_start_to_last_end_s"]) == first_s,
        f"{run_id} first-start duration is {first_s:g}s",
    )
    check(
        float(row["submit_to_last_end_s"]) == submit_s, f"{run_id} submit duration is {submit_s:g}s"
    )
    check(
        float(row["speedup_first_start_to_last_end"]) == speedup, f"{run_id} speedup is {speedup:g}"
    )
    check(
        float(row["throughput_first_start_to_last_end_per_s"]) == throughput,
        f"{run_id} throughput is {throughput:g}",
    )


def _reset_generated() -> None:
    for path in (
        ROOT / "runs" / "mac-fake-c1",
        ROOT / "runs" / "mac-fake-c2",
        ROOT / "runs" / "mac-fake-c4",
        ROOT / "analysis" / "mac-fake",
        ROOT / "analysis" / "synthetic-speedup",
    ):
        if path.exists():
            shutil.rmtree(path)


@contextmanager
def _temp_dir() -> Generator[Path, None, None]:
    with tempfile.TemporaryDirectory() as name:
        yield Path(name)


def _write_list(path: Path, widths: list[float]) -> None:
    lines = ["slot_width_mm", *[str(width) for width in widths]]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _rows(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def _only_row(path: Path) -> dict[str, str]:
    rows = _rows(path)
    check(len(rows) == 1, f"{path.name} has one result row")
    return rows[0] if rows else {}


def _run_dir_from(stdout: str) -> Path:
    for line in stdout.splitlines():
        if line.startswith("RUN_DIR="):
            return Path(line.split("=", 1)[1])
    raise SystemExit(f"prepare did not print RUN_DIR\n{stdout}")


def run(
    args: list[str],
    *,
    ok: tuple[int, ...] = (0,),
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        [sys.executable, *args],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
        env=env,
    )
    if result.returncode not in ok:
        raise SystemExit(
            f"FAIL command {args} -> {result.returncode}\n"
            f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
        )
    print(f"PASS command {' '.join(args[:2])} exit {result.returncode}")
    return result


def check(condition: bool, message: str) -> None:
    if condition:
        print(f"PASS {message}")
        return
    print(f"FAIL {message}")
    FAILURES.append(message)


def _check_docs() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    guide = (ROOT / "docs" / "USER_GUIDE.md").read_text(encoding="utf-8")
    array = (ROOT / "slurm" / "sweep_array.sh").read_text(encoding="utf-8")
    sweep_py = (ROOT / "scripts" / "sweep.py").read_text(encoding="utf-8")
    sweep_cli = (ROOT / "scripts" / "sweep_cli.py").read_text(encoding="utf-8")
    check("docs/USER_GUIDE.md" in readme, "README links to the user guide")
    check("docs/ADAPTIVE_SEARCH.md" in readme, "README links to the adaptive-search guide")
    check("Euler fake smoke" in readme, "README has the Euler fake check")
    check(
        "Nick" in readme and "Atharva" in readme and "Chenchen" in readme,
        "README names teammates",
    )
    check("module load ansys" not in readme + guide + array, "docs do not assume a solver module")
    check("partition=shared" not in array, "array script does not pin a partition")
    check("instruction" in guide and "sinfo" in guide, "guide says to confirm the partition")
    check("another scheduler" in guide, "guide covers a non-Slurm lab")
    check("If the lab uses Slurm" in guide, "user guide has a Slurm section")
    check("HTCondor" in guide, "guide covers HTCondor")
    check("not_computable" in guide, "user guide names not_computable")
    check("openEMS scheduling is not connected" in guide, "guide separates fake tools from openEMS")
    check("--mode hfss" not in guide and "--mode hfss" not in readme, "docs do not teach hfss mode")
    check(
        "python3 scripts/run_sweep.py --mode fake --concurrency 1 --run-id mac-fake-c1" in guide,
        "user guide has the local sweep command",
    )
    check("bash slurm/submit_sweep.sh" in guide, "user guide has the single-cap submit command")
    check("python3 scripts/analyze_runs.py" in guide, "user guide has the analysis command")
    check(
        "does not send an Euler job to CHTC" in sweep_cli,
        "help says cluster does not transfer the job",
    )
    check(
        "Euler is the benchmark site" not in readme + guide,
        "Euler is not called the benchmark site",
    )
    check("Python 3.11" in sweep_py, "old Python is told how to recover")
    check(
        "requirements-analysis.txt" in sweep_cli, "missing matplotlib names its requirements file"
    )
    check(COMPARISON_TIME_DEFINITION in guide, "user guide repeats the comparison clock")


def _check_user_entry(snapshot_fake: bytes) -> None:
    _check_help()
    _check_matplotlib_message()
    _check_missing_sbatch()
    with _temp_dir() as temp:
        env, log = _fake_slurm(temp)
        _check_dry_run(env, log)
        _check_chtc_report_is_separate(temp, env)
        _check_simulated_smoke(temp, env, log)
        _check_simulated_benchmark(temp)
        _check_simulated_failure(temp)
    first_dirs = _check_demo(snapshot_fake)
    _check_demo_report(first_dirs, snapshot_fake)
    second_dirs = _check_demo(snapshot_fake)
    check(first_dirs != second_dirs, "a second demo uses new run directories")
    for path in first_dirs:
        check(path.is_dir(), "a second demo keeps the first run directories")


def _check_help() -> None:
    overview = run(["scripts/sweep.py", "--help"]).stdout
    for phrase in (
        "demo",
        "smoke",
        "benchmark",
        "report",
        "python3 scripts/sweep.py demo",
        "--dry-run",
        "--caps",
        "--partition",
    ):
        check(phrase in overview, f"top-level help mentions {phrase}")
    smoke = run(["scripts/sweep.py", "smoke", "--help"]).stdout
    check(
        "--mode" in smoke and "--time" in smoke and "--mem" in smoke,
        "smoke help lists required arguments",
    )
    check("python3 scripts/sweep.py smoke" in smoke, "smoke help has a copy-paste example")
    check("0.5" in smoke, "smoke help shows the default slot")
    benchmark = run(["scripts/sweep.py", "benchmark", "--help"]).stdout
    check(
        "--caps" in benchmark and "--dry-run" in benchmark, "benchmark help lists caps and dry-run"
    )
    check(
        "python3 scripts/sweep.py benchmark" in benchmark, "benchmark help has a copy-paste example"
    )


def _check_matplotlib_message() -> None:
    with _temp_dir() as temp:
        (temp / "sitecustomize.py").write_text(
            "import builtins\n"
            "_real_import = builtins.__import__\n"
            "def _block_matplotlib(name, *args, **kwargs):\n"
            "    if name == 'matplotlib' or name.startswith('matplotlib.'):\n"
            "        raise ImportError('blocked for test')\n"
            "    return _real_import(name, *args, **kwargs)\n"
            "builtins.__import__ = _block_matplotlib\n",
            encoding="utf-8",
        )
        env = os.environ.copy()
        env["PYTHONPATH"] = str(temp)
        result = subprocess.run(
            [sys.executable, "scripts/sweep.py", "demo"],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=False,
            env=env,
        )
    check(result.returncode == 1, "missing matplotlib exits nonzero")
    check(
        "requirements-analysis.txt" in result.stderr,
        "missing matplotlib says how to install it",
    )
    check("RUN_DIR=" not in result.stdout, "missing matplotlib does not start a demo")


def _check_missing_sbatch() -> None:
    env = os.environ.copy()
    env.pop("RYDBERG_SBATCH", None)
    env.pop("RYDBERG_SQUEUE", None)
    env["PATH"] = "/usr/bin:/bin"
    before = _run_names()
    result = run(
        [
            "scripts/sweep.py",
            "smoke",
            "--mode",
            "fake",
            "--partition",
            "instruction",
            "--time",
            "00:30:00",
            "--mem",
            "2G",
        ],
        ok=(1,),
        env=env,
    )
    check("sbatch" in result.stderr, "missing sbatch is explained")
    check(
        "Euler" in result.stderr and "demo" in result.stderr,
        "missing sbatch points at Euler and demo",
    )
    check(_run_names() == before, "missing sbatch does not create a run directory")


def _check_dry_run(env: dict[str, str], log: Path) -> None:
    before = _run_names()
    if log.exists():
        log.unlink()
    result = run(
        [
            "scripts/sweep.py",
            "smoke",
            "--mode",
            "fake",
            "--partition",
            "instruction",
            "--time",
            "00:30:00",
            "--mem",
            "2G",
            "--dry-run",
        ],
        env=env,
    )
    text = result.stdout
    for phrase in (
        "mode=fake",
        "designs=1",
        "caps=1",
        "cluster=euler",
        "scheduler=slurm",
        "partition=instruction",
        "time_limit=00:30:00",
        "memory=2G",
        "slot_width_mm=0.5",
        "submitted=no",
        "planned_array=1-1%1",
    ):
        check(phrase in text, f"smoke dry-run prints {phrase}")
    planned = _planned_dirs(text)
    check(planned != [], "smoke dry-run names a planned directory")
    check(
        all(not path.exists() for path in planned), "smoke dry-run does not create a run directory"
    )
    check(not log.exists(), "smoke dry-run does not call sbatch")
    check(_run_names() == before, "smoke dry-run adds no run directory")

    if log.exists():
        log.unlink()
    listed = run(
        [
            "scripts/sweep.py",
            "benchmark",
            "--mode",
            "fake",
            "--caps",
            "1",
            "2",
            "4",
            "--partition",
            "instruction",
            "--time",
            "00:30:00",
            "--mem",
            "2G",
            "--dry-run",
        ],
        env=env,
    )
    body = listed.stdout
    check(
        "designs=8" in body and "caps=1,2,4" in body,
        "benchmark dry-run counts the design list and caps",
    )
    check("submitted=no" in body, "benchmark dry-run does not submit")
    check(not log.exists(), "benchmark dry-run does not call sbatch")
    check(
        all(not path.exists() for path in _planned_dirs(body)), "benchmark dry-run creates no run"
    )


def _check_chtc_report_is_separate(temp: Path, env: dict[str, str]) -> None:
    euler = run(_slurm_smoke(temp / "euler-labeled", cluster="euler"), env=env)
    chtc = run(_slurm_smoke(temp / "chtc-labeled", cluster="chtc"), env=env)
    euler_dir = _all_run_dirs(euler.stdout)[0]
    chtc_dir = _all_run_dirs(chtc.stdout)[0]
    output = temp / "split-report"
    reported = run(
        [
            "scripts/sweep.py",
            "report",
            str(euler_dir),
            str(chtc_dir),
            "--output",
            str(output),
        ]
    )
    check("cluster=euler" in reported.stdout, "report shows the Euler label")
    check("cluster=chtc" in reported.stdout, "report shows the CHTC label")
    check("GROUPS=2" in reported.stdout, "Euler fake and CHTC-labeled runs stay apart")
    check("Do not mix" in reported.stdout, "report warns not to mix those runs")
    charts = list(output.glob("comparison*.png"))
    check(len(charts) == 2, "each site gets its own chart")
    check(all(chart.stat().st_size > 0 for chart in charts), "CHTC-labeled report writes charts")
    groups = {
        comparison_group(load_manifest(path / "manifest.json")) for path in (euler_dir, chtc_dir)
    }
    check(len(groups) == 2, "the comparison identity includes the cluster label")


def _check_simulated_smoke(temp: Path, env: dict[str, str], log: Path) -> None:
    if log.exists():
        log.unlink()
    runs = temp / "smoke-runs"
    result = run(
        _slurm_smoke(runs),
        env=env,
    )
    submits = _submit_lines(log)
    check(submits == ["SUBMIT array=1-1%1"], "smoke submits exactly one one-task job")
    check(
        "complete=yes" in result.stdout and "data_label=FAKE" in result.stdout,
        "smoke collects a fake row",
    )
    run_dir = _all_run_dirs(result.stdout)[0]
    row = _only_row(run_dir / "sweep.csv")
    check(
        row["slot_width_mm"] == "0.5" and row["status"] == "FAKE",
        "smoke result is the 0.5 mm fake row",
    )
    manifest = load_manifest(run_dir / "manifest.json")
    check(
        manifest.execution.cluster == "simulated-slurm",
        "simulated smoke is not labeled as real Euler",
    )


def _check_simulated_benchmark(temp: Path) -> None:
    tools, log = _fake_slurm(temp / "bench-tools")
    runs = temp / "bench-runs"
    result = run(
        _slurm_benchmark(runs, "1", "2", "4"),
        env=tools,
    )
    check(
        _submit_lines(log)
        == [
            "SUBMIT array=1-8%1",
            "SUBMIT array=1-8%2",
            "SUBMIT array=1-8%4",
        ],
        "benchmark submits the next cap only after the previous one",
    )
    run_dirs = _all_run_dirs(result.stdout)
    check(len(run_dirs) == 3, "benchmark records three run directories")
    check(all(_collection_complete(path) for path in run_dirs), "benchmark caps are complete")
    groups = {comparison_group(load_manifest(path / "manifest.json")) for path in run_dirs}
    check(len(groups) == 1, "benchmark caps share one comparison identity")
    first = load_manifest(run_dirs[0] / "manifest.json").execution
    for path in run_dirs[1:]:
        other = load_manifest(path / "manifest.json").execution
        check(other.partition == first.partition, "benchmark caps use one partition")
        check(other.time_limit == first.time_limit, "benchmark caps use one time limit")
        check(other.memory == first.memory, "benchmark caps use one memory")
        check(other.cluster == "simulated-slurm", "benchmark cluster is the simulated label")


def _check_simulated_failure(temp: Path) -> None:
    env, log = _fake_slurm(temp / "fail-tools")
    env["FAIL_CAP"] = "2"
    runs = temp / "fail-runs"
    result = run(
        _slurm_benchmark(runs, "1", "2", "4"),
        ok=(2,),
        env=env,
    )
    submits = _submit_lines(log)
    check(
        submits == ["SUBMIT array=1-8%1", "SUBMIT array=1-8%2"],
        "a failed cap stops the next submit",
    )
    check(all("%4" not in line for line in submits), "the unstarted cap is absent from sbatch")
    check("log" in result.stderr, "a failed cap points at a log")
    check("STOPPED=1" in result.stdout, "a failed cap prints STOPPED")
    run_dirs = _all_run_dirs(result.stdout)
    check(len(run_dirs) == 2, "the failed campaign keeps the submitted directories")
    check(_collection_complete(run_dirs[0]), "the finished cap is kept and complete")
    check(not _collection_complete(run_dirs[1]), "the failed cap is incomplete")
    check(
        not (runs / run_dirs[1].name.replace("-c2", "-c4")).exists(),
        "the next cap directory was not created",
    )


def _check_demo(snapshot_fake: bytes) -> list[Path]:
    result = run(["scripts/sweep.py", "demo"])
    check("data_label=FAKE" in result.stdout, "demo labels the rows FAKE")
    check(
        "not an Euler or cluster measurement" in result.stdout,
        "demo says these times are local placeholders",
    )
    run_dirs = _all_run_dirs(result.stdout)
    check(len(run_dirs) == 3, "demo runs caps 1, 2, and 4")
    for path in run_dirs:
        check(
            (path / "sweep.csv").read_bytes() == snapshot_fake,
            f"{path.name} matches the example table",
        )
    report = json.loads(
        Path(_field(result.stdout, "CHART")).parent.joinpath("report.json").read_text()
    )
    titles = [chart["title"] for chart in report["charts"]]
    check(any("FAKE" in title for title in titles), "demo chart is labeled FAKE")
    check(Path(_field(result.stdout, "CHART")).stat().st_size > 0, "demo writes a chart file")
    check("EXCLUDED=none" in result.stdout, "a complete demo excludes nothing")
    return run_dirs


def _check_demo_report(run_dirs: list[Path], snapshot_fake: bytes) -> None:
    with _temp_dir() as temp:
        output = temp / "report"
        result = run(
            [
                "scripts/sweep.py",
                "report",
                *[str(path) for path in run_dirs],
                "--output",
                str(output),
            ]
        )
        check(
            "TABLE=" in result.stdout and "CHART=" in result.stdout,
            "report prints its output paths",
        )
        check("EXCLUDED=none" in result.stdout, "report shows that the demo runs were kept")
        check((output / "comparison.csv").is_file(), "report writes the comparison table")
        report = json.loads((output / "report.json").read_text(encoding="utf-8"))
        titles = [chart["title"] for chart in report["charts"]]
        check(any("FAKE" in title for title in titles), "report chart is labeled FAKE")
        check(
            COMPARISON_TIME_DEFINITION in (output / "report.json").read_text(encoding="utf-8"),
            "report keeps the clock definition",
        )
        rows = _rows(output / "comparison.csv")
        check(len(rows) == 3, "report compares the three demo caps")
        check(all(row["data_label"] == "FAKE" for row in rows), "report rows stay FAKE")
        check(rows[0]["n_expected"] == "8", "report still has eight designs")
        check(
            (run_dirs[0] / "sweep.csv").read_bytes() == snapshot_fake,
            "report leaves the example physics in place",
        )

        missing_root = temp / "missing-runs"
        write_timed_run(
            runs_root=missing_root,
            run_id="cli-missing",
            concurrency=1,
            widths=WIDTHS,
            job_seconds=10,
            queue_seconds=5,
            submitted_epoch=EPOCH,
            skip_tasks={8},
        )
        mixed = temp / "mixed"
        mixed_result = run(
            [
                "scripts/sweep.py",
                "report",
                str(run_dirs[0]),
                str(missing_root / "cli-missing"),
                "--output",
                str(mixed),
            ]
        )
        excluded = [
            line for line in mixed_result.stdout.splitlines() if line.startswith("EXCLUDED=")
        ]
        check(
            any(line.startswith("EXCLUDED=cli-missing:") for line in excluded),
            "report names the excluded run",
        )
        check("EXCLUDED=none" not in mixed_result.stdout, "a missing job is not silently included")
        check(
            "GROUPS=2" in mixed_result.stdout, "local and synthetic runs are separate comparisons"
        )
        check("Do not mix" in mixed_result.stdout, "report warns when environments differ")


def _fake_slurm(directory: Path) -> tuple[dict[str, str], Path]:
    directory.mkdir(parents=True, exist_ok=True)
    log = directory / "sbatch.log"
    sbatch = directory / "sbatch"
    squeue = directory / "squeue"
    sbatch.write_text(f"#!{sys.executable}\n{_FAKE_SBATCH}", encoding="utf-8")
    squeue.write_text(f"#!{sys.executable}\nimport sys\nsys.exit(0)\n", encoding="utf-8")
    sbatch.chmod(0o755)
    squeue.chmod(0o755)
    env = os.environ.copy()
    env["RYDBERG_SBATCH"] = str(sbatch)
    env["RYDBERG_SQUEUE"] = str(squeue)
    env["SBATCH_LOG"] = str(log)
    env["REPO_ROOT"] = str(ROOT)
    env.pop("FAIL_CAP", None)
    return env, log


def _slurm_smoke(runs: Path, mode: str = "fake", cluster: str | None = None) -> list[str]:
    if cluster is None:
        cluster = "simulated-slurm"
    return [
        "scripts/sweep.py",
        "smoke",
        "--mode",
        mode,
        "--cluster",
        cluster,
        "--partition",
        "instruction",
        "--time",
        "00:30:00",
        "--mem",
        "2G",
        "--runs-root",
        str(runs),
    ]


def _slurm_benchmark(
    runs: Path,
    *caps: str,
    list_path: Path | None = None,
    mode: str = "fake",
    cluster: str | None = None,
) -> list[str]:
    if cluster is None:
        cluster = "simulated-slurm"
    command = [
        "scripts/sweep.py",
        "benchmark",
        "--mode",
        mode,
        "--caps",
        *caps,
        "--cluster",
        cluster,
        "--partition",
        "instruction",
        "--time",
        "00:30:00",
        "--mem",
        "2G",
        "--runs-root",
        str(runs),
    ]
    if list_path is not None:
        command.extend(["--list", str(list_path)])
    return command


def _submit_lines(log: Path) -> list[str]:
    if not log.is_file():
        return []
    return [
        line for line in log.read_text(encoding="utf-8").splitlines() if line.startswith("SUBMIT ")
    ]


def _planned_dirs(text: str) -> list[Path]:
    return [
        Path(line.split("=", 1)[1])
        for line in text.splitlines()
        if line.startswith("planned_run_dir=")
    ]


def _all_run_dirs(text: str) -> list[Path]:
    return [
        Path(line.split("=", 1)[1]) for line in text.splitlines() if line.startswith("RUN_DIR=")
    ]


def _field(text: str, name: str) -> str:
    prefix = f"{name}="
    for line in text.splitlines():
        if line.startswith(prefix):
            return line[len(prefix) :]
    raise SystemExit(f"missing {name} in:\n{text}")


def _collection_complete(run_dir: Path) -> bool:
    payload = json.loads((run_dir / "collection.json").read_text(encoding="utf-8"))
    return payload.get("complete") is True


def _run_names() -> set[str]:
    root = ROOT / "runs"
    if not root.exists():
        return set()
    return {path.name for path in root.iterdir()}


_FAKE_SBATCH = """\
import os
import re
import subprocess
import sys
from pathlib import Path

log = Path(os.environ["SBATCH_LOG"])
argv = sys.argv[1:]
array = ""
export = ""
for arg in argv:
    if arg.startswith("--array="):
        array = arg.split("=", 1)[1]
    elif arg.startswith("--export="):
        export = arg.split("=", 1)[1]
with log.open("a", encoding="utf-8") as handle:
    handle.write(f"SUBMIT array={array}\\n")
match = re.fullmatch(r"(\\d+)-(\\d+)%(\\d+)", array)
if match is None:
    sys.stderr.write(f"unparsed array {array}\\n")
    raise SystemExit(1)
run_dir = ""
for part in export.split(","):
    if part.startswith("RUN_DIR="):
        run_dir = part.split("=", 1)[1]
print("Submitted batch job 4242", flush=True)
if os.environ.get("FAIL_CAP", "") == match.group(3):
    raise SystemExit(0)
repo = os.environ["REPO_ROOT"]
start = int(match.group(1))
stop = int(match.group(2))
for task in range(start, stop + 1):
    subprocess.run(
        [sys.executable, "scripts/run_job.py", "--run", run_dir, "--task", str(task)],
        cwd=repo,
        check=False,
    )
"""


if __name__ == "__main__":
    sys.exit(main())
