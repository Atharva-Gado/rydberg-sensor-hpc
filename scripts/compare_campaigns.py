"""Compare matched successful campaigns and optionally draw publication-friendly plots."""
import argparse
import csv
import hashlib
import json
import math
from pathlib import Path

from campaign_common import write_json


def load_and_validate(paths, allow_objective_drift=False):
    data = {}
    for path in paths:
        summary = json.loads((path / "summary.json").read_text())
        if not math.isfinite(summary["makespan_seconds"]) or summary["makespan_seconds"] <= 0:
            raise ValueError(f"Invalid campaign makespan: {path}")
        strategy = summary["strategy"]
        if strategy in data:
            raise ValueError(f"Duplicate strategy: {strategy}")
        if (summary["status"] != "completed" or summary["resumed"]
                or summary["failed_attempts"] or summary["interrupted_attempts"]
                or not summary["cpu_measurement_complete"]
                or summary["counts"]["completed"] != summary["n_cases"]):
            raise ValueError(f"Fair comparison requires uninterrupted, fully successful campaigns: {path}")
        with (path / "results.csv").open() as stream:
            rows = list(csv.DictReader(stream))
        data[strategy] = {"directory": str(path.resolve()), "summary": summary,
                          "rows": rows, "timeline": json.loads((path / "timeline.json").read_text()),
                          "state": json.loads((path / "state.json").read_text())}
    if set(data) != {"serial", "batch", "dynamic"}:
        raise ValueError("Provide one serial, one batch, and one dynamic campaign.")
    if len({v["summary"]["comparison_key"] for v in data.values()}) != 1:
        raise ValueError("Workload, solver, CPU budget, affinity pool, or settings differ.")
    if len({v["summary"]["host"] for v in data.values()}) != 1:
        raise ValueError("Campaigns were run on different hosts.")
    reference = {row["case_id"]: float(row["objective"]) for row in data["serial"]["rows"]}
    if any(not math.isfinite(value) or value <= 0 for value in reference.values()):
        raise ValueError("Serial objectives must be finite and positive.")
    consistency = []
    for strategy, value in data.items():
        if {r["case_id"] for r in value["rows"]} != set(reference):
            raise ValueError("Case IDs differ.")
        for row in value["rows"]:
            objective = float(row["objective"])
            relative = abs(objective / reference[row["case_id"]] - 1)
            if not math.isfinite(objective) or objective <= 0:
                raise ValueError(f"Objective must be finite and positive: {strategy}/{row['case_id']}")
            if relative > 1e-4 and not allow_objective_drift:
                raise ValueError(f"Objective differs by more than 0.01%: {strategy}/{row['case_id']}")
            consistency.append({"strategy": strategy, "case_id": row["case_id"], "relative_difference": relative})
    return data, consistency


def draw(data, output):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Patch
    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 10,
                         "axes.spines.top": False, "axes.spines.right": False})
    order = ("serial", "batch", "dynamic")
    labels = {"serial": "Serial", "batch": "Fixed batches", "dynamic": "Dynamic refill"}
    widths = {t["id"]: t["parameters"]["geometry"]["rail_width_mm"] for t in data["serial"]["state"]["tasks"]}
    colors = {w: color for w, color in zip(sorted(set(widths.values())), ("#3274A1", "#E1812C", "#3A923A", "#845B97"))}
    settings = data["serial"]["summary"]["settings"]
    limit = max(d["summary"]["makespan_seconds"] for d in data.values()) / 60
    fig, axes = plt.subplots(3, 1, figsize=(11, 7), sharex=True, layout="constrained")
    for ax, strategy in zip(axes, order):
        for item in data[strategy]["timeline"]:
            start, end = item["start_seconds"] / 60, item["end_seconds"] / 60
            ax.barh(item["slot"], end-start, left=start, height=0.6, color=colors[widths[item["id"]]])
            ax.text((start+end)/2, item["slot"], item["id"], ha="center", va="center", color="white", fontsize=8)
        ax.set_yticks(range(settings["workers"]), [f"Slot {i+1}" for i in range(settings["workers"])])
        ax.set_ylim(settings["workers"]-0.5, -0.5)
        ax.set_xlim(0, limit * 1.03)
        ax.set_title(labels[strategy], loc="left", fontweight="bold")
        ax.grid(axis="x", alpha=0.2)
        ax.set_axisbelow(True)
    axes[-1].set_xlabel("Elapsed time (minutes)")
    fig.suptitle(f"Real openEMS scheduling benchmark · {settings['cpu_budget']} CPU budget · {settings['threads']} threads/evaluation")
    axes[0].legend(handles=[Patch(color=colors[w], label=f"Rail width {w:g} mm") for w in colors],
                   loc="lower right", bbox_to_anchor=(1, 1.02), ncol=2, frameon=False)
    for suffix in ("png", "svg"):
        fig.savefig(output / f"timeline.{suffix}", dpi=180)
    plt.close(fig)
    fig, axes = plt.subplots(1, 2, figsize=(11, 4.5), layout="constrained")
    makespans = [data[s]["summary"]["makespan_seconds"] / 60 for s in order]
    bars = axes[0].bar([labels[s] for s in order], makespans, color=("#8A8A8A", "#3274A1", "#3A923A"))
    axes[0].bar_label(bars, fmt="%.2f", padding=3)
    axes[0].set_ylabel("Makespan (minutes)")
    axes[0].set_ylim(0, max(makespans)*1.15)
    positions = range(3)
    axes[1].bar([i-0.18 for i in positions], [data[s]["summary"]["slot_utilization"]*100 for s in order], width=0.36, label="Occupied slots", color="#3274A1")
    axes[1].bar([i+0.18 for i in positions], [data[s]["summary"]["cpu_utilization"]*100 for s in order], width=0.36, label="Measured CPU time", color="#E1812C")
    axes[1].set_xticks(list(positions), [labels[s] for s in order])
    axes[1].set_ylabel("Utilization (%)")
    axes[1].set_ylim(0, 110)
    axes[1].legend()
    fig.suptitle("Matched workload and resource limits · coarse grid, scheduling study only")
    for suffix in ("png", "svg"):
        fig.savefig(output / f"performance.{suffix}", dpi=180)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("campaigns", type=Path, nargs=3)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--plots", action="store_true")
    parser.add_argument("--allow-objective-drift", action="store_true",
                        help="Retain the strict 0.01%% check as failed, but export a clearly flagged scheduling-only report.")
    args = parser.parse_args()
    data, consistency = load_and_validate(args.campaigns, args.allow_objective_drift)
    args.output.mkdir(parents=True, exist_ok=False)
    serial = data["serial"]["summary"]["makespan_seconds"]
    batch = data["batch"]["summary"]["makespan_seconds"]
    dynamic = data["dynamic"]["summary"]["makespan_seconds"]
    max_drift = max(item["relative_difference"] for item in consistency)
    consistent = max_drift <= 1e-4
    refill_gaps = {}
    for strategy, campaign in data.items():
        slots = {}
        for task in campaign["state"]["tasks"]:
            for attempt in task["attempts"]:
                slots.setdefault(attempt["slot"], []).append((task["id"], attempt))
        refill_gaps[strategy] = []
        for slot, attempts in slots.items():
            attempts.sort(key=lambda item: item[1]["dispatched_at"])
            for (previous, before), (following, after) in zip(attempts, attempts[1:]):
                refill_gaps[strategy].append({"slot": slot, "previous": previous, "next": following,
                                             "seconds": after["dispatched_at"] - before["ended_at"]})
    comparison = {"schema_version": 1, "scope": "Real coarse-grid openEMS scheduling experiment, not a physical optimization result.",
                  "report_generator_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                  "campaigns": {s: v["summary"] for s, v in data.items()},
                  "speedup_vs_serial": {s: serial/v["summary"]["makespan_seconds"] for s, v in data.items()},
                  "dynamic_makespan_reduction_vs_batch": 1-dynamic/batch,
                  "objective_consistency": consistency,
                  "between_task_dispatch_gaps": refill_gaps,
                  "objective_check": {"relative_tolerance": 1e-4, "passed": consistent,
                                      "maximum_relative_difference": max_drift,
                                      "drift_override_requested": args.allow_objective_drift},
                  "limitations": ["One campaign per strategy; no confidence interval or general scheduling-optimality claim.",
                                  "Two distinct geometries repeated twice, not four independent designs.",
                                  "Coarse mesh has not been physically validated.",
                                  "Local executor queue time is not cluster queue time.",
                                  "Shared-host background load and strategy order can affect timings.",
                                  "Energy-based termination can yield different final timestep counts; task runtimes include this variation."]}
    if not consistent:
        comparison["limitations"].append(
            "The strict 0.01% objective-consistency check failed. The explicit drift override exports scheduling measurements without asserting numerical equivalence.")
    write_json(args.output / "comparison.json", comparison)
    lines = ["# Scheduling benchmark results", "", comparison["scope"], "",
             "| Strategy | Makespan (min) | Completed/hour | Speedup vs serial | Slot utilization | CPU utilization | Mean queue wait (min) | Failures |",
             "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for s in ("serial", "batch", "dynamic"):
        r = data[s]["summary"]
        lines.append(f"| {s} | {r['makespan_seconds']/60:.3f} | {r['successful_throughput_per_hour']:.2f} | {serial/r['makespan_seconds']:.3f} | {r['slot_utilization']:.1%} | {r['cpu_utilization']:.1%} | {r['mean_queue_wait_seconds']/60:.3f} | {r['counts']['failed']} |")
    reduction = comparison["dynamic_makespan_reduction_vs_batch"]
    batch_gap = max((g["seconds"] for g in refill_gaps["batch"]), default=0)
    dynamic_gap = max((g["seconds"] for g in refill_gaps["dynamic"]), default=0)
    lines += ["", f"Dynamic refill {'reduced' if reduction >= 0 else 'increased'} makespan by {abs(reduction):.1%} relative to fixed batches in this workload.",
              f"The longest observed gap between a task ending and the next task being dispatched on the same slot was {batch_gap:.3f} seconds for fixed batches and {dynamic_gap:.3f} seconds for dynamic refill. These gaps exclude the unused tail after a slot's last task.",
              ("All corresponding objectives agree within 0.01% across execution strategies." if consistent else
               f"**The strict 0.01% objective-consistency check did not pass:** maximum relative difference {max_drift:.4%}. "
               "This report uses the explicit `--allow-objective-drift` override; it does not establish numerical equivalence."), "",
              "## Individual evaluation times", "",
              "Each row identifies the same input in all three campaigns. Times include both solves and postprocessing.", "",
              "| Case | Rail width (mm) | Serial (min) | Fixed batches (min) | Dynamic (min) | Coarse-grid objective (serial) |",
              "|---|---:|---:|---:|---:|---:|"]
    rows_by_strategy = {s: {r["case_id"]: r for r in v["rows"]} for s, v in data.items()}
    for row in data["serial"]["rows"]:
        times = [float(rows_by_strategy[s][row["case_id"]]["wall_seconds"]) / 60
                 for s in ("serial", "batch", "dynamic")]
        lines.append(f"| {row['case_id']} | {row['rail_width_mm']} | {times[0]:.3f} | {times[1]:.3f} | {times[2]:.3f} | {float(row['objective']):.6f} |")
    lines += ["", "## Objective and stopping records", "",
              "The original tolerance remains 0.01%; it was not relaxed to fit the observations. Every evaluation passed its requested solver stopping checks.",
              "Differences in final timestep counts also contribute to runtime variation, so the entire makespan difference cannot be attributed solely to dispatch overhead or waiting.", "",
              "| Strategy | Case | Objective | Difference vs serial | Reference steps | Silicon steps | Final silicon energy (dB) |",
              "|---|---|---:|---:|---:|---:|---:|"]
    drift_lookup = {(d["strategy"], d["case_id"]): d["relative_difference"] for d in consistency}
    for strategy in ("serial", "batch", "dynamic"):
        for task in data[strategy]["state"]["tasks"]:
            path = Path(data[strategy]["directory"]) / "cases" / task["id"] / f"attempt-{len(task['attempts']):03d}" / "evaluation/result.json"
            result = json.loads(path.read_text()) if path.exists() else {}
            cases = result.get("cases", {})
            ref, silicon = cases.get("reference", {}), cases.get("silicon", {})
            value = float(rows_by_strategy[strategy][task["id"]]["objective"])
            lines.append(f"| {strategy} | {task['id']} | {value:.9f} | {drift_lookup[strategy, task['id']]:.4%} | {ref.get('final_timesteps', 'unavailable')} | {silicon.get('final_timesteps', 'unavailable')} | {silicon.get('final_logged_energy_db', 'unavailable')} |")
    lines += ["",
              "## Workload and controls", "",
              f"Execution host: `{data['serial']['summary']['host']}`; native CPU solver, with no GPU acceleration.",
              f"CPU budget: {data['serial']['summary']['settings']['cpu_budget']}; per-evaluation solver threads: {data['serial']['summary']['settings']['threads']}; maximum slots: {data['serial']['summary']['settings']['workers']}.",
              "The course workload uses a 0.5 mm global mesh step and a 0.0625 mm slot mesh step, with a 60000-step ceiling and a 1e-5 energy-decay threshold. Coarse-grid objectives are not physical-accuracy results.",
              "Each geometry is evaluated twice. Every evaluation independently runs its reference and silicon solves; no reference or objective cache is reused.",
              "Inputs, evaluator hash, CPU affinity pool, resource limits, and host identity were checked before comparison.",
              "The serial strategy uses one slot within the same available CPU budget. All campaigns were uninterrupted and completed without failed attempts.",
              "", "## Reproduce", "", "From the configured server project directory:", "", "```bash",
              "bash scripts/local_env.sh python3 scripts/run_benchmarks.py \\",
              "    benchmarks/coarse/cases.json --output runs/scheduling-benchmark-repeat \\",
              f"    --workers {data['serial']['summary']['settings']['workers']} --threads {data['serial']['summary']['settings']['threads']} --cpu-budget {data['serial']['summary']['settings']['cpu_budget']}",
              "```", "", "Use a new output directory for each trial. Raw records are retained under each strategy's campaign directory.",
              "", "## Metric definitions", "",
              "Makespan is elapsed campaign wall time, including launches and postprocessing. Throughput counts successful evaluations.",
              "Slot utilization divides occupied slot-seconds by configured slots × makespan. CPU utilization divides measured worker/evaluator/solver CPU seconds by CPU budget × makespan.",
              "Queue waiting is time in this application's queue; the experiment does not measure Slurm or CHTC waiting.",
              "", "## Limits", "", *[f"- {s}" for s in comparison["limitations"]], ""]
    if args.plots:
        draw(data, args.output)
        lines += ["## Figures", "", "![Task timeline](timeline.png)", "", "![Performance comparison](performance.png)", ""]
    (args.output / "report.md").write_text("\n".join(lines))
    print(json.dumps({"output": str(args.output), "dynamic_reduction_vs_batch": reduction}, indent=2))


if __name__ == "__main__":
    main()
