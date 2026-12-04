"""Host Python supervisor. No optimizer imports; one owned evaluator process group."""

from __future__ import annotations

import ctypes
import json
import os
import resource
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Mapping
from pathlib import Path


def token(pid: int) -> str | None:
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return None if fields[0] == "Z" else fields[19]
    except (OSError, IndexError):
        return None


def boot_id() -> str:
    return Path("/proc/sys/kernel/random/boot_id").read_text()


def owned_group(item: Mapping[str, object]) -> bool:
    return (
        item.get("host") == socket.gethostname()
        and item.get("boot") == boot_id()
        and item.get("token") is not None
        and token(int(str(item.get("pid", 0)))) == item.get("token")
    )


def members() -> list[int]:
    result: list[int] = []
    for path in Path("/proc").glob("[0-9]*/stat"):
        try:
            f = path.read_text().rsplit(")", 1)[1].split()
            if (
                (int(f[2]) == os.getpgrp() or int(f[1]) == os.getpid())
                and int(path.parent.name) != os.getpid()
                and f[0] != "Z"
            ):
                result.append(int(path.parent.name))
        except (OSError, ValueError, IndexError):
            continue
    return result


def main() -> None:
    if ctypes.CDLL(None).prctl(36, 1, 0, 0, 0) != 0:
        raise RuntimeError("cannot enable owned-child subreaper")
    path = Path(sys.argv[1])
    item = json.loads(path.read_text())
    stopped = False

    def stop(_signum: int, _frame: object) -> None:
        nonlocal stopped
        stopped = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    item.update(pid=os.getpid(), token=token(os.getpid()), status="running")

    def save() -> None:
        tmp = path.with_suffix(".worker-tmp")
        tmp.write_text(json.dumps(item, indent=2) + "\n")
        tmp.replace(path)

    save()
    code = 1
    try:
        resource.setrlimit(resource.RLIMIT_AS, (item["memory_bytes"], item["memory_bytes"]))
        child = subprocess.Popen(item["command"], cwd=item["work"])
        while child.poll() is None and not stopped:
            time.sleep(0.1)
        if stopped:
            os.killpg(os.getpgrp(), signal.SIGTERM)
        deadline = time.monotonic() + 3
        while members() and time.monotonic() < deadline:
            time.sleep(0.1)
        for pid in members():
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        code = child.wait(timeout=5)
    finally:
        # No terminal claim without a confirmed empty owned group.
        item.update(
            exit_code=code if not stopped else 143, group_reaped=not members(), status="exited"
        )
        save()


if __name__ == "__main__":
    main()
