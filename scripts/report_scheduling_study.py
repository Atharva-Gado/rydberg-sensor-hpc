"""Validate a complete study and summarize paired scheduling/resource experiments."""
import argparse
import csv
import hashlib
import json
import math
import statistics
import tarfile
from collections import defaultdict
from pathlib import Path

from campaign import read_cases
from campaign_common import digest, write_json
from run_scheduling_study import successful, validate_plan


def collect(root):
    plan = json.loads((root / "plan.json").read_text())
    validate_plan(plan)
    status = json.loads((root / "study-status.json").read_text())
    expected = {t["id"] for t in plan["trials"]}
    records = status["records"]
    if (status["status"] != "completed" or len(records) != len(expected)
            or {r["id"] for r in records} != expected or any(r["exit_code"] != 0 for r in records)):
        raise ValueError("Study is incomplete or contains failed trials.")
    if [r["id"] for r in records] != [t["id"] for t in plan["trials"]]:
        raise ValueError("Trial execution order differs from frozen plan.")
    if any(a["ended_at"] > b["started_at"] for a, b in zip(records, records[1:])):
        raise ValueError("Measured campaigns overlapped.")
    trials, fingerprints, hosts = [], set(), set()
    objectives = defaultdict(list)
    for trial in plan["trials"]:
        path = root / trial["id"]
        summary = json.loads((path / "summary.json").read_text())
        state = json.loads((path / "state.json").read_text())
        settings = summary["settings"]
        if not successful(summary) or not math.isfinite(summary["makespan_seconds"]) or summary["makespan_seconds"] <= 0:
            raise ValueError(f"Invalid measurement: {trial['id']}")
        if any(settings[k] != trial[k] for k in ("strategy", "threads", "workers")):
            raise ValueError("Trial settings differ from frozen plan.")
        if settings["cpus"] != plan["cpus"] or settings["cpu_budget"] != len(plan["cpus"]):
            raise ValueError("CPU pool differs from frozen plan.")
        if settings != state["settings"]:
            raise ValueError("Summary and raw state disagree.")
        for key in ("case_timeout", "reference_timeout", "silicon_timeout"):
            if settings[key] != plan["case_timeout"]:
                raise ValueError("Timeouts differ from frozen plan.")
        _, expected_cases = read_cases(root / f"workload-{trial['order']}.json", trial["threads"])
        planned = plan["workloads"][trial["order"]]["cases"]
        if [c["id"] for c in expected_cases] != [c["id"] for c in planned]:
            raise ValueError("Workload order differs from frozen plan.")
        for expected_case, planned_case in zip(expected_cases, planned):
            cfg = json.loads(json.dumps(planned_case["parameters"]))
            cfg["numerics"]["threads"] = trial["threads"]
            if digest(cfg) != expected_case["config_sha256"]:
                raise ValueError("Workload inputs differ from frozen plan.")
        actual = [{k: t[k] for k in ("id", "parameters", "config_sha256")} for t in state["tasks"]]
        if actual != expected_cases:
            raise ValueError("Executed workload differs from frozen plan.")
        fingerprints.add(digest({k: v for k, v in settings.items()
                                 if k not in ("strategy", "threads", "workers")}))
        hosts.add(summary["host"])
        if state["host"] != summary["host"]:
            raise ValueError("Host metadata mismatch.")
        with (path / "results.csv").open() as stream:
            rows = list(csv.DictReader(stream))
        if len(rows) != len(expected_cases) or {r["case_id"] for r in rows} != {c["id"] for c in expected_cases}:
            raise ValueError("Result cases missing or duplicated.")
        for row in rows:
            objective = float(row["objective"])
            if row["status"] != "completed" or not math.isfinite(objective) or objective <= 0:
                raise ValueError("Invalid objective.")
            objectives[row["case_id"]].append({"trial": trial["id"], "value": objective})
        trials.append({**trial, "summary": summary, "rows": rows})
    if len(hosts) != 1 or len(fingerprints) != 1:
        raise ValueError("Host, solver, runtime, timeouts, CPU pool or controller changed between trials.")
    consistency = []
    for case, values in objectives.items():
        reference = values[0]["value"]
        for value in values:
            consistency.append({"case_id": case, **value,
                                "relative_difference": abs(value["value"] / reference - 1)})
    return plan, trials, consistency


def summarize(trials):
    groups = defaultdict(list)
    for trial in trials:
        groups[(trial["order"], trial["workers"], trial["threads"], trial["strategy"])].append(trial)
    results = []
    for (order, workers, threads, strategy), values in sorted(groups.items()):
        spans = [v["summary"]["makespan_seconds"] for v in values]
        result = {"order": order, "workers": workers, "threads": threads, "strategy": strategy,
                  "n": len(values), "mean_seconds": statistics.mean(spans),
                  "min_seconds": min(spans), "max_seconds": max(spans),
                  "stdev_seconds": statistics.stdev(spans) if len(spans) > 1 else None,
                  "cpu_utilization": statistics.mean(v["summary"]["cpu_utilization"] for v in values),
                  "cpu_seconds": statistics.mean(v["summary"]["cpu_seconds"] for v in values),
                  "slot_utilization": statistics.mean(v["summary"]["slot_utilization"] for v in values),
                  "throughput_per_hour": statistics.mean(v["summary"]["successful_throughput_per_hour"] for v in values),
                  "mean_queue_wait_seconds": statistics.mean(v["summary"]["mean_queue_wait_seconds"] for v in values)}
        results.append(result)
    return results


def supplementary_allocation(groups, output=None):
    """Record the side experiment separately from the fixed-allocation comparison."""
    rows = [g for g in groups if g["order"] == "shuffled" and g["strategy"] == "dynamic"]
    if len(rows) < 2:
        return []
    rows.sort(key=lambda g: g["workers"])
    lines = ["", "## Supplementary allocation test", "",
             "As a side experiment, dynamic FIFO also ran with 12 slots and four threads per task. "
             "Both allocations use the same 12 tasks, one fixed shuffled permutation and a 48-core budget. "
             "With 12 slots, all 12 tasks can start without waiting for a slot. "
             "These measurements are recorded separately and are not used in the main scheduling conclusions or to recommend an allocation.", "",
             "| Slots × threads | Runs | Makespan (min; mean if repeated) |", "|---|---:|---:|"]
    for row in rows:
        lines.append(f"| {row['workers']} × {row['threads']} | {row['n']} | {row['mean_seconds']/60:.2f} |")
    if output is not None:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        fig, ax = plt.subplots(figsize=(8, 5), layout="constrained")
        values = [r["mean_seconds"]/60 for r in rows]
        bars = ax.bar([f"{r['workers']} slots × {r['threads']} threads" for r in rows], values,
                      color=["#4674A5", "#999999"])
        ax.bar_label(bars, labels=[f"{v:.2f} min" for v in values], padding=5)
        ax.set_ylim(0, max(values)*1.2)
        ax.set_ylabel("Campaign makespan (minutes)")
        ax.grid(axis="y", alpha=.2); ax.set_axisbelow(True)
        detail = "Two-run means" if all(r["n"] == 2 for r in rows) else "One run per configuration"
        ax.set_title("Supplementary allocation test\n"
                     f"{detail} · dynamic FIFO · 12 tasks · 48 cores\nOne fixed shuffled permutation", fontsize=11)
        fig.savefig(output / "resources.png", dpi=170); plt.close(fig)
        lines += ["", "![Supplementary allocation test](resources.png)"]
    return lines


def draw(root, plan, trials, groups, output, evaluations):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Patch
    import numpy as np
    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 10,
                         "axes.spines.top": False, "axes.spines.right": False})
    primary = plan["primary_resources"]
    policies = ["batch", "static-block", "static-cyclic", "dynamic"]
    colors = ["#999999", "#4674A5", "#D38B35", "#3D916B"]
    orders = list(plan["workloads"])
    fig, axes = plt.subplots(1, len(orders), figsize=(14, 4.6), sharey=True, layout="constrained")
    for ax, order in zip(np.atleast_1d(axes), orders):
        rows = [next(g for g in groups if g["order"] == order and g["workers"] == primary["workers"]
                     and g["threads"] == primary["threads"] and g["strategy"] == s) for s in policies]
        heights = [r["mean_seconds"]/60 for r in rows]
        errors = [[(r["mean_seconds"]-r["min_seconds"])/60 for r in rows],
                  [(r["max_seconds"]-r["mean_seconds"])/60 for r in rows]]
        ax.bar(range(4), heights, yerr=errors, capsize=4, color=colors)
        ax.set_xticks(range(4), ["Batch", "Static\nblock", "Static\ncyclic", "Dynamic"])
        ax.set_title(order.replace("_", " ").title())
        ax.grid(axis="y", alpha=.2); ax.set_axisbelow(True)
    np.atleast_1d(axes)[0].set_ylabel("Campaign makespan (minutes)")
    fig.suptitle(f"Real coarse-grid openEMS · {len(plan['cpus'])} CPU budget · mean and observed min–max")
    fig.savefig(output / "policies.png", dpi=170); plt.close(fig)
    durations = defaultdict(list)
    for row in evaluations:
        if row["threads"] == primary["threads"]:
            durations[(row["length_mm"], row["rail_width_mm"])].append(row["wall_seconds"])
    geometries = sorted(durations)
    fig, ax = plt.subplots(figsize=(10, 4.5), layout="constrained")
    ax.boxplot([durations[g] for g in geometries], showmeans=True)
    ax.set_xticks(range(1, len(geometries)+1),
                  [f"L={g[0]:g}, W={g[1]:g}\nn={len(durations[g])}" for g in geometries])
    ax.set_xlabel("Geometry dimensions (mm)")
    ax.set_ylabel("Complete evaluation duration (seconds)")
    ax.set_title(f"Observed task heterogeneity · {primary['threads']} threads/evaluation\n"
                 "Pooled across policies and orders; includes both solves and processing")
    ax.grid(axis="y", alpha=.2); ax.set_axisbelow(True)
    fig.savefig(output / "task-runtimes.png", dpi=170); plt.close(fig)
    chosen = [t for t in trials if t["order"] == plan["timeline_order"] and t["repeat"] == 1
              and t["workers"] == primary["workers"] and t["threads"] == primary["threads"]]
    fig, axes = plt.subplots(4, 1, figsize=(13, 10), sharex=True, layout="constrained")
    case_ids = [c["id"] for c in plan["workloads"][orders[0]]["cases"]]
    designs = sorted({c.rsplit("_r", 1)[0] for c in case_ids})
    palette = {d:plt.get_cmap("tab10")(i) for i,d in enumerate(designs)}
    for ax, strategy in zip(axes, policies):
        trial = next(t for t in chosen if t["strategy"] == strategy)
        for bar in json.loads((root / trial["id"] / "timeline.json").read_text()):
            ax.barh(bar["slot"], (bar["end_seconds"]-bar["start_seconds"])/60,
                    left=bar["start_seconds"]/60, color=palette[bar["id"].rsplit("_r",1)[0]], height=.75)
        ax.set_title(strategy, loc="left"); ax.set_ylabel("Slot")
        ax.set_ylim(primary["workers"]-.5, -.5)
    axes[-1].set_xlabel("Elapsed time (minutes)")
    axes[-1].legend(handles=[Patch(color=palette[d], label=d.replace("_", " ")) for d in designs],
                    loc="upper center", bbox_to_anchor=(.5, -.32), ncol=6, frameon=False, fontsize=8)
    fig.suptitle(f"{plan['timeline_order']} · repetition 1 · colors identify geometry")
    fig.savefig(output / "timeline.png", dpi=170); plt.close(fig)


def report(root, output, plots=False, allow_drift=False):
    plan, trials, consistency = collect(root)
    maximum = max(v["relative_difference"] for v in consistency)
    if maximum > 1e-4 and not allow_drift:
        raise ValueError("Strict 0.01% objective check failed; --allow-objective-drift exports flagged timing results.")
    groups = summarize(trials)
    paired = []
    for t in trials:
        if t["strategy"] != "dynamic":
            continue
        for baseline in trials:
            if (baseline["strategy"] != "dynamic" and all(baseline[k] == t[k] for k in ("order", "workers", "threads", "repeat"))):
                paired.append({"dynamic_trial": t["id"], "baseline_trial": baseline["id"],
                               "makespan_reduction": 1-t["summary"]["makespan_seconds"]/baseline["summary"]["makespan_seconds"]})
    output.mkdir(parents=True, exist_ok=False)
    comparison = {"scope": "Scheduling measurements on coarse, unvalidated rail geometries; no physical design conclusions.",
                  "report_generator_sha256":hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                  "executed_study_runner_sha256":json.loads((root / "study-status.json").read_text()).get("runner_sha256"),
                  "plan_sha256": digest(plan), "groups": groups, "paired_comparisons": paired,
                  "objective_check": {"relative_tolerance": 1e-4, "passed": maximum <= 1e-4,
                                      "maximum_relative_difference": maximum, "override_requested": allow_drift},
                  "objective_differences": consistency,
                  "total_evaluations": sum(t["summary"]["n_cases"] for t in trials)}
    primary = plan.get("primary_resources")
    included = [t for t in trials if not primary or all(t[k] == primary[k] for k in ("workers", "threads"))]
    comparison["reported_trial_ids"] = [t["id"] for t in included]
    comparison["supplementary_trial_ids"] = [t["id"] for t in trials if t not in included]
    write_json(output / "comparison.json", comparison)
    with (output / "trials.csv").open("w", newline="") as stream:
        fields = ["id", "order", "repeat", "strategy", "workers", "threads", "makespan_seconds",
                  "cpu_seconds", "cpu_utilization", "slot_utilization", "successful_throughput_per_hour", "mean_queue_wait_seconds"]
        writer = csv.DictWriter(stream, fieldnames=fields); writer.writeheader()
        for t in trials: writer.writerow({k:(t[k] if k in t else t["summary"][k]) for k in fields})
    evaluation_rows = []
    for trial in trials:
        inputs = {c["id"]:c["parameters"] for c in plan["workloads"][trial["order"]]["cases"]}
        archived_results = {}
        archive_path = root / trial["id"] / "raw-records.tar.gz"
        if archive_path.exists():
            with tarfile.open(archive_path) as archive:
                for member in archive:
                    if member.isfile() and member.name.endswith("/evaluation/result.json"):
                        archived_results[member.name] = json.load(archive.extractfile(member))
        for row in trial["rows"]:
            case = row["case_id"]
            result_path = root / trial["id"] / "cases" / case / "attempt-001" / "evaluation" / "result.json"
            result = (json.loads(result_path.read_text()) if result_path.exists()
                      else archived_results.get(f"cases/{case}/attempt-001/evaluation/result.json", {}))
            solves = result.get("cases", {})
            evaluation_rows.append({"trial":trial["id"], "case_id":case,
                                    "length_mm":inputs[case]["geometry"].get("slot_length_mm"),
                                    "rail_width_mm":inputs[case]["geometry"]["rail_width_mm"],
                                    "threads":trial["threads"], "wall_seconds":float(row["wall_seconds"]),
                                    "cpu_seconds":float(row["cpu_seconds"]), "objective":float(row["objective"]),
                                    "reference_steps":solves.get("reference",{}).get("final_timesteps"),
                                    "silicon_steps":solves.get("silicon",{}).get("final_timesteps")})
    with (output / "evaluations.csv").open("w", newline="") as stream:
        writer=csv.DictWriter(stream,fieldnames=list(evaluation_rows[0]));writer.writeheader();writer.writerows(evaluation_rows)
    lines = ["# Extended scheduling benchmark", "", comparison["scope"], "",
             f"{len(trials)} sequential campaigns, {comparison['total_evaluations']} successful independent evaluations. "
             f"CPU budget: {len(plan['cpus'])}. Each evaluation runs reference and silicon solves without a result cache.", "",
             f"The scheduling comparison includes {len(included)} campaigns at the primary allocation. "
             "Alternative-allocation runs are shown separately as a supplementary test, outside the main scheduling conclusions. The numerical audit covers the full retained archive. Only one fixed shuffled permutation was tested and reused across meshes; repeated coarse runs do not sample additional random orders. Shuffled-case rankings apply only to this permutation.", "",
             "| Order | Slots × threads | Policy | Repeats | Mean ± SD (s) | Min–max (s) | CPU utilization | Slot utilization |",
             "|---|---:|---|---:|---:|---:|---:|---:|"]
    for g in groups:
        if primary and any(g[k] != primary[k] for k in ("workers", "threads")):
            continue
        sd = f"{g['stdev_seconds']:.2f}" if g['stdev_seconds'] is not None else "N/A"
        lines.append(f"| {g['order']} | {g['workers']} × {g['threads']} | {g['strategy']} | {g['n']} | "
                     f"{g['mean_seconds']:.2f} ± {sd} | {g['min_seconds']:.2f}–{g['max_seconds']:.2f} | "
                     f"{g['cpu_utilization']:.1%} | {g['slot_utilization']:.1%} |")
    primary = plan.get("primary_resources")
    if primary:
        lines += ["", "## Observed comparisons", "",
                  "Positive percentages below mean dynamic had a shorter mean makespan; negative values mean it was slower. "
                  "These are ratios of two-trial means, not confidence intervals. Per-repeat paired comparisons are retained in `comparison.json`.", "",
                  "| Order | Dynamic vs batch | Dynamic vs static block | Dynamic vs static cyclic | Lowest observed mean |",
                  "|---|---:|---:|---:|---|"]
        for order in plan["workloads"]:
            selected = {g["strategy"]:g for g in groups if g["order"] == order
                        and g["workers"] == primary["workers"] and g["threads"] == primary["threads"]}
            dynamic = selected["dynamic"]["mean_seconds"]
            reductions = [1-dynamic/selected[p]["mean_seconds"] for p in ("batch", "static-block", "static-cyclic")]
            best = min(selected, key=lambda p:selected[p]["mean_seconds"])
            lines.append(f"| {order} | {reductions[0]:+.1%} | {reductions[1]:+.1%} | {reductions[2]:+.1%} | {best} |")
        lines += ["", "Measured task CPU time and stopping-step counts can change between runs despite identical inputs and stopping criteria. "
                  "The measured makespan differences include those effects and contention; they do not isolate dispatch overhead alone. "
                  "See `trials.csv` for CPU seconds and `evaluations.csv` for per-evaluation runtimes and stopping steps."]
        metadata = {t["id"]:t for t in trials}
        matched = defaultdict(dict)
        for row in evaluation_rows:
            t = metadata[row["trial"]]
            key = (t["order"], t["strategy"], t["workers"], t["threads"], row["case_id"])
            matched[key][t["repeat"]] = row
        differences = sorted(((abs(v[1]["wall_seconds"]-v[2]["wall_seconds"]), k, v)
                              for k,v in matched.items() if 1 in v and 2 in v), reverse=True)
        lines += ["", "## Largest matched-task timing differences", "",
                  "These compare identical inputs under the same policy, order and CPU allocation in the two repetitions. "
                  "CPU seconds measure processor time, not an instruction count. A slower run can have fewer solver steps; "
                  "stop-step variation alone therefore need not explain the timing difference. CPU frequency and background contention "
                  "were not independently controlled or profiled, so their separate contributions cannot be established.", "",
                  "| Order / policy / slots × threads | Case | Wall time r1 / r2 (s) | CPU time r1 / r2 (s) | Silicon steps r1 / r2 |",
                  "|---|---|---:|---:|---:|"]
        for _, key, values in differences[:5]:
            a,b=values[1],values[2]
            lines.append(f"| {key[0]} / {key[1]} / {key[2]} × {key[3]} | {key[4]} | "
                         f"{a['wall_seconds']:.2f} / {b['wall_seconds']:.2f} | "
                         f"{a['cpu_seconds']:.2f} / {b['cpu_seconds']:.2f} | "
                         f"{a['silicon_steps']} / {b['silicon_steps']} |")
    lines += supplementary_allocation(groups, output if plots else None)
    lines += ["", "## Numerical checks", "",
              f"Strict 0.01% objective consistency: **{'PASS' if maximum <= 1e-4 else 'FAIL'}**; maximum difference {maximum:.5%}. "
              "Reference is the first observed value for the same case ID. Solver stop checks and finite positive objectives are required for every evaluation.",
              "No tolerance was changed to fit observations. A failed objective consistency check permits timing-only reporting with an explicit override, not numerical-equivalence claims.", "",
              "## Interpretation and limits", "",
              "Static-block assigns contiguous private queues; static-cyclic assigns round-robin private queues. Neither has a wave barrier or work stealing. Batch waits for every task in each wave. Dynamic refills any free slot from the shared FIFO.",
              "Orders contain identical cases; each geometry is independently re-evaluated. Pilot durations only construct stress-test orders and do not guide the dynamic scheduler. Policy order is randomized with a recorded seed, then reversed for the second repetition.",
              "Reported scheduling comparisons hold CPU affinity, host, runtime, solver, controller, workload, threads and simultaneous slots fixed.",
              "The CPU pool is pinned but not reserved against other users. Load averages are recorded before/after each trial. Threading, memory contention, thermal state and stopping-timestep variation affect runtimes as well as scheduling.",
              "Two repetitions show observed variation, not a reliable confidence interval. These selected coarse workloads do not establish performance for all geometries or fine meshes.",
              "Queue waits are application queue waits, not cluster queue delays. No Slurm, CHTC or GPU speedup is measured. Slot occupancy and measured CPU utilization are different metrics.",
              "The existing v1 serial baseline remains a separate experiment; its speedups must not be combined numerically with this study.", ""]
    if plots:
        draw(root, plan, trials, groups, output, evaluation_rows)
        lines += ["![Policy comparison](policies.png)", "",
                  "![Task runtime variation](task-runtimes.png)", "", "![Task timeline](timeline.png)", ""]
    (output / "report.md").write_text("\n".join(lines))
    return comparison


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("study", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--plots", action="store_true")
    parser.add_argument("--allow-objective-drift", action="store_true")
    args = parser.parse_args()
    result = report(args.study, args.output, args.plots, args.allow_objective_drift)
    print(json.dumps({k: result[k] for k in ("total_evaluations", "objective_check")}, indent=2))
