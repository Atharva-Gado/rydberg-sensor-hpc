"""Run matched serial/batch/dynamic campaigns sequentially on the same host."""
import argparse
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from campaign_common import write_json


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--threads", type=int, default=2)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--cpu-budget", type=int, default=4)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--after-campaign", type=Path,
                        help="Wait for a successful pilot campaign before consuming benchmark resources.")
    args = parser.parse_args()
    if args.output.exists() and not args.resume:
        parser.error("Output exists; select a fresh output or --resume.")
    args.output.mkdir(parents=True, exist_ok=True)
    root = Path(__file__).resolve().parents[1]
    records = []
    active = None
    interrupted = False
    def stop(signum, frame):
        nonlocal interrupted
        interrupted = True
        if active is not None and active.poll() is None:
            active.send_signal(signum)
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    if args.after_campaign:
        write_json(args.output / "benchmark-status.json", {
            "status": "waiting_for_pilot", "pilot": str(args.after_campaign.resolve())})
        while not interrupted:
            pilot = json.loads((args.after_campaign / "state.json").read_text())
            if pilot["status"] == "completed":
                break
            if pilot["status"] not in ("pending", "running"):
                write_json(args.output / "benchmark-status.json", {
                    "status": "failed", "error": f"Pilot ended with {pilot['status']}"})
                return 1
            time.sleep(5)
    for strategy in ("serial", "batch", "dynamic"):
        if interrupted:
            write_json(args.output / "benchmark-status.json", {"status": "interrupted", "campaigns": records})
            return 130
        target = args.output / strategy
        command = [sys.executable, str(root / "run_campaign.py"), str(args.cases.resolve()),
                   "--output", str(target.resolve()), "--strategy", strategy,
                   "--threads", str(args.threads), "--workers", str(args.workers),
                   "--cpu-budget", str(args.cpu_budget)]
        if target.exists():
            if not args.resume:
                raise RuntimeError(f"Campaign already exists: {target}")
            command.append("--resume")
        entry = {"strategy": strategy, "started_at": time.time(), "load_before": os.getloadavg(),
                 "command": command}
        write_json(args.output / "benchmark-status.json", {"status": "running", "strategy": strategy, "completed": records})
        with (args.output / f"{strategy}.log").open("a") as log:
            active = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT)
            returncode = active.wait()
        entry.update(ended_at=time.time(), exit_code=returncode, load_after=os.getloadavg())
        records.append(entry)
        if returncode != 0:
            write_json(args.output / "benchmark-status.json", {"status": "interrupted" if returncode == 130 else "failed", "campaigns": records})
            return returncode
    write_json(args.output / "benchmark-status.json", {"status": "completed", "campaigns": records})
    print(json.dumps(records, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
