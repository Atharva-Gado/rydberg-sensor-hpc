"""Durable fixed-workload scheduler. Only the controller writes campaign state."""
import argparse
import csv
import fcntl
import hashlib
import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

from campaign_common import alive, digest, physical_cpus, process_token, write_json
from execution_resources import validate_resources

PROJECT = Path(__file__).resolve().parents[1]
TERMINAL = {"completed", "failed"}
STRATEGIES = ("serial", "batch", "static-block", "static-cyclic", "dynamic")


def _measured_sum(values):
    """Sum recorded durations. A null measurement stays null instead of failing the total."""
    total = 0
    for value in values:
        if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        total += value
    return total


def assigned_slots(count, workers, strategy):
    """Static workers keep private queues; only batch imposes a wave barrier."""
    if strategy == "static-cyclic":
        return [index % workers for index in range(count)]
    if strategy == "static-block":
        quotient, remainder = divmod(count, workers)
        return [slot for slot in range(workers)
                for _ in range(quotient + (slot < remainder))]
    return [None] * count


def read_cases(path, threads):
    document = json.loads(path.read_text())
    if document.get("schema_version") != 1 or not document.get("cases"):
        raise ValueError("Expected schema_version 1 and a nonempty cases list.")
    cases, seen = [], set()
    for item in document["cases"]:
        name = item["id"]
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", name) or name in seen:
            raise ValueError(f"Invalid or duplicate case ID: {name!r}")
        seen.add(name)
        if ("config" in item) == ("parameters" in item):
            raise ValueError("Each case needs exactly one of config or parameters.")
        config = (json.loads((path.parent / item["config"]).read_text()) if "config" in item
                  else json.loads(json.dumps(item["parameters"])))
        config["numerics"]["threads"] = threads
        cases.append({"id": name, "parameters": config, "config_sha256": digest(config)})
    return document.get("label", path.stem), cases


def export_results(root, state):
    end = state.get("finished_at") or time.time()
    elapsed = max(0.0, end - state["started_at"])
    rows, feedback, timeline = [], [], []
    cpu = busy = 0.0
    complete_cpu = True
    for task in state["tasks"]:
        attempts = task["attempts"]
        latest = attempts[-1] if attempts else {}
        first_start = attempts[0].get("started_at", attempts[0]["dispatched_at"]) if attempts else None
        row = {"case_id": task["id"], "status": task["status"], "attempts": len(attempts),
               "rail_width_mm": task["parameters"]["geometry"]["rail_width_mm"],
               "started_at": first_start, "ended_at": latest.get("ended_at"),
               "queue_wait_seconds": None if first_start is None else max(0.0, first_start - task["queued_at"]),
               "wall_seconds": latest.get("wall_seconds"), "cpu_seconds": latest.get("cpu_seconds"),
               "max_rss_kib": latest.get("max_rss_kib"),
               "objective": latest.get("objective") if task["status"] == "completed" else None,
               "error": latest.get("error", ""), "result_path": latest.get("result_path", "")}
        rows.append(row)
        if task["status"] in TERMINAL:
            feedback.append({"id": task["id"], "parameters": task["parameters"],
                             "status": task["status"], "objective": row["objective"],
                             "runtime_seconds": row["wall_seconds"], "error": row["error"],
                             "optimization_ready": latest.get("optimization_ready", False)})
        for number, attempt in enumerate(attempts, 1):
            start = attempt.get("started_at", attempt["dispatched_at"])
            finish = attempt.get("ended_at", end)
            busy += max(0.0, finish - start)
            if attempt.get("cpu_seconds") is None:
                complete_cpu = False
            else:
                cpu += attempt["cpu_seconds"]
            timeline.append({"id": task["id"], "attempt": number, "slot": attempt["slot"],
                             "status": attempt["status"], "start_seconds": start-state["started_at"],
                             "end_seconds": finish-state["started_at"], "cpus": attempt["cpus"]})
    counts = {status: sum(t["status"] == status for t in state["tasks"])
              for status in ("pending", "running", "completed", "failed", "interrupted")}
    summary = {
        "schema_version": 1, "label": state["label"], "status": state["status"],
        "strategy": state["settings"]["strategy"], "settings": state["settings"],
        "comparison_key": state["comparison_key"], "host": state["host"],
        "n_cases": len(rows), "counts": counts, "resumed": state["resume_count"] > 0,
        "resume_count": state["resume_count"], "makespan_seconds": elapsed,
        "successful_throughput_per_hour": counts["completed"] * 3600 / elapsed if elapsed else 0,
        "slot_utilization": busy / (state["settings"]["workers"] * elapsed) if elapsed else 0,
        "cpu_seconds": cpu, "cpu_measurement_complete": complete_cpu,
        "cpu_utilization": cpu / (state["settings"]["cpu_budget"] * elapsed) if elapsed else 0,
        "failed_attempts": sum(a["status"] == "failed" for t in state["tasks"] for a in t["attempts"]),
        "failed_wall_seconds": _measured_sum(
            a.get("wall_seconds") for t in state["tasks"] for a in t["attempts"] if a["status"] == "failed"),
        "interrupted_attempts": sum(a["status"] == "interrupted" for t in state["tasks"] for a in t["attempts"]),
        "total_attempts": sum(len(t["attempts"]) for t in state["tasks"]),
        "retry_wall_seconds": _measured_sum(
            a.get("wall_seconds") for t in state["tasks"] for a in t["attempts"][1:]),
        "mean_queue_wait_seconds": (sum(r["queue_wait_seconds"] for r in rows if r["queue_wait_seconds"] is not None)
                                    / max(1, sum(r["queue_wait_seconds"] is not None for r in rows))),
        "best_objective": max((r["objective"] for r in rows if r["objective"] is not None), default=None),
        "notes": ["Queue wait is application queue time, not Slurm/CHTC queue time.",
                  "Makespan includes downtime after controller interruption; resumed campaigns are flagged.",
                  "CPU utilization is measured CPU time divided by CPU budget times makespan.",
                  "Slot utilization is occupied slot-seconds divided by configured workers times makespan.",
                  "max_rss_kib is a per-attempt maximum child-process RSS, not aggregate concurrent RSS.",
                  "Completed preliminary evaluations are not physically validated production results."],
    }
    write_json(root / "summary.json", summary)
    write_json(root / "timeline.json", timeline)
    write_json(root / "feedback.json", {"schema_version": 1, "completed": feedback,
                                        "pending": [t["id"] for t in state["tasks"] if t["status"] not in TERMINAL]})
    with (root / "results.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    return summary


class _ExternalHandle:
    def wait(self):
        return 0


class Controller:
    def __init__(self, root, state):
        self.root, self.state = root, state
        self.stop = False
        self.handles = {}
        self.provider = None

    def save(self):
        write_json(self.root / "state.json", self.state)

    def event(self, kind, **values):
        row = {"time": time.time(), "event": kind, **values}
        with (self.root / "events.jsonl").open("a") as stream:
            stream.write(json.dumps(row, allow_nan=False) + "\n")
        print(json.dumps(row), flush=True)

    def active(self):
        return [task for task in self.state["tasks"] if task["status"] == "running"]

    def poll(self):
        changed = False
        for task in self.active():
            attempt = task["attempts"][-1]
            if self.provider is not None and hasattr(self.provider, "refresh"):
                observation = self.provider.refresh(task, attempt)
                if observation == "unknown":
                    if attempt.get("infrastructure") != "unknown":
                        attempt["infrastructure"] = "unknown"
                        self.event("infrastructure_unknown", id=task["id"], slot_kept=True)
                        changed = True
                    continue
                if attempt.get("infrastructure") == "unknown":
                    attempt["infrastructure"] = "reachable"
                    changed = True
            path = Path(attempt["directory"]) / "attempt.json"
            record = json.loads(path.read_text()) if path.exists() else None
            if self.provider is None:
                live = alive(attempt["worker_pid"], attempt["worker_token"])
            else:
                live = self.provider.worker_alive(task, attempt)
            if record and record["status"] != "running" and not live:
                attempt.update(record)
                task["status"] = record["status"]
                self.event("finished", id=task["id"], status=task["status"],
                           objective=record.get("objective"), wall_seconds=record.get("wall_seconds"))
                changed = True
            elif not live:
                attempt.update(status="interrupted", ended_at=time.time(),
                               error="Worker disappeared without a final record; attempt retained.", cpu_seconds=None)
                task["status"] = "interrupted"
                self.event("interrupted", id=task["id"])
                changed = True
            handle = self.handles.get(task["id"])
            if handle is not None and task["status"] != "running":
                handle.wait()
                del self.handles[task["id"]]
        if changed:
            self.save()
            export_results(self.root, self.state)

    def launch(self, task, slot, starter=None):
        settings = self.state["settings"]
        if digest(json.loads(Path(task["config_path"]).read_text())) != task["config_sha256"]:
            raise ValueError(f"Input snapshot changed before dispatch: {task['id']}")
        directory = self.root / "cases" / task["id"] / f"attempt-{len(task['attempts'])+1:03d}"
        quota = settings.get("binding") == "docker_quota"
        command = [sys.executable, settings["evaluator"], task["config_path"], str(directory / "evaluation"),
                   "--execution-mode", settings["execution_mode"],
                   "--reference-timeout", str(settings["reference_timeout"]),
                   "--silicon-timeout", str(settings["silicon_timeout"])]
        # Static campaigns keep a local worker. A session provider starts its own gateway worker.
        if starter is None and not quota:
            directory.mkdir(parents=True, exist_ok=False)
            cpus = settings["cpus"][slot*settings["threads"]:(slot+1)*settings["threads"]]
            write_json(directory / "spec.json", {"command": command, "cpus": cpus,
                        "attempt_dir": str(directory), "config": task["config_path"],
                        "config_sha256": task["config_sha256"],
                        "timeout_seconds": settings["case_timeout"]})
            with (directory / "worker.log").open("x") as log:
                handle = subprocess.Popen([sys.executable, str(PROJECT / "scripts/campaign_worker.py"),
                                           str(directory / "spec.json")], stdout=log, stderr=subprocess.STDOUT,
                                          start_new_session=True)
            attempt = {"directory": str(directory), "slot": slot, "cpus": cpus, "status": "running",
                       "dispatched_at": time.time(), "worker_pid": handle.pid,
                       "worker_token": process_token(handle.pid)}
            task["attempts"].append(attempt)
            task["status"] = "running"
            self.handles[task["id"]] = handle
            self.save()
            self.event("started", id=task["id"], slot=slot, cpus=cpus, attempt=len(task["attempts"]))
            return
        reusable = quota and directory.is_dir() and (directory / "dispatch.json").is_file()
        if directory.exists() and not reusable:
            raise FileExistsError(f"Attempt directory already exists: {directory}")
        if not directory.exists():
            directory.mkdir(parents=True, exist_ok=False)
        if quota:
            cpus = [f"quota-{slot}"]
        else:
            cpus = settings["cpus"][slot*settings["threads"]:(slot+1)*settings["threads"]]
        if not (directory / "spec.json").is_file():
            write_json(directory / "spec.json", {"command": command, "cpus": cpus,
                        "attempt_dir": str(directory), "config": task["config_path"],
                        "config_sha256": task["config_sha256"],
                        "timeout_seconds": settings["case_timeout"]})
        extra = {}
        if starter is None:
            with (directory / "worker.log").open("x") as log:
                handle = subprocess.Popen([sys.executable, str(PROJECT / "scripts/campaign_worker.py"),
                                           str(directory / "spec.json")], stdout=log, stderr=subprocess.STDOUT,
                                          start_new_session=True)
            worker_pid = handle.pid
            worker_token = process_token(handle.pid)
            self.handles[task["id"]] = handle
        else:
            started = starter(directory, command, cpus)
            worker_pid = started.get("pid")
            worker_token = started["token"]
            for key in ("backend", "container_id", "container_name", "memory", "resource_binding"):
                if key in started:
                    extra[key] = started[key]
            self.handles[task["id"]] = _ExternalHandle()
        attempt = {"directory": str(directory), "slot": slot, "cpus": cpus, "status": "running",
                   "dispatched_at": time.time(), "worker_pid": worker_pid,
                   "worker_token": worker_token, **extra}
        task["attempts"].append(attempt)
        task["status"] = "running"
        self.save()
        self.event("started", id=task["id"], slot=slot, cpus=cpus, attempt=len(task["attempts"]))

    def ready(self, slot=None):
        tasks = self.state["tasks"]
        pending = [task for task in tasks if task["status"] == "pending"]
        if self.state["settings"]["strategy"] == "batch" and pending:
            wave = min(t["batch"] for t in tasks if t["status"] in ("pending", "running"))
            pending = [t for t in pending if t["batch"] == wave]
        if slot is not None:
            pending = [t for t in pending if t.get("assigned_slot") in (None, slot)]
        return pending

    def cancel(self):
        if self.provider is not None and hasattr(self.provider, "cancel_running"):
            self.provider.cancel_running()
            deadline = time.monotonic() + 8
            while self.active() and time.monotonic() < deadline:
                self.poll()
                time.sleep(0.1)
            for handle in list(self.handles.values()):
                handle.wait()
            self.handles.clear()
            self.poll()
            return
        active = self.active()
        for task in active:
            a = task["attempts"][-1]
            if alive(a["worker_pid"], a["worker_token"]):
                try:
                    os.killpg(a["worker_pid"], signal.SIGTERM)
                except ProcessLookupError:
                    pass
        deadline = time.monotonic() + 8
        while self.active() and time.monotonic() < deadline:
            self.poll()
            time.sleep(0.1)
        for task in self.active():
            a = task["attempts"][-1]
            if alive(a["worker_pid"], a["worker_token"]):
                try:
                    os.killpg(a["worker_pid"], signal.SIGKILL)
                except ProcessLookupError:
                    pass
        for handle in self.handles.values():
            handle.wait()
        self.poll()

    def dispatch_once(self, provider=None):
        """Poll, ask the session for more work, and launch free slots."""
        if provider is not None:
            self.provider = provider
        settings = self.state["settings"]
        limit = 1 if settings["strategy"] == "serial" else settings["workers"]
        self.poll()
        if provider is not None:
            provider.sync(self)
        active = self.active()
        ready = self.ready()
        if not active and not ready and (provider is None or not provider.wants_dispatch()):
            return "idle"
        used = {t["attempts"][-1]["slot"] for t in active}
        starter = None if provider is None else provider.starter
        for slot in range(settings["workers"]):
            if len(active) >= limit:
                break
            if slot in used:
                continue
            eligible = self.ready(slot)
            if not eligible:
                continue
            task = eligible[0]
            self.launch(task, slot, starter)
            active.append(task)
            used.add(slot)
        return "continue"

    def run(self, provider=None):
        settings = self.state["settings"]
        limit = 1 if settings["strategy"] == "serial" else settings["workers"]
        if provider is not None:
            self.provider = provider
        self.state["status"] = "running"
        self.save()
        old = {}
        def stop(signum, frame):
            self.stop = True
        for sig in (signal.SIGTERM, signal.SIGINT):
            old[sig] = signal.signal(sig, stop)
        try:
            while not self.stop:
                if provider is not None:
                    if self.dispatch_once(provider) == "idle":
                        break
                else:
                    self.poll()
                    active = self.active()
                    ready = self.ready()
                    if not active and not ready:
                        break
                    used = {t["attempts"][-1]["slot"] for t in active}
                    for slot in range(settings["workers"]):
                        if len(active) >= limit:
                            break
                        if slot not in used:
                            eligible = self.ready(slot)
                            if eligible:
                                task = eligible[0]
                                self.launch(task, slot)
                                active.append(task)
                time.sleep(0.1)
        except BaseException:
            self.stop = True
            raise
        finally:
            if self.stop:
                self.cancel()
            for sig, handler in old.items():
                signal.signal(sig, handler)
            statuses = {t["status"] for t in self.state["tasks"]}
            self.state["status"] = ("interrupted" if self.stop or "interrupted" in statuses
                                    else "completed" if statuses == {"completed"} else "completed_with_failures")
            self.state["finished_at"] = time.time()
            self.save()
            summary = export_results(self.root, self.state)
            self.event("campaign_finished", status=self.state["status"], makespan_seconds=summary["makespan_seconds"])
        return 0 if self.state["status"] == "completed" else 130 if self.stop else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--strategy", choices=STRATEGIES, default="dynamic")
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--threads", type=int, default=2)
    parser.add_argument("--cpu-budget", type=int)
    parser.add_argument("--cpu-list", help="Exact comma-separated CPU affinity pool, in slot order.")
    parser.add_argument("--execution-mode", choices=("local", "slurm"), default="local")
    parser.add_argument("--reference-timeout", type=int, default=1800)
    parser.add_argument("--silicon-timeout", type=int, default=7200)
    parser.add_argument("--case-timeout", type=int, default=9600)
    parser.add_argument("--evaluator", type=Path, default=PROJECT / "scripts/evaluate_slot.py")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--retry-failed", action="store_true")
    args = parser.parse_args()
    if sys.platform != "linux":
        parser.error("The campaign executor requires Linux CPU affinity and /proc; reports are portable.")
    if min(args.workers, args.threads, args.reference_timeout, args.silicon_timeout, args.case_timeout) < 1:
        parser.error("Workers, threads, and timeouts must be positive.")
    budget = args.cpu_budget if args.cpu_budget is not None else args.workers * args.threads
    if budget < args.workers * args.threads:
        parser.error("CPU budget must cover workers times threads.")
    if args.retry_failed and not args.resume:
        parser.error("--retry-failed requires --resume.")
    try:
        validate_resources(args.execution_mode, budget)
        available = physical_cpus()
        cpus = ([int(value) for value in args.cpu_list.split(",")]
                if args.cpu_list else available[:budget])
        if len(cpus) != len(set(cpus)) or not set(cpus).issubset(available):
            raise ValueError("CPU list must contain unique allowed CPU IDs.")
        if args.cpu_list and len(cpus) != budget:
            raise ValueError("CPU list length must equal the CPU budget.")
        if len(cpus) < budget:
            raise ValueError("Insufficient CPUs in the process affinity mask.")
        label, cases = read_cases(args.cases.resolve(), args.threads)
        evaluator = args.evaluator.resolve()
        evaluator_sha = hashlib.sha256(evaluator.read_bytes()).hexdigest()
    except (ValueError, KeyError, OSError, TypeError) as error:
        parser.error(str(error))
    settings = {"strategy": args.strategy, "workers": args.workers, "threads": args.threads,
                "cpu_budget": budget, "cpus": cpus, "execution_mode": args.execution_mode,
                "reference_timeout": args.reference_timeout, "silicon_timeout": args.silicon_timeout,
                "case_timeout": args.case_timeout, "evaluator": str(evaluator), "evaluator_sha256": evaluator_sha}
    pipeline = ("prepare_slot.py", "run_slot.py", "build_slot.m", "compare_slot.m",
                "load_openems.m", "execution_resources.py", "campaign_worker.py",
                "campaign.py", "campaign_common.py")
    settings["pipeline_sha256"] = {name: hashlib.sha256((PROJECT / "scripts" / name).read_bytes()).hexdigest()
                                   for name in pipeline}
    packages = PROJECT / "environment/package-sha256.txt"
    settings["runtime_manifest_sha256"] = hashlib.sha256(packages.read_bytes()).hexdigest() if packages.exists() else None
    identity = digest({"cases": cases, "settings": settings})
    root = args.output.resolve()
    if root.exists() and not args.resume:
        parser.error("Output exists; choose a fresh directory or use --resume.")
    if args.resume and not (root / "state.json").is_file():
        parser.error("Cannot resume without an existing state.json.")
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.error("Another controller owns this campaign.")
        if args.resume:
            state = json.loads((root / "state.json").read_text())
            if state["identity"] != identity or state["host"] != socket.gethostname():
                parser.error("Resume requires the same workload, settings, evaluator, and host.")
            for task in state["tasks"]:
                if digest(json.loads(Path(task["config_path"]).read_text())) != task["config_sha256"]:
                    parser.error(f"Input snapshot changed: {task['id']}")
            controller = Controller(root, state)
            # PID tokens only make sense on the original boot.
            if state["boot_id"] != Path('/proc/sys/kernel/random/boot_id').read_text().strip():
                for task in controller.active():
                    task["attempts"][-1]["worker_token"] = None
            controller.poll()
            state["boot_id"] = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
            for task in state["tasks"]:
                if task["status"] == "interrupted" or (args.retry_failed and task["status"] == "failed"):
                    task["status"] = "pending"
            if all(t["status"] in TERMINAL for t in state["tasks"]):
                if state["status"] not in ("completed", "completed_with_failures"):
                    state["resume_count"] += 1
                    state["finished_at"] = time.time()
                    state["status"] = ("completed" if all(t["status"] == "completed" for t in state["tasks"])
                                       else "completed_with_failures")
                    controller.save()
                export_results(root, state)
                return 0 if all(t["status"] == "completed" for t in state["tasks"]) else 1
            state["resume_count"] += 1
            state["finished_at"] = None
        else:
            now = time.time()
            (root / "inputs").mkdir()
            tasks = []
            allocation = assigned_slots(len(cases), args.workers, args.strategy)
            for index, case in enumerate(cases):
                config_path = root / "inputs" / f"{case['id']}.json"
                write_json(config_path, case["parameters"])
                tasks.append({**case, "config_path": str(config_path), "batch": index // args.workers,
                              "assigned_slot": allocation[index],
                              "status": "pending", "queued_at": now, "attempts": []})
            comparison = {"cases": cases, "settings": {k: v for k, v in settings.items() if k != "strategy"}}
            state = {"schema_version": 1, "identity": identity, "comparison_key": digest(comparison),
                     "label": label, "settings": settings, "host": socket.gethostname(),
                     "boot_id": Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
                     "started_at": now, "finished_at": None, "status": "pending",
                     "resume_count": 0, "tasks": tasks}
            controller = Controller(root, state)
        # Verify immutable input snapshots before launching or adopting work.
        for task in state["tasks"]:
            if digest(json.loads(Path(task["config_path"]).read_text())) != task["config_sha256"]:
                parser.error(f"Input snapshot changed: {task['id']}")
        return controller.run()
