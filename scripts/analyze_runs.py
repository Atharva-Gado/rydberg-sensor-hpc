"""Compare completed batch runs and write a CSV plus a chart.

Pass the run directories a teammate sent back. Only runs with the same
mode, design list, simulation settings, timing source, cluster, and
per-job resources are compared.
Concurrency 1 is the baseline. Incomplete runs and runs without enough
timestamps stay in the summary and out of the speedup table.

Speedup and throughput use the first-start-to-last-end clock. See
COMPARISON_TIME_DEFINITION in workflow.py and in report.json.

Example:
    python scripts/analyze_runs.py \\
        --runs runs/mac-fake-c1 runs/mac-fake-c2 runs/mac-fake-c4 \\
        --output analysis/mac-fake
"""

import argparse
import csv
import json
import sys
import textwrap
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from workflow import (
    BASELINE_CONCURRENCY,
    COMPARISON_TIME,
    COMPARISON_TIME_DEFINITION,
    NOT_COMPUTABLE,
    RunAssessment,
    WorkflowError,
    collect_run,
    comparison_group,
    format_metric,
    format_number,
)

SUMMARY_COLUMNS = [
    "run_id",
    "run_dir",
    "mode",
    "data_label",
    "timing_source",
    "concurrency",
    "comparison_group",
    "design_list_sha256",
    "settings_sha256",
    "n_expected",
    "n_present",
    "n_ok",
    "n_failed",
    "n_missing",
    "n_duplicate",
    "complete",
    "submit_to_last_end_s",
    "first_start_to_last_end_s",
    "speedup_first_start_to_last_end",
    "throughput_first_start_to_last_end_per_s",
    "comparison_time",
    "comparable",
    "exclude_reason",
]

COMPARISON_COLUMNS = [
    "run_id",
    "mode",
    "data_label",
    "timing_source",
    "concurrency",
    "n_expected",
    "submit_to_last_end_s",
    "first_start_to_last_end_s",
    "speedup_first_start_to_last_end",
    "throughput_first_start_to_last_end_per_s",
    "comparison_time",
    "baseline_run_id",
    "comparison_group",
]

JOB_COLUMNS = [
    "run_id",
    "job_id",
    "task_id",
    "slot_width_mm",
    "status",
    "result_status",
    "started_at",
    "ended_at",
    "job_elapsed_s",
    "error",
    "slurm_job_id",
    "data_label",
]

JOB_ELAPSED_DEFINITION = (
    "job_elapsed_s is how long one job ran. It is not the batch comparison time."
)


@dataclass
class Summary:
    assessment: RunAssessment
    group: str
    comparable: bool
    exclude_reason: str
    speedup: float | None
    throughput: float | None
    baseline_run_id: str


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=Path, nargs="+", required=True)
    parser.add_argument("--output", type=Path, required=True)
    namespace = parser.parse_args(arguments)
    output = namespace.output
    raw_runs = namespace.runs
    if not isinstance(raw_runs, list) or not isinstance(output, Path):
        print("error: invalid arguments", file=sys.stderr)
        return 1
    paths: list[Path] = []
    for entry in cast(list[object], raw_runs):
        if not isinstance(entry, Path):
            print("error: invalid arguments", file=sys.stderr)
            return 1
        paths.append(entry)
    try:
        pyplot = _pyplot()
        assessments = [collect_run(path) for path in paths]
    except WorkflowError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    summaries = _summarize(assessments)
    output.mkdir(parents=True, exist_ok=True)
    _write_csv(output / "summary.csv", SUMMARY_COLUMNS, [_summary_row(item) for item in summaries])
    comparable = [item for item in summaries if item.comparable]
    _write_csv(
        output / "comparison.csv",
        COMPARISON_COLUMNS,
        [_comparison_row(item) for item in comparable],
    )
    _write_csv(
        output / "excluded.csv",
        SUMMARY_COLUMNS,
        [_summary_row(item) for item in summaries if not item.comparable],
    )
    _write_csv(output / "jobs.csv", JOB_COLUMNS, _job_rows(summaries))
    charts = _write_charts(output, summaries, pyplot)
    report = {
        "comparison_time": COMPARISON_TIME,
        "comparison_time_definition": COMPARISON_TIME_DEFINITION,
        "baseline_concurrency": BASELINE_CONCURRENCY,
        "job_elapsed_definition": JOB_ELAPSED_DEFINITION,
        "charts": charts,
        "comparable_run_ids": [item.assessment.manifest.run_id for item in comparable],
        "excluded_run_ids": [
            item.assessment.manifest.run_id for item in summaries if not item.comparable
        ],
    }
    (output / "report.json").write_text(
        json.dumps(report, indent=2) + "\n",
        encoding="utf-8",
    )
    _print_table(summaries)
    print(COMPARISON_TIME_DEFINITION)
    print(f"wrote {output.resolve()}")
    return 0


def _summarize(assessments: list[RunAssessment]) -> list[Summary]:
    grouped: dict[str, list[RunAssessment]] = {}
    for assessment in assessments:
        grouped.setdefault(comparison_group(assessment.manifest), []).append(assessment)
    summaries: list[Summary] = []
    for group, members in grouped.items():
        candidates = [
            item for item in members if item.complete and item.first_start_to_last_end_s is not None
        ]
        counts: dict[int, int] = {}
        for item in candidates:
            counts[item.manifest.concurrency] = counts.get(item.manifest.concurrency, 0) + 1
        baseline_ambiguous = counts.get(BASELINE_CONCURRENCY, 0) > 1
        baselines = [
            item for item in candidates if item.manifest.concurrency == BASELINE_CONCURRENCY
        ]
        baseline = baselines[0] if len(baselines) == 1 else None
        candidate_ids = {id(item) for item in candidates}
        for item in members:
            reason = _exclude_reason(
                item,
                counts,
                baseline_ambiguous=baseline_ambiguous,
                has_baseline=baseline is not None,
                is_candidate=id(item) in candidate_ids,
            )
            speedup: float | None = None
            throughput: float | None = None
            baseline_run_id = ""
            own_span = item.first_start_to_last_end_s
            base_span = None if baseline is None else baseline.first_start_to_last_end_s
            if (
                reason == ""
                and own_span is not None
                and base_span is not None
                and baseline is not None
            ):
                speedup = base_span / own_span
                throughput = item.n_expected / own_span
                baseline_run_id = baseline.manifest.run_id
            summaries.append(
                Summary(
                    assessment=item,
                    group=group,
                    comparable=reason == "",
                    exclude_reason=reason,
                    speedup=speedup,
                    throughput=throughput,
                    baseline_run_id=baseline_run_id,
                )
            )
    summaries.sort(
        key=lambda item: (
            item.group,
            item.assessment.manifest.concurrency,
            item.assessment.manifest.run_id,
        )
    )
    return summaries


def _exclude_reason(
    item: RunAssessment,
    counts: dict[int, int],
    *,
    baseline_ambiguous: bool,
    has_baseline: bool,
    is_candidate: bool,
) -> str:
    if not item.complete:
        return "; ".join(item.reasons) or "results are incomplete"
    if not is_candidate or item.first_start_to_last_end_s is None:
        return "; ".join(item.time_reasons) or "timing is incomplete"
    if baseline_ambiguous:
        return "concurrency 1 baseline appears more than once; speedup is ambiguous"
    concurrency = item.manifest.concurrency
    if counts.get(concurrency, 0) > 1:
        return f"concurrency {concurrency} appears more than once; speedup is ambiguous"
    if not has_baseline:
        return (
            "no concurrency-1 baseline with the same mode, design list, "
            "simulation settings, timing source, cluster, and per-job resources"
        )
    return ""


def _summary_row(item: Summary) -> dict[str, str]:
    run = item.assessment
    manifest = run.manifest
    return {
        "run_id": manifest.run_id,
        "run_dir": str(run.run_dir),
        "mode": manifest.mode,
        "data_label": manifest.data_label,
        "timing_source": manifest.timing_source,
        "concurrency": str(manifest.concurrency),
        "comparison_group": item.group,
        "design_list_sha256": manifest.design_list_sha256,
        "settings_sha256": manifest.settings_sha256,
        "n_expected": str(run.n_expected),
        "n_present": str(run.n_present),
        "n_ok": str(run.n_ok),
        "n_failed": str(run.n_failed),
        "n_missing": str(run.n_missing),
        "n_duplicate": str(run.n_duplicate),
        "complete": str(run.complete).lower(),
        "submit_to_last_end_s": format_metric(run.submit_to_last_end_s),
        "first_start_to_last_end_s": format_metric(run.first_start_to_last_end_s),
        "speedup_first_start_to_last_end": format_metric(item.speedup),
        "throughput_first_start_to_last_end_per_s": format_metric(item.throughput),
        "comparison_time": COMPARISON_TIME,
        "comparable": str(item.comparable).lower(),
        "exclude_reason": item.exclude_reason,
    }


def _comparison_row(item: Summary) -> dict[str, str]:
    row = _summary_row(item)
    return {column: row[column] for column in COMPARISON_COLUMNS if column != "baseline_run_id"} | {
        "baseline_run_id": item.baseline_run_id,
        "comparison_group": item.group,
    }


def _job_rows(summaries: list[Summary]) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for item in summaries:
        for job in item.assessment.jobs:
            elapsed: str
            if (
                job.started_epoch is None
                or job.ended_epoch is None
                or job.ended_epoch < job.started_epoch
            ):
                elapsed = NOT_COMPUTABLE
            else:
                elapsed = format_metric(job.ended_epoch - job.started_epoch)
            rows.append(
                {
                    "run_id": item.assessment.manifest.run_id,
                    "job_id": job.job_id,
                    "task_id": str(job.task_id),
                    "slot_width_mm": format_number(job.slot_width_mm),
                    "status": job.status,
                    "result_status": job.result_status,
                    "started_at": job.started_at,
                    "ended_at": job.ended_at,
                    "job_elapsed_s": elapsed,
                    "error": job.error,
                    "slurm_job_id": job.slurm_job_id,
                    "data_label": job.data_label,
                }
            )
    return rows


def _write_csv(path: Path, columns: list[str], rows: list[dict[str, str]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def _write_charts(output: Path, summaries: list[Summary], pyplot: Any) -> list[dict[str, str]]:
    grouped: dict[str, list[Summary]] = {}
    for item in summaries:
        if item.comparable:
            grouped.setdefault(item.group, []).append(item)
    charts: list[dict[str, str]] = []
    if not grouped:
        title = _empty_title(summaries)
        _write_empty_chart(output / "comparison.png", title, summaries, pyplot)
        charts.append({"file": "comparison.png", "title": title, "comparison_group": ""})
        return charts
    items = list(grouped.items())
    for index, (group, rows) in enumerate(items, start=1):
        name = "comparison.png" if len(items) == 1 else f"comparison-{index}.png"
        title = _chart_title(rows[0])
        _write_comparison_chart(output / name, title, rows, pyplot)
        charts.append({"file": name, "title": title, "comparison_group": group})
    return charts


def _chart_title(item: Summary) -> str:
    manifest = item.assessment.manifest
    if manifest.mode == "fake" and manifest.timing_source == "synthetic":
        return "FAKE — synthetic timing for the comparison check, not an HFSS result"
    if manifest.mode == "fake":
        return "FAKE — placeholder fields, not an HFSS result"
    if manifest.timing_source == "synthetic":
        return "Synthetic timing — not a measured HFSS batch"
    return "HFSS batch concurrency"


def _empty_title(summaries: list[Summary]) -> str:
    labels = {item.assessment.manifest.data_label for item in summaries}
    if labels == {"FAKE"}:
        return "FAKE — no runs were eligible for a speedup comparison"
    return "No runs were eligible for a speedup comparison"


def _write_comparison_chart(
    path: Path,
    title: str,
    rows: list[Summary],
    pyplot: Any,
) -> None:
    plt = pyplot
    ordered = sorted(rows, key=lambda item: item.assessment.manifest.concurrency)
    labels = [str(item.assessment.manifest.concurrency) for item in ordered]
    positions = list(range(len(ordered)))
    first_values = [item.assessment.first_start_to_last_end_s or 0.0 for item in ordered]
    submit_values = [
        item.assessment.submit_to_last_end_s
        if item.assessment.submit_to_last_end_s is not None
        else float("nan")
        for item in ordered
    ]
    speedups = [item.speedup or 0.0 for item in ordered]
    throughputs = [item.throughput or 0.0 for item in ordered]
    ideal = [item.assessment.manifest.concurrency / BASELINE_CONCURRENCY for item in ordered]
    fig, axes = plt.subplots(1, 3, figsize=(11.8, 4.8))
    duration, speedup_axis, throughput_axis = axes
    width = 0.36
    duration.bar(
        [pos - width / 2 for pos in positions],
        first_values,
        width,
        label="First start → last end (used for speedup)",
        color="#1f4e79",
    )
    duration.bar(
        [pos + width / 2 for pos in positions],
        submit_values,
        width,
        label="Submit → last end (not used for speedup)",
        color="#98a2b3",
    )
    duration.set_ylabel("Batch duration (s)")
    speedup_axis.bar(positions, speedups, color="#1f4e79", width=0.6)
    speedup_axis.plot(
        positions,
        ideal,
        linestyle="--",
        marker="o",
        color="#b42318",
        label="Linear speedup",
    )
    speedup_axis.set_ylabel("Speedup vs concurrency 1")
    throughput_axis.bar(positions, throughputs, color="#1f4e79", width=0.6)
    throughput_axis.set_ylabel("Designs per second")
    for axis in (duration, speedup_axis, throughput_axis):
        axis.set_xticks(positions, labels)
        axis.set_xlabel("Concurrency cap")
        axis.set_ylim(bottom=0)
        axis.grid(axis="y", color="#e6e6e6")
        axis.set_axisbelow(True)
    fig.legend(
        *duration.get_legend_handles_labels(),
        loc="upper left",
        bbox_to_anchor=(0.08, 0.90),
        frameon=False,
        fontsize=8,
    )
    fig.legend(
        *speedup_axis.get_legend_handles_labels(),
        loc="upper left",
        bbox_to_anchor=(0.40, 0.90),
        frameon=False,
        fontsize=8,
    )
    fig.suptitle(title, fontsize=12, fontweight="bold")
    _mark_fake(fig, title)
    fig.text(
        0.01,
        0.01,
        textwrap.fill(COMPARISON_TIME_DEFINITION, width=150),
        fontsize=7.5,
        ha="left",
        va="bottom",
    )
    fig.tight_layout(rect=(0.0, 0.14, 1.0, 0.80))
    fig.savefig(path, dpi=140)
    plt.close(fig)


def _write_empty_chart(
    path: Path,
    title: str,
    summaries: list[Summary],
    pyplot: Any,
) -> None:
    plt = pyplot
    fig, axis = plt.subplots(figsize=(8.5, 3.4))
    axis.axis("off")
    lines = ["No runs were eligible for a speedup comparison.", "See excluded.csv."]
    for item in summaries[:6]:
        if item.exclude_reason:
            lines.append(f"{item.assessment.manifest.run_id}: {item.exclude_reason}")
    axis.text(0.5, 0.55, "\n".join(lines), ha="center", va="center", fontsize=9, wrap=True)
    fig.suptitle(title, fontsize=12, fontweight="bold")
    _mark_fake(fig, title)
    fig.tight_layout()
    fig.savefig(path, dpi=140)
    plt.close(fig)


def _mark_fake(fig: Any, title: str) -> None:
    if "FAKE" not in title:
        return
    fig.text(
        0.985,
        0.98,
        "FAKE",
        color="white",
        fontsize=12,
        fontweight="bold",
        ha="right",
        va="top",
        bbox={"boxstyle": "round,pad=0.3", "facecolor": "#b42318", "edgecolor": "none"},
    )


def _print_table(summaries: list[Summary]) -> None:
    print(
        f"{'run_id':<24} {'mode':<6} {'cap':>3} {'complete':>8} "
        f"{'first_s':>14} {'submit_s':>14} {'speedup':>14} {'per_s':>12} label"
    )
    for item in summaries:
        run = item.assessment
        print(
            f"{run.manifest.run_id:<24} {run.manifest.mode:<6} "
            f"{run.manifest.concurrency:>3} {str(run.complete).lower():>8} "
            f"{format_metric(run.first_start_to_last_end_s):>14} "
            f"{format_metric(run.submit_to_last_end_s):>14} "
            f"{format_metric(item.speedup):>14} "
            f"{format_metric(item.throughput):>12} {run.manifest.data_label}"
        )
        if item.exclude_reason:
            print(f"  excluded: {item.exclude_reason}")


def _pyplot() -> Any:
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError as exc:
        raise SystemExit(
            "error: matplotlib is required for analysis plots. "
            "Install it with: python3 -m pip install -r requirements-analysis.txt"
        ) from exc
    return plt


if __name__ == "__main__":
    sys.exit(main())
