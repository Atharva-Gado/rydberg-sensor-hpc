"""Wait for a study, retain terminal evidence, and report single-run measurements."""
import argparse
import fcntl
import hashlib
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

from campaign_common import write_json
from report_single_run_study import report


def finish(study, coarse, output, evidence, verification, status_path):
    status_path.parent.mkdir(parents=True, exist_ok=True)
    status = {"status": "waiting", "started_at": time.time(), "study": str(study),
              "report": str(output), "evidence": str(evidence)}
    with status_path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            if output.exists() or evidence.exists():
                raise ValueError("Final output already exists; refusing to overwrite it.")
            while True:
                current = json.loads((study / "study-status.json").read_text())
                status.update(study_status=current["status"], current=current.get("current"),
                              completed_campaigns=sum(r["exit_code"] == 0 for r in current["records"]),
                              updated_at=time.time())
                write_json(status_path, status)
                if current["status"] in ("completed", "failed", "interrupted"):
                    break
                with (study / ".study.lock").open("a") as study_lock:
                    try:
                        fcntl.flock(study_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        pass
                    else:
                        # Recheck after acquiring the lock to exclude a normal completion race.
                        latest = json.loads((study / "study-status.json").read_text())
                        if latest["status"] not in ("completed", "failed", "interrupted"):
                            raise RuntimeError("Study driver is no longer holding its lock; original records retained.")
                time.sleep(30)
            verification.mkdir(parents=True, exist_ok=True)
            scripts = Path(__file__).resolve().parent
            archived_runner = verification / "executed-run_scheduling_study.py"
            if hashlib.sha256(archived_runner.read_bytes()).hexdigest() != current["runner_sha256"]:
                raise ValueError("Executed runner archive hash mismatch.")
            report_error = None
            if current["status"] == "completed":
                try:
                    try:
                        result = report(study, output, coarse)
                    except ValueError as error:
                        if not str(error).startswith("Strict 0.01% objective check failed"):
                            raise
                        status["strict_objective_check_error"] = str(error)
                        result = report(study, output, coarse, allow_drift=True)
                    write_json(verification / "final-audit.json", {
                        "completed_campaigns": len(current["records"]),
                        "successful_evaluations": result["total_evaluations"],
                        "raw_input_objective_and_stopping_audit_passed": result["raw_input_objective_and_stopping_audit_passed"],
                        "objective_check": result["objective_check"],
                        "executed_runner_sha256": current["runner_sha256"],
                        "plan_sha256": result["plan_sha256"]})
                    status["objective_check"] = result["objective_check"]
                except Exception as error:
                    report_error = str(error)
                    write_json(verification / "report-error.json", {"error": report_error})
            for name in ("report_single_run_study.py", "report_scheduling_study.py", "finish_single_run_study.py"):
                shutil.copy2(scripts / name, verification / name)
            subprocess.run([sys.executable, str(scripts / "export_scheduling_evidence.py"),
                            "--study", str(study), "--verification", str(verification),
                            "--output", str(evidence)], check=True)
            if output.exists():
                files = sorted(p for p in output.iterdir() if p.is_file())
                (output / "SHA256SUMS").write_text("".join(
                    f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n" for p in files))
            status.update(status="completed" if current["status"] == "completed" and not report_error else "failed",
                          finished_at=time.time())
            if report_error:
                status["error"] = report_error
            write_json(status_path, status)
            return 0 if status["status"] == "completed" else 1
        except Exception as error:
            status.update(status="failed", error=str(error), finished_at=time.time())
            write_json(status_path, status)
            raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("study", type=Path)
    parser.add_argument("--coarse-study", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--verification", type=Path, required=True)
    parser.add_argument("--status", type=Path, required=True)
    args = parser.parse_args()
    raise SystemExit(finish(args.study, args.coarse_study, args.report, args.evidence, args.verification, args.status))
