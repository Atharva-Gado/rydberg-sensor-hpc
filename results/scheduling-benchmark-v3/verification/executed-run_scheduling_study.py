"""Execute a frozen, bounded study plan; never overlap measured campaigns."""
import argparse
import fcntl
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

from campaign import STRATEGIES, read_cases
from campaign_common import digest, write_json

ROOT = Path(__file__).resolve().parents[1]


def validate_plan(plan):
    if plan.get("schema_version") != 1 or not plan.get("trials"):
        raise ValueError("Expected a nonempty schema_version 1 study.")
    cpus = plan["cpus"]
    if not cpus or len(set(cpus)) != len(cpus) or any(type(c) is not int or c < 0 for c in cpus):
        raise ValueError("Invalid CPU pool.")
    for field in ("case_timeout", "campaign_timeout"):
        if type(plan[field]) is not int or plan[field] < 1:
            raise ValueError("Timeouts must be positive integers.")
    seen = set()
    workloads = {}
    for trial in plan["trials"]:
        name = trial["id"]
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", name) or name in seen:
            raise ValueError("Invalid or duplicate trial ID.")
        seen.add(name)
        if trial["strategy"] not in STRATEGIES:
            raise ValueError("Unknown strategy.")
        if any(type(trial[k]) is not int or trial[k] < 1 for k in ("workers", "threads", "repeat")):
            raise ValueError("Invalid trial resources or repeat.")
        if trial["workers"] * trial["threads"] != len(cpus):
            raise ValueError("Every trial must use the same full CPU budget.")
        if trial["order"] not in plan["workloads"]:
            raise ValueError("Missing workload order.")
    for name, document in plan["workloads"].items():
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", name):
            raise ValueError("Invalid workload order name.")
        if not document.get("cases"):
            raise ValueError("Empty workload.")
        normalized = {}
        for case in document["cases"]:
            if case["id"] in normalized or "parameters" not in case:
                raise ValueError("Study workloads need unique IDs and embedded inputs.")
            cfg = json.loads(json.dumps(case["parameters"]))
            cfg["numerics"].pop("threads", None)
            normalized[case["id"]] = cfg
        workloads[name] = digest(normalized)
    if len(set(workloads.values())) != 1:
        raise ValueError("Orders must contain exactly the same case/input multiset.")


def successful(summary):
    return (summary["status"] == "completed" and not summary["resumed"]
            and not summary["failed_attempts"] and not summary["interrupted_attempts"]
            and summary["cpu_measurement_complete"]
            and summary["counts"]["completed"] == summary["n_cases"])


def run(plan_path, output, resume=False):
    plan = json.loads(plan_path.read_text())
    validate_plan(plan)
    if output.exists() and not resume:
        raise ValueError("Output exists; use a fresh directory or --resume.")
    output.mkdir(parents=True, exist_ok=True)
    with (output / ".study.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        frozen = output / "plan.json"
        if frozen.exists() and digest(json.loads(frozen.read_text())) != digest(plan):
            raise ValueError("Cannot resume a different study plan.")
        write_json(frozen, plan)
        for order, document in plan["workloads"].items():
            path = output / f"workload-{order}.json"
            write_json(path, {"schema_version": 1, "label": order, **document})
            read_cases(path, 1)  # Reject malformed inputs before any campaign starts.
        status_path = output / "study-status.json"
        status = (json.loads(status_path.read_text()) if status_path.exists()
                  else {"status": "pending", "records": [], "started_at": time.time(),
                        "runner_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()})
        if status["runner_sha256"] != hashlib.sha256(Path(__file__).read_bytes()).hexdigest():
            raise ValueError("Study runner changed; preserve this run and start a new study.")
        active = None
        interrupted = False

        def stop(signum, frame):
            nonlocal interrupted
            interrupted = True
            if active is not None and active.poll() is None:
                active.send_signal(signal.SIGTERM)

        old = {sig: signal.signal(sig, stop) for sig in (signal.SIGINT, signal.SIGTERM)}
        try:
            done = {r["id"] for r in status["records"] if r["exit_code"] == 0}
            for trial in plan["trials"]:
                target = output / trial["id"]
                if trial["id"] in done:
                    if not successful(json.loads((target / "summary.json").read_text())):
                        raise ValueError("Previously completed trial is invalid.")
                    continue
                if interrupted:
                    status["status"] = "interrupted"
                    return 130
                if target.exists():
                    raise ValueError(f"Unfinished trial {target}; retain it and create a new study. "
                                     "Interrupted measurements cannot be silently resumed or replaced.")
                command = [sys.executable, str(ROOT / "run_campaign.py"),
                           str(output / f"workload-{trial['order']}.json"), "--output", str(target),
                           "--strategy", trial["strategy"], "--workers", str(trial["workers"]),
                           "--threads", str(trial["threads"]), "--cpu-budget", str(len(plan["cpus"])),
                           "--cpu-list", ",".join(map(str, plan["cpus"])),
                           "--case-timeout", str(plan["case_timeout"]),
                           "--reference-timeout", str(plan["case_timeout"]),
                           "--silicon-timeout", str(plan["case_timeout"])]
                entry = {**trial, "command": command, "started_at": time.time(),
                         "load_before": os.getloadavg()}
                status.update(status="running", current=trial["id"])
                write_json(status_path, status)
                deadline = time.monotonic() + plan["campaign_timeout"]
                timed_out = False
                with (output / f"{trial['id']}.log").open("x") as log:
                    active = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT)
                    while active.poll() is None:
                        if time.monotonic() > deadline or interrupted:
                            timed_out = not interrupted
                            active.send_signal(signal.SIGTERM)
                            active.wait(timeout=30)  # Controller terminates its detached workers.
                            break
                        time.sleep(0.5)
                summary_path = target / "summary.json"
                valid = summary_path.exists() and successful(json.loads(summary_path.read_text()))
                code = 124 if timed_out else 130 if interrupted else active.returncode
                if code == 0 and not valid:
                    code = 1
                entry.update(ended_at=time.time(), exit_code=code, load_after=os.getloadavg())
                status["records"].append(entry)
                write_json(status_path, status)
                print(json.dumps({"trial": trial["id"], "exit_code": code}), flush=True)
                if code != 0:
                    status["status"] = "interrupted" if interrupted else "failed"
                    return code
            status["status"] = "completed"
            status.setdefault("finished_at", time.time())
            return 0
        except BaseException as error:
            if active is not None and active.poll() is None:
                active.send_signal(signal.SIGTERM)
                active.wait(timeout=30)
            status.update(status="failed", error=str(error))
            raise
        finally:
            write_json(status_path, status)
            for sig, handler in old.items():
                signal.signal(sig, handler)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--resume", action="store_true", help="Skip recorded successful trials only.")
    args = parser.parse_args()
    raise SystemExit(run(args.plan.resolve(), args.output.resolve(), args.resume))
