"""One detached, CPU-pinned evaluator attempt; survives controller restarts."""
import argparse
import json
import math
import os
import resource
import signal
import subprocess
import sys
import time
from pathlib import Path

from campaign_common import digest, process_token, write_json


def group_members(group):
    for path in Path("/proc").glob("[0-9]*/stat"):
        try:
            fields = path.read_text().rsplit(")", 1)[1].split()
            pid = int(path.parent.name)
            if int(fields[2]) == group and pid != os.getpid() and fields[0] != "Z":
                yield pid
        except (OSError, ValueError):
            continue


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("spec")
    spec = json.loads(Path(parser.parse_args().spec).read_text())
    directory = Path(spec["attempt_dir"])
    record_path = directory / "attempt.json"
    os.sched_setaffinity(0, spec["cpus"])
    stop = False

    def request_stop(signum, frame):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    record = {"status": "running", "worker_pid": os.getpid(),
              "worker_token": process_token(os.getpid()), "cpus": spec["cpus"],
              "started_at": time.time(), "objective": None}
    write_json(record_path, record)
    started = time.monotonic()
    own_start = resource.getrusage(resource.RUSAGE_SELF)
    child = None
    stopped_at = None
    reason = None
    try:
        expected_config = json.loads(Path(spec["config"]).read_text())
        if digest(expected_config) != spec.get("config_sha256", digest(expected_config)):
            raise RuntimeError("Input snapshot changed before evaluator launch.")
        with (directory / "evaluator.log").open("x") as log:
            child = subprocess.Popen(spec["command"], stdout=log, stderr=subprocess.STDOUT)
            while child.poll() is None:
                if (stop or time.monotonic() - started > spec["timeout_seconds"]) and stopped_at is None:
                    reason = "interrupted" if stop else "timeout"
                    stopped_at = time.monotonic()
                    os.killpg(os.getpgrp(), signal.SIGTERM)
                if stopped_at is not None and time.monotonic() - stopped_at > 5:
                    for pid in group_members(os.getpgrp()):
                        try:
                            os.kill(pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                time.sleep(0.1)
            record["exit_code"] = child.wait()
        if reason is not None or stop:
            record.update(status="interrupted" if reason != "timeout" else "failed",
                          error=reason or "interrupted")
        else:
            result_path = directory / "evaluation/result.json"
            if not result_path.is_file():
                raise RuntimeError("Evaluator produced no result.json; see evaluator.log.")
            result = json.loads(result_path.read_text())
            value = result.get("objective", {}).get("value")
            if record["exit_code"] != 0 or result.get("status") not in ("completed", "completed_preliminary"):
                raise RuntimeError(result.get("error", f"Evaluator returned {record['exit_code']}"))
            if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
                raise RuntimeError("Successful evaluation requires a finite positive objective.")
            if (result.get("input") != expected_config
                    or json.loads(Path(spec["config"]).read_text()) != expected_config):
                raise RuntimeError("Evaluator input provenance mismatch.")
            if not all(result.get("cases", {}).get(mode, {}).get("logged_stopping_check_passed")
                       for mode in ("reference", "silicon")):
                raise RuntimeError("Both solver stopping checks must pass.")
            record.update(status="completed", objective=value, result_path=str(result_path),
                          evaluation_status=result["status"], optimization_ready=result.get("optimization_ready", False))
    except Exception as error:
        record.update(status="failed", error=str(error))
    finally:
        # Ensure cancellation does not leave an orphaned solver using the slot.
        remaining = list(group_members(os.getpgrp()))
        if remaining and record["status"] == "completed":
            record.update(status="failed", objective=None, error="Evaluator left live subprocesses behind.")
        if remaining:
            for pid in remaining:
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            if child is not None:
                child.wait()
        usage = resource.getrusage(resource.RUSAGE_CHILDREN)
        own_end = resource.getrusage(resource.RUSAGE_SELF)
        record.update(ended_at=time.time(), wall_seconds=time.monotonic() - started,
                      cpu_seconds=usage.ru_utime + usage.ru_stime + own_end.ru_utime + own_end.ru_stime
                                  - own_start.ru_utime - own_start.ru_stime,
                      max_rss_kib=usage.ru_maxrss)
        write_json(record_path, record)
    return 0 if record["status"] == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
