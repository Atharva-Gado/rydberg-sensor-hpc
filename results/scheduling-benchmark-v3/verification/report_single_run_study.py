"""Report one observed campaign per configuration, without averaging repetitions."""
import argparse
import copy
import csv
import hashlib
import json
import tarfile
from pathlib import Path

from campaign_common import digest, write_json
from report_scheduling_study import collect

POLICIES = ("batch", "static-block", "static-cyclic", "dynamic")


def configuration(trial):
    return tuple(trial[k] for k in ("order", "strategy", "workers", "threads"))


def validate_mesh_comparison(fine, coarse):
    if fine.get("source_coarse_plan_sha256") != digest(coarse):
        raise ValueError("Coarse source plan hash mismatch.")
    if fine["cpus"] != coarse["cpus"]:
        raise ValueError("Fine and coarse CPU pools differ.")
    if set(fine["workloads"]) != set(coarse["workloads"]):
        raise ValueError("Fine and coarse input orders differ.")
    for order, workload in fine["workloads"].items():
        old = coarse["workloads"][order]["cases"]
        if [c["id"] for c in workload["cases"]] != [c["id"] for c in old]:
            raise ValueError("Fine and coarse task sequences differ.")
        for current, previous in zip(workload["cases"], old):
            restored = copy.deepcopy(current)
            for field, expected in (("mesh_step_mm", 0.125), ("slot_mesh_step_mm", 0.0625)):
                if current["parameters"]["numerics"][field] != expected:
                    raise ValueError("Unexpected baseline mesh spacing.")
                restored["parameters"]["numerics"][field] = previous["parameters"]["numerics"][field]
            if restored != previous:
                raise ValueError("Inputs differ beyond the two mesh spacings.")


def audit_evaluations(root, plan, trials):
    rows = []
    for trial in trials:
        directory = root / trial["id"]
        archived = {}
        archive_path = directory / "raw-records.tar.gz"
        if archive_path.exists():
            with tarfile.open(archive_path) as archive:
                for member in archive:
                    if member.isfile() and (member.name.startswith("inputs/") or member.name.endswith("/evaluation/result.json")):
                        archived[member.name] = json.load(archive.extractfile(member))

        def read(relative):
            path = directory / relative
            return json.loads(path.read_text()) if path.exists() else archived[relative]

        inputs = {c["id"]: c["parameters"] for c in plan["workloads"][trial["order"]]["cases"]}
        for row in trial["rows"]:
            case = row["case_id"]
            expected = copy.deepcopy(inputs[case])
            expected["numerics"]["threads"] = trial["threads"]
            snapshot = read(f"inputs/{case}.json")
            result = read(f"cases/{case}/attempt-001/evaluation/result.json")
            if snapshot != expected or result["input"] != expected:
                raise ValueError("Raw evaluator inputs differ from the plan.")
            if result["status"] != "completed_preliminary" or result["objective"]["value"] != float(row["objective"]):
                raise ValueError("Raw evaluator result differs from campaign output.")
            solves = result["cases"]
            if not all(solves[mode]["logged_stopping_check_passed"] for mode in ("reference", "silicon")):
                raise ValueError("Solver stopping check failed.")
            rows.append({"trial": trial["id"], "case_id": case,
                         "length_mm": expected["geometry"]["slot_length_mm"],
                         "rail_width_mm": expected["geometry"]["rail_width_mm"],
                         "threads": trial["threads"], "wall_seconds": float(row["wall_seconds"]),
                         "cpu_seconds": float(row["cpu_seconds"]), "objective": float(row["objective"]),
                         "reference_steps": solves["reference"]["final_timesteps"],
                         "silicon_steps": solves["silicon"]["final_timesteps"]})
    return rows


def draw(plan, trials, output):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Patch
    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 10,
                         "axes.spines.top": False, "axes.spines.right": False})
    primary = plan["primary_resources"]
    selected = {configuration(t): t for t in trials}
    orders = list(plan["workloads"])
    colors = ["#999999", "#4674A5", "#D38B35", "#3D916B"]
    fig, axes = plt.subplots(1, len(orders), figsize=(14, 4.6), sharey=True, squeeze=False, layout="constrained")
    for ax, order in zip(axes[0], orders):
        values = [selected[order, p, primary["workers"], primary["threads"]]["summary"]["makespan_seconds"]/60 for p in POLICIES]
        ax.bar(range(4), values, color=colors)
        ax.set_xticks(range(4), ["Batch", "Static\nblock", "Static\ncyclic", "Dynamic"])
        ax.set_title(order.title()); ax.grid(axis="y", alpha=.2); ax.set_axisbelow(True)
    axes[0][0].set_ylabel("Observed makespan (minutes)")
    fig.suptitle("Baseline mesh spacing · 48 physical cores · one run per configuration")
    fig.savefig(output / "policies.png", dpi=170); plt.close(fig)
    resources = [t for t in trials if t["order"] == plan["resource_order"] and t["strategy"] == "dynamic"]
    fig, ax = plt.subplots(figsize=(7, 4.5), layout="constrained")
    ax.bar([f"{t['workers']} slots × {t['threads']} threads" for t in resources],
           [t["summary"]["makespan_seconds"]/60 for t in resources], color="#4674A5")
    ax.set_ylabel("Observed makespan (minutes)"); ax.set_title("Fixed 48-core budget · single observed runs")
    fig.savefig(output / "resources.png", dpi=170); plt.close(fig)
    cases = plan["workloads"][plan["timeline_order"]]["cases"]
    designs = sorted({c["id"].rsplit("_r", 1)[0] for c in cases})
    palette = {d: plt.get_cmap("tab10")(i) for i, d in enumerate(designs)}
    fig, axes = plt.subplots(4, 1, figsize=(13, 10), sharex=True, layout="constrained")
    for ax, policy in zip(axes, POLICIES):
        t = selected[plan["timeline_order"], policy, primary["workers"], primary["threads"]]
        for bar in t["timeline"]:
            ax.barh(bar["slot"], (bar["end_seconds"]-bar["start_seconds"])/60,
                    left=bar["start_seconds"]/60, color=palette[bar["id"].rsplit("_r", 1)[0]], height=.75)
        ax.set_title(policy, loc="left"); ax.set_ylabel("Slot"); ax.set_ylim(primary["workers"]-.5, -.5)
    axes[-1].set_xlabel("Elapsed time (minutes)")
    axes[-1].legend(handles=[Patch(color=palette[d], label=d.replace("_", " ")) for d in designs],
                    loc="upper center", bbox_to_anchor=(.5, -.32), ncol=6, frameon=False, fontsize=8)
    fig.suptitle("Grouped workload · baseline mesh spacing · one campaign per policy")
    fig.savefig(output / "timeline.png", dpi=170); plt.close(fig)


def report(root, output, coarse_root, allow_drift=False, plots=False):
    plan, trials, consistency = collect(root)
    if any(t["repeat"] != 1 for t in trials) or len({configuration(t) for t in trials}) != len(trials):
        raise ValueError("Single-run report requires one campaign per configuration.")
    coarse_plan, coarse_trials, _ = collect(coarse_root)
    validate_mesh_comparison(plan, coarse_plan)
    coarse = {configuration(t): t for t in coarse_trials if t["repeat"] == 1}
    for trial in trials:
        previous = coarse[configuration(trial)]
        if trial["summary"]["host"] != previous["summary"]["host"]:
            raise ValueError("Fine and coarse execution hosts differ.")
        for key in ("pipeline_sha256", "runtime_manifest_sha256"):
            if trial["summary"]["settings"][key] != previous["summary"]["settings"][key]:
                raise ValueError("Fine and coarse solver/controller/runtime differ.")
    evaluations = audit_evaluations(root, plan, trials)
    maximum = max(v["relative_difference"] for v in consistency)
    if maximum > 1e-4 and not allow_drift:
        raise ValueError("Strict 0.01% objective check failed; explicit timing-only override required.")
    primary = plan["primary_resources"]
    lookup = {configuration(t): t for t in trials}
    reductions = []
    for order in plan["workloads"]:
        dynamic = lookup[order, "dynamic", primary["workers"], primary["threads"]]["summary"]["makespan_seconds"]
        for policy in POLICIES[:-1]:
            baseline = lookup[order, policy, primary["workers"], primary["threads"]]["summary"]["makespan_seconds"]
            reductions.append({"order": order, "baseline": policy, "makespan_reduction": 1-dynamic/baseline})
    observed = [{k: (t[k] if k in t else t["summary"][k]) for k in
                ("id", "order", "strategy", "workers", "threads", "makespan_seconds", "cpu_seconds",
                 "cpu_utilization", "slot_utilization", "successful_throughput_per_hour", "mean_queue_wait_seconds")}
                for t in trials]
    cross_mesh = [{"trial": t["id"], "fine_seconds": t["summary"]["makespan_seconds"],
                   "coarse_r1_seconds": coarse[configuration(t)]["summary"]["makespan_seconds"],
                   "fine_over_coarse": t["summary"]["makespan_seconds"]/coarse[configuration(t)]["summary"]["makespan_seconds"]}
                  for t in trials]
    result = {"scope": plan["scope"], "measurement_kind": "single_observation_per_configuration",
              "plan_sha256": digest(plan), "source_coarse_plan_sha256": digest(coarse_plan),
              "report_source_sha256": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in
                  (Path(__file__), Path(__file__).with_name("report_scheduling_study.py"))},
              "total_evaluations": len(evaluations), "trials": observed, "comparisons": reductions,
              "cross_mesh_observations": cross_mesh,
              "objective_check": {"relative_tolerance": 1e-4, "passed": maximum <= 1e-4,
                                  "maximum_relative_difference": maximum, "override_requested": allow_drift},
              "objective_differences": consistency,
              "raw_input_objective_and_stopping_audit_passed": True}
    output.mkdir(parents=True, exist_ok=False)
    write_json(output / "comparison.json", result)
    for filename, rows in (("trials.csv", observed), ("evaluations.csv", evaluations)):
        with (output / filename).open("w", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(rows[0])); writer.writeheader(); writer.writerows(rows)
    lines = ["# Original mesh spacing scheduling results", "", plan["scope"], "",
             f"{len(trials)} campaigns; {len(evaluations)} successful evaluations; 48 physical CPU cores. "
             "Each configuration was executed once. All reported campaign times are individual observations, without repeated-run averages or error bars.", "",
             "Global and slot mesh spacings are 0.125 mm and 0.0625 mm. Only these two input fields differ from the coarse study. "
             "The six handpicked geometries and exact input orders are unchanged; coarse pilot rankings may not rank fine-grid runtimes correctly.", "",
             "## Observed performance", "",
             "| Order | Slots × threads | Policy | Makespan (min) | CPU utilization | Slot occupancy | Throughput (tasks/h) | Queue wait (s/task) |",
             "|---|---:|---|---:|---:|---:|---:|---:|"]
    for t in sorted(observed, key=lambda t: (t["order"], t["workers"], t["strategy"])):
        lines.append(f"| {t['order']} | {t['workers']} × {t['threads']} | {t['strategy']} | {t['makespan_seconds']/60:.2f} | "
                     f"{t['cpu_utilization']:.1%} | {t['slot_utilization']:.1%} | {t['successful_throughput_per_hour']:.2f} | {t['mean_queue_wait_seconds']:.2f} |")
    lines += ["", "## Dynamic versus fixed assignment", "",
              "Positive reductions indicate shorter dynamic makespan. Negative reductions indicate longer dynamic makespan. "
              "All comparisons below use six slots and eight threads per task.", "",
              "| Order | Dynamic vs batch | Dynamic vs static block | Dynamic vs static cyclic | Lowest observed time |",
              "|---|---:|---:|---:|---|"]
    for order in plan["workloads"]:
        values = [r["makespan_reduction"] for r in reductions if r["order"] == order]
        best = min(POLICIES, key=lambda p: lookup[order, p, primary["workers"], primary["threads"]]["summary"]["makespan_seconds"])
        lines.append(f"| {order} | {values[0]:+.1%} | {values[1]:+.1%} | {values[2]:+.1%} | {best} |")
    baseline = lookup[plan["resource_order"], "dynamic", primary["workers"], primary["threads"]]["summary"]["makespan_seconds"]
    alternative = lookup[plan["resource_order"], "dynamic", 12, 4]["summary"]["makespan_seconds"]
    change = 1-alternative/baseline
    lines += ["", "## Fixed-budget resource allocation", "",
              f"For shuffled inputs, 6 × 8 took {baseline/60:.2f} minutes and 12 × 4 took {alternative/60:.2f} minutes: "
              f"the latter was {abs(change):.1%} {'shorter' if change >= 0 else 'longer'}. "
              "Twelve slots can launch all twelve tasks. This tests concurrency and threads per task, not a different scheduling algorithm.", "",
              "## Comparison with coarse repetition 1", "",
              "Both columns contain individual runs, with no averaging across coarse repetitions. "
              "The mesh change affects solver workload and numerical results; ratios are not scheduling speedups.", "",
              "| Configuration | Coarse r1 (min) | Original mesh (min) | Fine / coarse time |", "|---|---:|---:|---:|"]
    for row in cross_mesh:
        lines.append(f"| {row['trial']} | {row['coarse_r1_seconds']/60:.2f} | {row['fine_seconds']/60:.2f} | {row['fine_over_coarse']:.2f}× |")
    lines += ["", "## Validation and limitations", "",
              f"Raw inputs, objectives and both solver stopping checks passed for every evaluation. "
              f"Strict within-study objective consistency: **{'PASS' if maximum <= 1e-4 else 'FAIL'}**; "
              f"maximum relative difference {maximum:.5%}, threshold 0.01%. "
              "Reference values are the first observed objective for each case ID. An override preserves any failed check and only permits timing analysis.", "",
              "A single run per configuration cannot establish statistical superiority or repeatability. "
              "The CPU pool is pinned but not exclusively reserved; background load, CPU frequency, contention and stopping-step changes can affect timing. "
              "The baseline mesh spacings are restored without claiming physical convergence, numerical equivalence, or original baseline geometry. "
              "No equality between fine and coarse objectives is assumed. Slot occupancy differs from CPU utilization. "
              "This is application-level CPU scheduling, not Slurm/CHTC queue timing or GPU acceleration.", ""]
    if plots:
        for t in trials:
            t["timeline"] = json.loads((root / t["id"] / "timeline.json").read_text())
        draw(plan, trials, output)
        lines += ["![Policy comparison](policies.png)", "", "![Resource comparison](resources.png)", "", "![Time-slot diagram](timeline.png)", ""]
    (output / "report.md").write_text("\n".join(lines))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("study", type=Path)
    parser.add_argument("--coarse-study", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--allow-objective-drift", action="store_true")
    parser.add_argument("--plots", action="store_true")
    args = parser.parse_args()
    result = report(args.study, args.output, args.coarse_study, args.allow_objective_drift, args.plots)
    print(json.dumps({k: result[k] for k in ("total_evaluations", "objective_check")}, indent=2))
