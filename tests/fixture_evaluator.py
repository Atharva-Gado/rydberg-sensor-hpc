"""Synthetic evaluator for scheduler correctness tests, never performance claims."""
import argparse
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("config")
parser.add_argument("output_dir")
parser.add_argument("--execution-mode")
parser.add_argument("--reference-timeout")
parser.add_argument("--silicon-timeout")
args = parser.parse_args()
cfg = json.loads(Path(args.config).read_text())
out = Path(args.output_dir)
out.mkdir(exist_ok=False)
child = None
if cfg.get("spawn_child"):
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    (out / "child_pid").write_text(str(child.pid))
if cfg.get("ignore_term"):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
time.sleep(cfg.get("delay", 0.1))
if child is not None:
    child.terminate()
    child.wait()
if cfg.get("missing_result"):
    raise SystemExit(1)
fail = cfg.get("fail", False)
if cfg.get("fail_first"):
    marker = out.parent.parent / "failed-once"
    fail = not marker.exists()
    marker.touch()
value = None if fail else cfg.get("value", 3.0)
result = {"status": "failed" if fail else "completed_preliminary", "input": cfg,
          "objective": {"value": value}, "optimization_ready": False,
          "cases": {mode: {"logged_stopping_check_passed": True} for mode in ("reference", "silicon")}}
if fail:
    result["error"] = "Intentional fixture failure"
(out / "result.json").write_text(json.dumps(result))
raise SystemExit(1 if fail else 0)
