"""Freeze matched orders and counterbalanced trials from a successful runtime pilot."""
import argparse
import copy
import json
import random
from pathlib import Path

from campaign_common import digest, write_json
from run_scheduling_study import validate_plan


def make_plan(pilot, repeats_per_design=2, seed=759, workers=6, threads=4, resource_threads=(2,)):
    state = json.loads((pilot / "state.json").read_text())
    if state["status"] != "completed" or state["resume_count"]:
        raise ValueError("Use a fully successful uninterrupted pilot.")
    ranked = sorted(state["tasks"], key=lambda t:t["attempts"][-1]["wall_seconds"], reverse=True)
    cpus = state["settings"]["cpus"]
    if workers * threads != len(cpus) or repeats_per_design < 1:
        raise ValueError("Invalid study resources or workload size.")
    grouped = [{"id": f"{task['id']}_r{r+1:02d}", "parameters": copy.deepcopy(task["parameters"])}
               for task in ranked for r in range(repeats_per_design)]
    lookup = {c["id"]:c for c in grouped}
    interleaved = [lookup[f"{task['id']}_r{r+1:02d}"]
                   for r in range(repeats_per_design) for task in reversed(ranked)]
    shuffled = grouped.copy(); random.Random(seed).shuffle(shuffled)
    workloads = {name:{"cases": cases} for name,cases in
                 (("grouped",grouped), ("interleaved",interleaved), ("shuffled",shuffled))}
    configurations = [{"order": order, "strategy": policy, "workers": workers, "threads": threads}
                      for order in workloads for policy in ("batch", "static-block", "static-cyclic", "dynamic")]
    for nt in resource_threads:
        if nt == threads or nt < 1 or len(cpus) % nt:
            raise ValueError("Resource thread counts must be distinct divisors of the CPU budget.")
        configurations.append({"order": "shuffled", "strategy": "dynamic", "workers": len(cpus)//nt, "threads": nt})
    random.Random(seed+1).shuffle(configurations)
    trials = []
    for repeat, configs in ((1,configurations), (2,list(reversed(configurations)))):
        for c in configs:
            trials.append({**c, "repeat":repeat,
                           "id":f"r{repeat}-{c['order']}-{c['strategy']}-w{c['workers']}-t{c['threads']}"})
    plan = {"schema_version":1, "scope":"Real coarse-grid scheduling only; geometries are unvalidated workload candidates.",
            "seed":seed, "cpus":cpus, "case_timeout":300, "campaign_timeout":600,
            "primary_resources":{"workers":workers,"threads":threads},
            "resource_order":"shuffled", "timeline_order":"grouped",
            "pilot_state_sha256":digest(state),
            "pilot_durations_seconds":{t["id"]:t["attempts"][-1]["wall_seconds"] for t in ranked},
            "repeats_per_design":repeats_per_design, "workloads":workloads, "trials":trials}
    validate_plan(plan)
    return plan


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pilot", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repeats-per-design", type=int, default=2)
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--resource-threads", type=int, nargs="+", default=[2])
    args = parser.parse_args()
    if args.output.exists(): parser.error("Output already exists.")
    write_json(args.output, make_plan(args.pilot, args.repeats_per_design, workers=args.workers,
                                    threads=args.threads, resource_threads=args.resource_threads))
