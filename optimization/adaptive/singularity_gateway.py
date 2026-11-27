"""Singularity process transport for the existing external-attempt gateway.

No search, scheduling, result parsing or journal logic lives in this transport.
Unknown process ownership is an error, never evidence that a slot is available.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import cast

from adaptive.docker_gateway import DockerGateway, DockerPaused
from adaptive.singularity_worker import boot_id
from adaptive.state import memory_bytes


def read_object(path: Path) -> dict[str, object]:
    value: object = json.loads(path.read_text())
    if not isinstance(value, dict):
        raise ValueError(f"not an object: {path}")
    return cast(dict[str, object], value)


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def frozen_sif_problem(identity: Mapping[str, object]) -> str | None:
    profile = cast(Mapping[str, object], identity["singularity_profile"])
    path = Path(str(profile["sif"]))
    expected = profile["sif_sha256"]
    if identity.get("image_id") != f"sha256:{expected}":
        return "frozen SIF profile does not match execution image identity"
    try:
        actual = digest(path)
    except FileNotFoundError:
        return f"frozen SIF is missing: {path}"
    except OSError as exc:
        return f"frozen SIF is not readable: {path}: {exc}"
    if actual != expected:
        return f"frozen SIF digest changed: {path}"
    return None


def save(path: Path, value: Mapping[str, object]) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(dict(value), indent=2) + "\n")
    tmp.replace(path)


def profile_config(document: Mapping[str, object], path: Path) -> dict[str, object]:
    profile = read_object(path)
    if not re.fullmatch(r"[0-9a-f]{64}", str(profile.get("sif_sha256", ""))):
        raise ValueError("profile requires a complete lowercase sif_sha256")
    sif = Path(str(profile.get("sif", "")))
    if not sif.is_absolute():
        raise ValueError("profile sif must be an absolute path")
    result = json.loads(json.dumps(dict(document)))
    result["environment_profile"]["singularity"] = profile
    result["environment_profile"].pop("docker_image", None)
    return cast(dict[str, object], result)


def allocation(profile: Mapping[str, object], resources: Mapping[str, object]) -> list[int]:
    if sys.platform != "linux" or not os.environ.get("SLURM_JOB_ID"):
        raise ValueError("Singularity requires a Linux Slurm allocation; login nodes are refused")
    if os.environ.get("SLURM_JOB_NUM_NODES", "1") != "1":
        raise ValueError("only a single-node allocation is supported")
    node = os.environ.get("SLURMD_NODENAME")
    if node not in {socket.gethostname(), socket.gethostname().split(".")[0]}:
        raise ValueError("not on the allocated compute node; use srun inside the allocation")
    affinity = sorted(os.sched_getaffinity(0))
    workers, threads = int(str(resources["workers"])), int(str(resources["threads_per_evaluation"]))
    reserve = int(str(profile.get("controller_cpus", 1)))
    reserve_memory = int(str(profile.get("controller_memory_mib", 2048)))
    if reserve < 1 or reserve_memory < 1:
        raise ValueError("positive controller CPU/memory reserve is required")
    needed = workers * threads
    if needed > int(str(resources["cpu_budget"])):
        raise ValueError("workers exceed CPU budget")
    if needed + reserve > min(len(affinity), int(os.environ.get("SLURM_CPUS_PER_TASK", "0"))):
        raise ValueError("allocation/affinity cannot fit workers plus controller reserve")
    if "SLURM_MEM_PER_NODE" in os.environ:
        available = int(os.environ["SLURM_MEM_PER_NODE"]) * 1024**2
    elif "SLURM_MEM_PER_CPU" in os.environ:
        available = (
            int(os.environ["SLURM_MEM_PER_CPU"])
            * 1024**2
            * int(os.environ.get("SLURM_CPUS_PER_TASK", "0"))
        )
    else:
        raise ValueError("Slurm allocation memory is unknown")
    budget = memory_bytes(str(resources["memory_budget"]))
    if workers * memory_bytes(str(resources["memory"])) > budget:
        raise ValueError("workers exceed memory budget")
    if budget + reserve_memory * 1024**2 > available:
        raise ValueError("allocation memory cannot fit worker budget plus controller reserve")
    return affinity[reserve : reserve + needed]


def preflight(document: Mapping[str, object], *, inspect: bool) -> dict[str, object]:
    from adaptive.scheduler_loop import real_evaluator_gaps
    from adaptive.trial_report import preview_trial

    resources = cast(dict[str, object], document["resources"])
    environment = cast(dict[str, object], document["environment_profile"])
    profile = cast(dict[str, object], environment["singularity"])
    gaps = real_evaluator_gaps(document)
    if gaps:
        raise ValueError("; ".join(gaps))
    image = Path(str(profile["sif"]))
    local = image.is_file()
    if local and digest(image) != profile["sif_sha256"]:
        raise ValueError("SIF digest mismatch")
    limitations = list(gaps)
    if not local:
        limitations.append("SIF not present locally; expected digest has NOT been locally verified")
    try:
        cpus = allocation(profile, resources)
    except ValueError as exc:
        cpus = []
        limitations.append(str(exc))
    executable = str(profile.get("executable", "singularity"))
    if shutil.which(executable) is None:
        limitations.append("Singularity executable is unavailable")
    if shutil.which("taskset") is None:
        limitations.append("taskset is unavailable")
    if inspect and not limitations:
        subprocess.run([executable, "--version"], check=True, capture_output=True, timeout=10)
    trial_document = json.loads(json.dumps(dict(document)))
    # preview_trial shares domain/pool/input validation; its Docker image field is irrelevant here.
    trial = preview_trial(trial_document)
    trial.pop("image_id", None)
    return {
        "backend": "singularity",
        "execution_ready": not limitations,
        "limitations": limitations,
        "sif": str(image),
        "sif_sha256": profile["sif_sha256"],
        "sif_locally_verified": local,
        "worker_cpus": cpus,
        "trial": trial,
        "solver_ran": False,
        "physically_validated": False,
    }


class SingularityRuntime:
    """Durable process records implement the existing gateway transport protocol."""

    executes_solver = True

    def __init__(
        self,
        root: Path,
        profile: Mapping[str, object],
        resources: Mapping[str, object],
        *,
        cancel_only: bool = False,
    ) -> None:
        self.root, self.profile, self.resources = root, dict(profile), dict(resources)
        self.cancel_only = cancel_only
        self.cpus = [] if cancel_only else allocation(profile, resources)
        if not cancel_only:
            problem = frozen_sif_problem(
                {
                    "singularity_profile": profile,
                    "image_id": f"sha256:{profile['sif_sha256']}",
                }
            )
            if problem is not None:
                raise ValueError(problem)

    def record(self, identifier: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{32}", identifier):
            raise RuntimeError("invalid process identifier")
        return self.root / ".singularity" / (identifier + ".json")

    def load_record(self, identifier: str) -> dict[str, object]:
        item = read_object(self.record(identifier))
        labels = cast(dict[str, object], item.get("labels", {}))
        identity = read_object(self.root / "identity.json")
        execution_id = identity.get("execution_id")
        if not isinstance(execution_id, str) or labels.get("rydberg.execution") != execution_id:
            raise DockerPaused("process record belongs to another execution")
        return item

    def create(self, argv: list[str]) -> str:
        if self.cancel_only:
            raise DockerPaused("cancel-only runtime cannot create work")
        labels: dict[str, str] = {}
        binds: list[str] = []
        env: list[str] = []
        for i, arg in enumerate(argv[:-1]):
            if arg == "--label":
                key, value = argv[i + 1].split("=", 1)
                labels[key] = value
            if arg == "-v":
                binds.append(argv[i + 1])
            if arg == "-e":
                env.append(argv[i + 1])
        image_index = argv.index("sha256:" + str(self.profile["sif_sha256"]))
        work = Path(next(b.rsplit(":/work", 1)[0] for b in binds if b.endswith(":/work")))
        busy: set[int] = set()
        for path in (self.root / ".singularity").glob("*.json"):
            item = read_object(path)
            if item.get("removed") is not True:
                busy.update(cast(list[int], item["cpus"]))
        count = int(str(self.resources["threads_per_evaluation"]))
        cpus = [cpu for cpu in self.cpus if cpu not in busy][:count]
        if len(cpus) != count:
            raise DockerPaused("process slots remain occupied; refusing duplicate work")
        command = [
            str(self.profile.get("executable", "singularity")),
            "exec",
            "--cleanenv",
            "--contain",
            "--no-home",
            "--no-mount",
            "cwd,hostfs,bind-paths",
            "--pwd",
            "/work",
        ]
        for bind in binds:
            host_path = bind.rsplit(":/", 1)[0]
            if any(c in host_path for c in [":", ",", "\n"]):
                raise ValueError("ambiguous bind path")
            command += ["--bind", bind + (":rw" if bind.endswith(":/work") else "")]
        for value in env + ["MKL_NUM_THREADS=1", "NUMEXPR_NUM_THREADS=1", "SLURM_JOB_ID="]:
            command += ["--env", value]
        command += [str(self.profile["sif"]), *argv[image_index + 1 :]]
        identifier = uuid.uuid4().hex
        path = self.record(identifier)
        path.parent.mkdir(parents=True, exist_ok=True)
        save(
            path,
            {
                "name": argv[argv.index("--name") + 1],
                "labels": labels,
                "command": command,
                "cpus": cpus,
                "work": str(work),
                "status": "created",
                "host": socket.gethostname(),
                "slurm_job_id": os.environ.get("SLURM_JOB_ID"),
                "boot": boot_id(),
                "memory_bytes": memory_bytes(str(self.resources["memory"])),
            },
        )
        return identifier

    def start_container(self, container_id: str) -> None:
        if self.cancel_only:
            raise DockerPaused("cancel-only runtime cannot start work")
        path = self.record(container_id)
        item = self.load_record(container_id)
        if item["status"] != "created":
            raise DockerPaused("process already launched or launch is uncertain")
        item["status"] = "launching"
        save(path, item)  # Crash here stays unknown, never relaunches.
        worker = self.root.parent / "source" / "singularity_worker.py"
        with (Path(str(item["work"])) / "process.log").open("xb") as stream:
            subprocess.Popen(
                [
                    "taskset",
                    "-c",
                    ",".join(map(str, cast(list[int], item["cpus"]))),
                    sys.executable,
                    str(worker),
                    str(path),
                ],
                stdout=stream,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                env={
                    k: v
                    for k, v in os.environ.items()
                    if not k.startswith(("SINGULARITY", "APPTAINER"))
                },
            )

    def inspect_container(self, container_id: str) -> dict[str, object]:
        from adaptive.singularity_worker import owned_group

        item = self.load_record(container_id)
        if item["status"] == "created":
            return {"status": "created", "running": False, "exit_code": None}
        if item.get("exit_code") is not None and item.get("group_reaped") is True:
            return {"status": "exited", "running": False, "exit_code": item["exit_code"]}
        if owned_group(item):
            if item.get("slurm_job_id") != os.environ.get("SLURM_JOB_ID") or not set(
                cast(list[int], item["cpus"])
            ).issubset(self.cpus):
                raise DockerPaused("active process belongs to another allocation/affinity")
            return {"status": "running", "running": True, "exit_code": None}
        raise DockerPaused("owned process cannot be confirmed on this host/boot; slot retained")

    def container_logs(self, container_id: str) -> str:
        item = self.load_record(container_id)
        return (Path(str(item["work"])) / "process.log").read_text()

    def stop(self, container_id: str) -> str:
        from adaptive.singularity_worker import owned_group

        path = self.record(container_id)
        item = self.load_record(container_id)
        if item.get("group_reaped") is True:
            return "stopped"
        if not owned_group(item):
            return "unconfirmed"
        os.killpg(int(str(item["pid"])), signal.SIGTERM)
        for _ in range(60):
            time.sleep(0.1)
            if read_object(path).get("group_reaped") is True:
                return "stopped"
        return "unconfirmed"

    def remove(self, container_id: str) -> str:
        path = self.record(container_id)
        item = self.load_record(container_id)
        if item.get("group_reaped") is not True:
            return "unconfirmed"
        item["removed"] = True
        save(path, item)
        return "removed"

    def find_containers(self, name: str, labels: Mapping[str, str]) -> list[dict[str, object]]:
        return [
            {"id": p.stem}
            for p in (self.root / ".singularity").glob("*.json")
            if (item := read_object(p)).get("name") == name and item.get("labels") == dict(labels)
        ]


class SingularityGateway(DockerGateway):
    """Reuse the existing durable dispatch/terminal/log/parser contract."""

    backend = "singularity"

    def _require_gateway_matches(self, identity: Mapping[str, object]) -> None:
        super()._require_gateway_matches(identity)
        problem = transport_problem(self, identity) or frozen_sif_problem(identity)
        if problem is not None:
            raise DockerPaused(problem)

    def _require_cancel_identity(self, identity: Mapping[str, object]) -> None:
        super()._require_gateway_matches(identity)
        if identity.get("backend") != self.backend:
            raise DockerPaused("execution backend does not match this gateway")


def freeze_transport(gateway: DockerGateway) -> dict[str, object]:
    runtime = cast(SingularityRuntime, gateway.docker)
    target = gateway.source_dir / "singularity_worker.py"
    shutil.copyfile(Path(__file__).with_name("singularity_worker.py"), target)
    return {"singularity_profile": runtime.profile, "transport_sha256": digest(target)}


def transport_problem(gateway: DockerGateway, identity: Mapping[str, object]) -> str | None:
    runtime = cast(SingularityRuntime, gateway.docker)
    if identity.get("singularity_profile") != runtime.profile:
        return "Singularity profile differs from frozen execution"
    if digest(gateway.source_dir / "singularity_worker.py") != identity.get("transport_sha256"):
        return "frozen process supervisor changed"
    return None
