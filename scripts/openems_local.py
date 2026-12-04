"""Run one sensor baseline in the Mac Docker openEMS image.

The container executes the existing evaluator. This module does not choose
search points, retry a failed solve, or submit a Slurm job.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import secrets
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Protocol, TextIO, cast

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "optimization") not in sys.path:
    sys.path.insert(0, str(ROOT / "optimization"))

from adaptive.evaluator_bridge import (  # noqa: E402
    assess_single_result,
    frozen_input_differences,
    parse_evaluator_result,
)

DEFAULT_IMAGE = "rydberg-openems:arm64"
REFERENCE_TIMEOUT = 1800
SILICON_TIMEOUT = 7200
CASE_TIMEOUT = 9600
CPU_LIMIT = 2
MEMORY_LIMIT = "4g"
MINIMUM_FREE_BYTES = 4 * 1024**3
FINGERPRINTS = (
    "configs/slot_baseline.json",
    "scripts/build_slot.m",
    "scripts/compare_slot.m",
    "scripts/evaluate_slot.py",
    "scripts/execution_resources.py",
    "scripts/load_openems.m",
    "scripts/openems_local.py",
    "scripts/prepare_slot.py",
    "scripts/run_slot.py",
)
DIAGNOSTIC = r"""
import os, subprocess, sys
sys.path.insert(0, "/repo/scripts")
from execution_resources import cgroup_cpu_limit, validate_resources
print("DIAGNOSTIC_CONTAINER")
print("python", sys.version.split()[0])
affinity = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else None
print("affinity", affinity)
print("cgroup", cgroup_cpu_limit())
print("available", validate_resources("local", 2, cpu_budget=2))
try:
    validate_resources("local", 3, cpu_budget=2)
    print("budget_guard=accepted")
except ValueError as exc:
    print("budget_guard=rejected")
    print("budget_reason", exc)
pkg = subprocess.run(
    ["octave", "--no-gui", "--quiet", "--eval",
     "pkg load csxcad; pkg load openems; disp('packages-ok');"],
    check=False, capture_output=True, text=True,
)
sys.stdout.write(pkg.stdout)
print("package_exit", pkg.returncode)
df = subprocess.run(["df", "-B1", "/"], check=False, capture_output=True, text=True)
print("DF_BEGIN")
sys.stdout.write(df.stdout)
print("DF_END")
"""


class CommandError(RuntimeError):
    """The Docker engine or a preflight check rejected the request."""


def _identity_matches(
    record: Mapping[str, object],
    name: str,
    labels: Mapping[str, str],
) -> bool:
    recorded = record.get("Name")
    if recorded != f"/{name}":
        return False
    config = record.get("Config")
    if not isinstance(config, dict):
        return False
    observed = cast(dict[str, object], config).get("Labels")
    if not isinstance(observed, dict):
        return False
    label_map = cast(dict[str, object], observed)
    return all(label_map.get(key) == value for key, value in labels.items())


class AttachHandle(Protocol):
    def poll(self) -> int | None: ...

    def wait(self, timeout: float) -> int: ...

    def close(self) -> None: ...


class DockerOps(Protocol):
    def image(self, name: str) -> dict[str, object]: ...

    def diagnostic(self, image_id: str, repo: Path) -> tuple[int, str, str]: ...

    def create(self, argv: list[str]) -> str: ...

    def open_attach(
        self,
        container_id: str,
        stdout_path: Path,
        stderr_path: Path,
    ) -> AttachHandle: ...

    def inspect_container(self, container_id: str) -> dict[str, object]: ...

    def stop(self, container_id: str) -> str: ...

    def remove(self, container_id: str) -> str: ...

    def host_free(self, path: Path) -> int: ...


class _PopenHandle:
    def __init__(self, proc: subprocess.Popen[str], streams: list[TextIO]) -> None:
        self.proc = proc
        self.streams = streams

    def poll(self) -> int | None:
        return self.proc.poll()

    def wait(self, timeout: float) -> int:
        return self.proc.wait(timeout=timeout)

    def close(self) -> None:
        for stream in self.streams:
            stream.close()


class RealDocker:
    """Docker CLI adapter. Cleanup uses only a container id this process created."""

    executes_solver = True

    def image(self, name: str) -> dict[str, object]:
        result = self._run(["docker", "image", "inspect", name], timeout=30)
        payload = cast(list[object], json.loads(result.stdout))
        if not payload:
            raise CommandError(f"Docker returned no image record for {name}.")
        first = payload[0]
        if not isinstance(first, dict):
            raise CommandError(f"Docker returned an unexpected image record for {name}.")
        return cast(dict[str, object], first)

    def diagnostic(self, image_id: str, repo: Path) -> tuple[int, str, str]:
        name = f"rydberg-diag-{secrets.token_hex(4)}"
        argv = [
            "docker", "run", "--rm", "--name", name,
            "--label", "rydberg.role=diagnostic",
            "--cpus", "2", "--memory", "512m",
            "-v", f"{repo}:/repo:ro",
            "-e", "OMP_NUM_THREADS=2", "-e", "OPENBLAS_NUM_THREADS=1",
            image_id, "python3", "-c", DIAGNOSTIC,
        ]
        try:
            result = self._run(argv, timeout=180)
        except subprocess.TimeoutExpired:
            cleanup = self.stop(name)
            raise CommandError(
                f"Diagnostic container {name} timed out; cleanup is {cleanup}."
            ) from None
        return result.returncode, result.stdout, result.stderr

    def create(self, argv: list[str]) -> str:
        result = self._run(argv, timeout=60)
        container_id = result.stdout.strip()
        if result.returncode != 0 or not container_id:
            raise CommandError(result.stderr.strip() or "docker create returned no container id.")
        return container_id

    def open_attach(
        self,
        container_id: str,
        stdout_path: Path,
        stderr_path: Path,
    ) -> AttachHandle:
        stdout = stdout_path.open("w", encoding="utf-8")
        stderr = stderr_path.open("w", encoding="utf-8")
        proc = subprocess.Popen(
            ["docker", "start", "--attach", container_id],
            stdout=stdout,
            stderr=stderr,
            text=True,
        )
        return _PopenHandle(proc, [stdout, stderr])

    def inspect_container(self, container_id: str) -> dict[str, object]:
        result = self._run(["docker", "inspect", container_id], timeout=20)
        if result.returncode != 0:
            raise CommandError(result.stderr.strip() or "container inspect failed")
        payload = cast(list[object], json.loads(result.stdout))
        if not payload or not isinstance(payload[0], dict):
            raise CommandError(f"Docker returned no state for {container_id}.")
        record = cast(dict[str, object], payload[0])
        state = record.get("State")
        if not isinstance(state, dict):
            raise CommandError(f"Docker returned no State for {container_id}.")
        state_map = cast(dict[str, object], state)
        exit_code = state_map.get("ExitCode")
        started = state_map.get("StartedAt")
        finished = state_map.get("FinishedAt")
        return {
            "exit_code": exit_code if type(exit_code) is int else None,
            "finished_at": finished if isinstance(finished, str) else None,
            "running": state_map.get("Running") is True,
            "started_at": started if isinstance(started, str) else None,
            "status": state_map.get("Status") if isinstance(state_map.get("Status"), str) else None,
        }

    def start_container(self, container_id: str) -> None:
        result = self._run(["docker", "start", container_id], timeout=30)
        if result.returncode != 0:
            raise CommandError(result.stderr.strip() or "docker start failed")

    def container_logs(self, container_id: str) -> str:
        result = self._run(["docker", "logs", container_id], timeout=20)
        if result.returncode != 0:
            detail = result.stderr.strip() or result.stdout.strip()
            raise CommandError(detail or f"docker logs exited {result.returncode}")
        return result.stdout

    def engine_resources(self) -> dict[str, object]:
        result = self._run(
            ["docker", "info", "--format", "{{.NCPU}} {{.MemTotal}}"],
            timeout=15,
        )
        parts = result.stdout.split()
        cpus = int(parts[0]) if parts and parts[0].isdigit() else None
        memory = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else None
        return {"cpus": cpus, "memory_bytes": memory}

    def find_containers(
        self,
        name: str,
        labels: Mapping[str, str],
    ) -> list[dict[str, object]]:
        argv = ["docker", "ps", "-aq", "--filter", f"name={name}"]
        for key, value in labels.items():
            argv.extend(["--filter", f"label={key}={value}"])
        result = self._run(argv, timeout=20)
        found: list[dict[str, object]] = []
        for line in result.stdout.splitlines():
            container_id = line.strip()
            if not container_id:
                continue
            raw = self._run(["docker", "inspect", container_id], timeout=20)
            payload = cast(list[object], json.loads(raw.stdout))
            if not payload or not isinstance(payload[0], dict):
                continue
            record = cast(dict[str, object], payload[0])
            if not _identity_matches(record, name, labels):
                continue
            view = self.inspect_container(container_id)
            view["id"] = container_id
            view["name"] = name
            found.append(view)
        return found

    def stop(self, container_id: str) -> str:
        try:
            stopped = self._run(["docker", "stop", "-t", "8", container_id], timeout=20)
            if stopped.returncode == 0:
                return "stopped"
            killed = self._run(["docker", "kill", container_id], timeout=15)
            if killed.returncode == 0:
                return "killed"
        except (OSError, subprocess.TimeoutExpired, CommandError):
            return "unconfirmed"
        return "unconfirmed"

    def remove(self, container_id: str) -> str:
        try:
            removed = self._run(["docker", "rm", container_id], timeout=20)
        except (OSError, subprocess.TimeoutExpired, CommandError):
            return "unconfirmed"
        return "removed" if removed.returncode == 0 else "unconfirmed"

    def host_free(self, path: Path) -> int:
        return shutil.disk_usage(path).free

    def _run(self, argv: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
        try:
            result = subprocess.run(
                argv,
                check=False,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except FileNotFoundError as exc:
            raise CommandError("Docker engine is not available on PATH.") from exc
        if result.returncode != 0 and argv[1:3] == ["image", "inspect"]:
            raise CommandError(result.stderr.strip() or f"Image was not found: {argv[-1]}")
        if result.returncode != 0 and argv[1] not in {
            "stop", "kill", "rm", "run", "create", "logs",
        }:
            raise CommandError(result.stderr.strip() or f"{argv[1]} failed.")
        return result


def main(argv: list[str] | None = None, docker: DockerOps | None = None) -> int:
    parser = argparse.ArgumentParser(description="Mac Docker entry for one sensor evaluation.")
    sub = parser.add_subparsers(dest="command", required=True)
    doctor = sub.add_parser("doctor", help="Check Docker, the image, and local resource mode.")
    doctor.add_argument("--image", default=DEFAULT_IMAGE)
    smoke = sub.add_parser("smoke", help="Evaluate the existing sensor baseline once.")
    smoke.add_argument("--image", default=DEFAULT_IMAGE)
    smoke.add_argument("--baseline", type=Path, default=ROOT / "configs" / "slot_baseline.json")
    smoke.add_argument("--output", type=Path)
    smoke.add_argument("--dry-run", action="store_true")
    smoke.add_argument("--cpus", type=int, default=CPU_LIMIT)
    smoke.add_argument("--memory", default=MEMORY_LIMIT)
    smoke.add_argument("--reference-timeout", type=int, default=REFERENCE_TIMEOUT)
    smoke.add_argument("--silicon-timeout", type=int, default=SILICON_TIMEOUT)
    smoke.add_argument("--case-timeout", type=int, default=CASE_TIMEOUT)
    smoke.add_argument("--progress-seconds", type=float, default=60)
    review = sub.add_parser("review", help="Reread one finished run without changing it.")
    review.add_argument("--run", type=Path, required=True)
    review.add_argument("--dest", type=Path, required=True)
    sub.add_parser("readiness", help="List what a real preliminary search still needs.")
    args = parser.parse_args(argv)
    client = docker if docker is not None else RealDocker()
    try:
        if args.command == "doctor":
            return run_doctor(client, args.image)
        if args.command == "review":
            return write_readonly_review(Path(args.run), Path(args.dest))
        if args.command == "readiness":
            print(json.dumps(readiness_report(), indent=2, sort_keys=True))
            return 0
        return run_smoke(client, args)
    except CommandError as exc:
        print(f"openems-local: {exc}", file=sys.stderr)
        return 2


def run_doctor(docker: DockerOps, image: str) -> int:
    record = inspect_image(docker, image)
    code, stdout, stderr = docker.diagnostic(str(record["image_id"]), ROOT)
    parsed = parse_diagnostic(stdout)
    host_free = docker.host_free(ROOT)
    report = {
        "architecture": record["architecture"],
        "diagnostic_container": True,
        "docker_free_bytes": parsed.get("docker_free_bytes"),
        "host_free_bytes": host_free,
        "image_id": record["image_id"],
        "local_mode": True,
        "os": record["os"],
        "solver_started": False,
        "diagnostic": parsed,
        "diagnostic_exit": code,
    }
    print(json.dumps(report, indent=2, sort_keys=True))
    if stderr.strip():
        print(stderr, file=sys.stderr)
    problems = diagnostic_problems(parsed, host_free, code)
    if problems:
        print("openems-local: " + "; ".join(problems), file=sys.stderr)
        return 2
    print("doctor: diagnostic container only; solver was not started.")
    return 0


def run_smoke(docker: DockerOps, args: argparse.Namespace) -> int:
    baseline = Path(args.baseline).resolve()
    config = load_baseline(baseline)
    report_baseline(config, baseline)
    if min(args.cpus, args.reference_timeout, args.silicon_timeout, args.case_timeout) < 1:
        raise CommandError("CPUs and timeouts must be positive.")
    if args.case_timeout < args.reference_timeout + args.silicon_timeout:
        raise CommandError("Case timeout must cover the reference and silicon limits.")
    numerics = config.get("numerics")
    if not isinstance(numerics, dict):
        raise CommandError("Baseline numerics are missing.")
    raw_threads = cast(dict[str, object], numerics).get("threads")
    if type(raw_threads) is not int or raw_threads < 1:
        raise CommandError("Baseline threads must be a positive integer.")
    threads = raw_threads
    if threads > args.cpus:
        raise CommandError(
            f"Baseline asks for {threads} threads but the container budget is {args.cpus}."
        )
    run_id = time.strftime("%Y%m%dT%H%M%S") + "-" + secrets.token_hex(3)
    output = Path(args.output).resolve() if args.output else ROOT / "runs" / "mac-openems" / run_id
    if output.exists():
        raise CommandError(f"Output already exists: {output}")
    record = inspect_image(docker, args.image)
    plan = {
        "baseline": str(baseline),
        "case_timeout_seconds": args.case_timeout,
        "cpus": args.cpus,
        "image": args.image,
        "image_id": record["image_id"],
        "memory": args.memory,
        "output": str(output),
        "rail_width_mm": cast(dict[str, object], config["geometry"])["rail_width_mm"],
        "reference_timeout_seconds": args.reference_timeout,
        "silicon_timeout_seconds": args.silicon_timeout,
        "slot_gap_mm": cast(dict[str, object], config["geometry"])["slot_gap_mm"],
        "threads": threads,
    }
    print(json.dumps({"dry_run": bool(args.dry_run), "plan": plan}, indent=2, sort_keys=True))
    if args.dry_run:
        print("dry-run: no run directory, container, or solver was started.")
        return 0
    host_free = docker.host_free(output.parent if output.parent.exists() else ROOT)
    if host_free < MINIMUM_FREE_BYTES:
        raise CommandError(f"Host free space is {host_free} bytes, below {MINIMUM_FREE_BYTES}.")
    code, stdout, stderr = docker.diagnostic(str(record["image_id"]), ROOT)
    parsed = parse_diagnostic(stdout)
    problems = diagnostic_problems(parsed, host_free, code)
    if problems:
        raise CommandError("; ".join(problems))
    if stderr.strip():
        print(stderr, file=sys.stderr)
    output.mkdir(parents=True)
    frozen = output / "input.json"
    shutil.copyfile(baseline, frozen)
    launch: dict[str, object] = {
        "cleanup": None,
        "container_id": None,
        "image_id": record["image_id"],
        "image_tag": args.image,
        "plan": plan,
        "source": source_record(),
        "started_at": time.time(),
        "status": "creating",
    }
    write_json(output / "launch.json", launch)
    argv = create_argv(
        output,
        str(record["image_id"]),
        run_id,
        cpus=args.cpus,
        memory=str(args.memory),
        reference_timeout=args.reference_timeout,
        silicon_timeout=args.silicon_timeout,
        cpu_budget=args.cpus,
    )
    try:
        container_id = docker.create(argv)
    except CommandError as exc:
        launch["status"] = "create_failed"
        launch["error"] = str(exc)
        write_json(output / "launch.json", launch)
        raise
    launch["container_id"] = container_id
    launch["status"] = "running"
    write_json(output / "launch.json", launch)
    deadline = time.monotonic() + float(args.case_timeout)
    outcome = follow(
        docker,
        container_id,
        output / "stdout.log",
        output / "stderr.log",
        deadline,
        float(args.progress_seconds),
    )
    launch.update(outcome)
    launch["ended_at"] = time.time()
    if outcome["signal"]:
        launch["status"] = "cancelled"
        write_json(output / "launch.json", launch)
        print(f"cancelled: cleanup is {outcome['cleanup']}.", file=sys.stderr)
        return 130
    if outcome["cleanup"] != "terminal":
        launch["status"] = "cleanup_unconfirmed"
        write_json(output / "launch.json", launch)
        print("cleanup is unconfirmed; the owned container was not removed.", file=sys.stderr)
        return 1
    if outcome["error"] or outcome["contradiction"] or outcome["deadline"]:
        launch["status"] = "failed"
        write_json(output / "launch.json", launch)
        return 124 if outcome["deadline"] else 1
    result_path = output / "evaluation" / "result.json"
    try:
        expected = json.loads(frozen.read_text(encoding="utf-8"))
        bridge = assess_single_result(
            result_path if result_path.is_file() else None,
            expected,
            threads,
            single_request(run_id, expected),
            attempt_id=container_id,
            data_origin="mac-docker",
            evaluation_dir=output / "evaluation" if result_path.is_file() else None,
        )
        comparison = compare_archived(expected, result_path)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        launch["status"] = "failed"
        launch["error"] = str(exc)
        write_json(output / "launch.json", launch)
        return 1
    bridge_keys = ("accepted", "eligible", "parsed", "reason", "trained")
    launch["bridge"] = {key: bridge[key] for key in bridge_keys}
    launch["comparison"] = comparison
    container_exit = outcome["container_exit"]
    launch["status"] = (
        "completed" if container_exit == 0 and bridge["eligible"] is True else "failed"
    )
    write_json(output / "launch.json", launch)
    write_json(output / "bridge.json", public_bridge(bridge, comparison))
    print(json.dumps(public_bridge(bridge, comparison), indent=2, sort_keys=True))
    return 0 if launch["status"] == "completed" else 1


def create_argv(
    output: Path,
    image_id: str,
    run_id: str,
    *,
    cpus: int,
    memory: str,
    reference_timeout: int,
    silicon_timeout: int,
    cpu_budget: int,
) -> list[str]:
    return [
        "docker", "create",
        "--name", f"rydberg-sensor-{run_id}",
        "--label", f"rydberg.run_id={run_id}",
        "--cpus", str(cpus),
        "--memory", memory,
        "-v", f"{ROOT}:/repo:ro",
        "-v", f"{output}:/out",
        "-w", "/out",
        "-e", "OMP_NUM_THREADS=2",
        "-e", "OPENBLAS_NUM_THREADS=1",
        image_id,
        "python3", "/repo/scripts/evaluate_slot.py",
        "/out/input.json", "/out/evaluation",
        "--execution-mode", "local",
        "--reference-timeout", str(reference_timeout),
        "--silicon-timeout", str(silicon_timeout),
        "--cpu-budget", str(cpu_budget),
    ]


_INSPECT_FAILURES = (CommandError, OSError, json.JSONDecodeError, subprocess.TimeoutExpired)


def _unconfirmed(reason: str, **extra: object) -> dict[str, object]:
    """An inspect timeout or connection failure is not an exit and is not removable."""
    payload: dict[str, object] = {
        "cleanup": "unconfirmed",
        "container_exit": None,
        "container_removed": None,
        "container_status": None,
        "daemon_reachable": False,
        "error": reason,
    }
    payload.update(extra)
    return payload


def settle_container(docker: DockerOps, container_id: str) -> dict[str, object]:
    """Stop and remove only this container after the daemon confirms it is terminal."""
    try:
        view = docker.inspect_container(container_id)
    except _INSPECT_FAILURES as exc:
        return _unconfirmed(f"container inspect failed: {exc}")
    if view.get("running") is True:
        stopped = docker.stop(container_id)
        if stopped == "unconfirmed":
            return _unconfirmed(
                "container stop was not confirmed",
                container_status=view.get("status"),
                daemon_reachable=True,
                stop=stopped,
            )
        try:
            view = docker.inspect_container(container_id)
        except _INSPECT_FAILURES as exc:
            return _unconfirmed(
                f"container inspect failed after stop: {exc}",
                stop=stopped,
            )
    if view.get("running") is True:
        return _unconfirmed(
            "container was still running after stop",
            container_status=view.get("status"),
            daemon_reachable=True,
        )
    removed = docker.remove(container_id)
    return {
        "cleanup": "terminal" if removed == "removed" else "terminal_remove_unconfirmed",
        "container_exit": view.get("exit_code"),
        "container_removed": removed,
        "container_status": view.get("status"),
        "daemon_reachable": True,
    }


def follow(
    docker: DockerOps,
    container_id: str,
    stdout_path: Path,
    stderr_path: Path,
    deadline: float,
    interval: float,
) -> dict[str, object]:
    handle: AttachHandle | None = None
    client_exit: int | None = None
    error: str | None = None
    signal_name: str | None = None
    deadline_hit = False
    previous_int = signal.getsignal(signal.SIGINT)
    previous_term = signal.getsignal(signal.SIGTERM)

    def _handler(signum: int, frame: object) -> None:
        nonlocal signal_name
        del frame
        if signal_name is None:
            signal_name = "SIGINT" if signum == signal.SIGINT else "SIGTERM"
        raise KeyboardInterrupt

    close_error: str | None = None
    try:
        handle = docker.open_attach(container_id, stdout_path, stderr_path)
    except OSError as exc:
        error = str(exc)
    else:
        signal.signal(signal.SIGINT, _handler)
        signal.signal(signal.SIGTERM, _handler)
        try:
            next_note = time.monotonic()
            while signal_name is None and error is None:
                try:
                    state = handle.poll()
                    now = time.monotonic()
                    if state is not None:
                        client_exit = state
                        break
                    if now >= deadline:
                        deadline_hit = True
                        break
                    if now >= next_note:
                        print(progress_line(stdout_path, now), flush=True)
                        next_note = now + interval
                    handle.wait(min(0.5, max(0.05, next_note - now)))
                except subprocess.TimeoutExpired:
                    continue
                except OSError as exc:
                    error = str(exc)
                    break
        except KeyboardInterrupt:
            pass
        finally:
            signal.signal(signal.SIGINT, previous_int)
            signal.signal(signal.SIGTERM, previous_term)
            try:
                handle.close()
            except OSError as exc:
                close_error = str(exc)
    if close_error and error:
        error = f"{error}; close: {close_error}"
    elif close_error:
        error = close_error
    settled = settle_container(docker, container_id)
    container_exit = settled.get("container_exit")
    contradiction = (
        isinstance(client_exit, int)
        and isinstance(container_exit, int)
        and client_exit != container_exit
    )
    settlement_error = settled.get("error")
    cleanup_error = settlement_error if isinstance(settlement_error, str) else None
    if error is None:
        error = cleanup_error
        cleanup_error = None
    return {
        "cleanup": settled["cleanup"],
        "cleanup_error": cleanup_error,
        "client_exit": client_exit,
        "container_exit": container_exit,
        "container_removed": settled.get("container_removed"),
        "container_status": settled.get("container_status"),
        "contradiction": contradiction,
        "daemon_reachable": settled.get("daemon_reachable"),
        "deadline": deadline_hit,
        "error": error,
        "signal": signal_name,
    }


def progress_line(stdout_path: Path, now: float) -> str:
    stage = "starting"
    if stdout_path.is_file():
        lines = stdout_path.read_text(encoding="utf-8", errors="replace").splitlines()
        for line in reversed(lines):
            if line.startswith("Running:") or line.startswith("Case:"):
                stage = line.strip()
                break
    return f"still running: {stage}; monotonic={now:.0f}"


def inspect_image(docker: DockerOps, image: str) -> dict[str, str]:
    try:
        raw = docker.image(image)
    except FileNotFoundError as exc:
        raise CommandError("Docker engine is not available on PATH.") from exc
    except json.JSONDecodeError as exc:
        raise CommandError(f"Docker image inspect for {image} was not JSON.") from exc
    image_id = raw.get("Id")
    architecture = raw.get("Architecture")
    operating_system = raw.get("Os")
    if not isinstance(image_id, str) or not image_id:
        raise CommandError(f"Image {image} has no id.")
    if not isinstance(architecture, str) or not isinstance(operating_system, str):
        raise CommandError(f"Image {image} has no architecture record.")
    if architecture != "arm64" or operating_system != "linux":
        raise CommandError(
            f"Image {image} is {operating_system}/{architecture}; this smoke requires linux/arm64."
        )
    found: dict[str, str] = {
        "architecture": architecture,
        "image_id": image_id,
        "os": operating_system,
    }
    return found


def load_baseline(path: Path) -> dict[str, object]:
    if not path.is_file():
        raise CommandError(f"Baseline is missing: {path}")
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise CommandError("Baseline must be a JSON object.")
    return cast(dict[str, object], raw)


def report_baseline(config: Mapping[str, object], path: Path) -> None:
    geometry = cast(dict[str, object], config.get("geometry") or {})
    numerics = cast(dict[str, object], config.get("numerics") or {})
    expected = {
        "numerics.threads": 2,
        "geometry.rail_width_mm": 2.0,
        "geometry.slot_gap_mm": 0.5,
    }
    actual = {
        "numerics.threads": numerics.get("threads"),
        "geometry.rail_width_mm": geometry.get("rail_width_mm"),
        "geometry.slot_gap_mm": geometry.get("slot_gap_mm"),
    }
    print(f"baseline: {path}")
    for key, value in actual.items():
        if value != expected[key]:
            print(
                f"baseline difference: {key} is {value}, "
                f"the known sensor baseline used {expected[key]}."
            )


def source_record() -> dict[str, object]:
    head = _git(["rev-parse", "HEAD"])
    merge_head = _git(["rev-parse", "-q", "--verify", "MERGE_HEAD"])
    dirty = bool(_git(["status", "--porcelain"]).strip())
    fingerprints = {
        name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
        for name in FINGERPRINTS
        if (ROOT / name).is_file()
    }
    return {
        "dirty": dirty,
        "fingerprints": fingerprints,
        "head": head.strip(),
        "merge_head": merge_head.strip() or None,
    }


def parse_diagnostic(stdout: str) -> dict[str, object]:
    values: dict[str, object] = {"raw_ok": "DIAGNOSTIC_CONTAINER" in stdout}
    for line in stdout.splitlines():
        if line.startswith("python "):
            values["python"] = line.split(" ", 1)[1]
        elif line.startswith("affinity "):
            values["affinity"] = _maybe_int(line.split(" ", 1)[1])
        elif line.startswith("cgroup "):
            values["cgroup"] = _maybe_int(line.split(" ", 1)[1])
        elif line.startswith("available "):
            values["available"] = _maybe_int(line.split(" ", 1)[1])
        elif line.startswith("budget_guard="):
            values["budget_guard"] = line.split("=", 1)[1]
        elif line.startswith("package_exit "):
            values["package_exit"] = _maybe_int(line.split(" ", 1)[1])
        elif "packages-ok" in line:
            values["packages_ok"] = True
    if "DF_BEGIN" in stdout and "DF_END" in stdout:
        block = stdout.split("DF_BEGIN", 1)[1].split("DF_END", 1)[0]
        values["docker_free_bytes"] = _df_available(block)
    return values


def diagnostic_problems(
    parsed: Mapping[str, object],
    host_free: int,
    exit_code: int,
) -> list[str]:
    problems: list[str] = []
    if exit_code != 0 or parsed.get("raw_ok") is not True:
        problems.append("diagnostic container did not complete")
    if parsed.get("cgroup") != CPU_LIMIT:
        problems.append(f"cgroup quota is {parsed.get('cgroup')}, expected {CPU_LIMIT}")
    if parsed.get("budget_guard") != "rejected":
        problems.append("three threads were not rejected inside the 2 CPU budget")
    if parsed.get("packages_ok") is not True or parsed.get("package_exit") != 0:
        problems.append("Octave openEMS packages did not load")
    docker_free = parsed.get("docker_free_bytes")
    if not isinstance(docker_free, int) or docker_free < MINIMUM_FREE_BYTES:
        problems.append(f"Docker free space is {docker_free}, below {MINIMUM_FREE_BYTES}")
    if host_free < MINIMUM_FREE_BYTES:
        problems.append(f"Host free space is {host_free}, below {MINIMUM_FREE_BYTES}")
    return problems


def single_request(run_id: str, frozen: Mapping[str, object]) -> dict[str, object]:
    from adaptive.serialize import sha256_json

    digest = sha256_json(dict(frozen))
    geometry = cast(dict[str, object], frozen.get("geometry") or {})
    return {
        "campaign_id": f"mac-smoke-{run_id}",
        "candidate_id": f"baseline-{run_id}",
        "config_digest": digest,
        "input_digest": digest,
        "objective_definition": (
            "Maximize mean_field_enhancement. Accepted scores are exploratory "
            "and are not physically validated."
        ),
        "objective_name": "mean_field_enhancement",
        "parameters": {"rail_width_mm": geometry.get("rail_width_mm")},
        "request_id": f"mac-{run_id}",
    }


def compare_archived(frozen: Mapping[str, object], result_path: Path) -> dict[str, object]:
    """Record a numeric difference only for a parser-accepted result with the same input.

    Archived and current inputs are both compared with the frozen input. A schema,
    status, or score rejection never becomes a reproduction difference.
    """
    empty: dict[str, object] = {
        "archived_objective": None,
        "comparable": False,
        "current_objective": None,
        "difference": None,
        "differences": [],
        "no_approved_tolerance": True,
        "relative_difference": None,
    }
    archived_path = ROOT / "examples" / "evaluator_baseline_result.json"
    if not archived_path.is_file() or not result_path.is_file():
        empty["reason"] = "archived example or this result is missing"
        return empty
    try:
        archived = json.loads(archived_path.read_text(encoding="utf-8"))
        current = json.loads(result_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        empty["reason"] = f"result JSON is not readable: {exc}"
        return empty
    if not isinstance(archived, dict) or not isinstance(current, dict):
        empty["reason"] = "result JSON is not an object"
        return empty
    archived_map = cast(dict[str, object], archived)
    current_map = cast(dict[str, object], current)
    archived_input = archived_map.get("input")
    if not isinstance(archived_input, dict):
        empty["reason"] = "archived input is missing"
        return empty
    archived_paths = frozen_input_differences(cast(dict[str, object], archived_input), frozen)
    current_input = current_map.get("input")
    current_paths: list[str] = []
    if isinstance(current_input, dict):
        current_paths = frozen_input_differences(cast(dict[str, object], current_input), frozen)
    differences: list[dict[str, str]] = [
        {"path": path, "source": "archived"} for path in archived_paths
    ]
    differences.extend({"path": path, "source": "current"} for path in current_paths)
    numerics = frozen.get("numerics")
    raw_threads = (
        cast(dict[str, object], numerics).get("threads") if isinstance(numerics, dict) else None
    )
    if type(raw_threads) is not int or raw_threads < 1:
        empty["differences"] = differences
        empty["reason"] = "frozen threads are not a positive integer"
        return empty
    parsed = parse_evaluator_result(result_path, frozen, raw_threads)
    archived_value = _objective(archived_map)
    if parsed.get("kind") != "success":
        empty["archived_objective"] = archived_value
        empty["differences"] = differences
        reason = parsed.get("reason") or parsed.get("code") or "current result was rejected"
        empty["reason"] = str(reason)
        return empty
    if differences:
        source = "archived input and current result input differ from the frozen input"
        if archived_paths and not current_paths:
            source = "archived input differs from the frozen input"
        elif current_paths and not archived_paths:
            source = "current result input differs from the frozen input"
        empty["archived_objective"] = archived_value
        empty["differences"] = differences
        empty["reason"] = source
        return empty
    current_value = parsed.get("objective_value")
    if (
        not isinstance(archived_value, float)
        or archived_value == 0.0
        or not isinstance(current_value, float)
    ):
        empty["archived_objective"] = archived_value
        empty["reason"] = "archived or current objective is not a finite nonzero number"
        return empty
    difference = current_value - archived_value
    return {
        "archived_objective": archived_value,
        "comparable": True,
        "current_objective": current_value,
        "difference": difference,
        "differences": [],
        "no_approved_tolerance": True,
        "reason": "full frozen input matches",
        "relative_difference": difference / archived_value,
    }


def write_readonly_review(run_dir: Path, dest: Path) -> int:
    """Write a new report. The source run's launch, bridge, and results stay untouched."""
    run_dir = run_dir.resolve()
    dest = dest.resolve()
    if not (run_dir / "launch.json").is_file():
        raise CommandError(f"Run directory has no launch.json: {run_dir}")
    if dest == run_dir or run_dir in dest.parents or dest in run_dir.parents:
        raise CommandError("Review destination must be outside the source run.")
    if dest.exists():
        raise CommandError(f"Review destination already exists: {dest}")
    before = {
        name: hashlib.sha256((run_dir / name).read_bytes()).hexdigest()
        for name in ("launch.json", "bridge.json", "evaluation/result.json")
        if (run_dir / name).is_file()
    }
    frozen_path = run_dir / "input.json"
    result_path = run_dir / "evaluation" / "result.json"
    frozen = json.loads(frozen_path.read_text(encoding="utf-8"))
    if not isinstance(frozen, dict):
        raise CommandError("Frozen input is not an object.")
    frozen_map = cast(dict[str, object], frozen)
    threads = cast(dict[str, object], frozen_map["numerics"]).get("threads")
    if type(threads) is not int:
        raise CommandError("Frozen threads are not an integer.")
    bridge = assess_single_result(
        result_path if result_path.is_file() else None,
        frozen_map,
        threads,
        single_request(run_dir.name, frozen_map),
        attempt_id="readonly-review",
        data_origin="mac-docker-review",
        evaluation_dir=run_dir / "evaluation" if result_path.is_file() else None,
    )
    comparison = compare_archived(frozen_map, result_path)
    dest.mkdir(parents=True)
    report = {
        "accepted": bridge["accepted"],
        "comparison": comparison,
        "eligible": bridge["eligible"],
        "mesh_note": (
            "224 x 104 x 76 = 1770496 counts the cells between grid lines. "
            "225 x 105 x 77 = 1819125 counts the grid points used by this solver log. "
            "Those are two descriptions of the same mesh, not two geometries."
        ),
        "parsed": bridge["parsed"],
        "physically_validated": False,
        "reason": bridge["reason"],
        "source_run": str(run_dir),
        "source_sha256_before": before,
        "trained": bridge["trained"],
    }
    write_json(dest / "report.json", report)
    after = {
        name: hashlib.sha256((run_dir / name).read_bytes()).hexdigest()
        for name in before
    }
    if after != before:
        raise CommandError("Readonly review changed the source run.")
    print(json.dumps({"dest": str(dest), "eligible": bridge["eligible"]}, indent=2))
    return 0


def readiness_report() -> dict[str, object]:
    return {
        "draft_config": "configs/adaptive/mac_preliminary_draft.json",
        "missing": [
            "Nick: approved parameter names, units, bounds, and which values stay fixed",
            "Team: confirmation that the objective remains maximize mean_field_enhancement",
            "Team: explicit preliminary opt-in; the finished baseline is not a pending request",
            "Execution: one executor for the Docker evaluator; Mac affinity scheduling is separate",
        ],
        "physically_validated": 0,
        "search_started": False,
    }


def public_bridge(
    bridge: Mapping[str, object],
    comparison: Mapping[str, object],
) -> dict[str, object]:
    return {
        "accepted": bridge["accepted"],
        "comparison": comparison,
        "eligible": bridge["eligible"],
        "parsed": bridge["parsed"],
        "physically_validated": False,
        "reason": bridge["reason"],
        "trained": bridge["trained"],
    }


def write_json(path: Path, payload: Mapping[str, object]) -> None:
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _git(argv: list[str]) -> str:
    try:
        result = subprocess.run(
            ["git", *argv],
            cwd=ROOT,
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return result.stdout if result.returncode == 0 else ""


def _maybe_int(value: str) -> int | None:
    try:
        return int(value.strip())
    except ValueError:
        return None


def _df_available(text: str) -> int | None:
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 4 and parts[0] != "Filesystem":
            try:
                return int(parts[3])
            except ValueError:
                continue
    return None


def _objective(document: Mapping[str, object]) -> float | None:
    objective = document.get("objective")
    if not isinstance(objective, dict):
        return None
    value = cast(dict[str, object], objective).get("value")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


if __name__ == "__main__":
    raise SystemExit(main())
