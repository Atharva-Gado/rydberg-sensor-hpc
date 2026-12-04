"""Directory and locking contract for one campaign with several executions."""

from __future__ import annotations

import fcntl
import re
from pathlib import Path
from typing import TextIO

from adaptive.docker_gateway import DockerPaused


def execution_epochs(run: Path) -> list[Path]:
    """Return the original execution followed by sealed continuation directories."""
    roots = [run / "execution"]
    epochs = run / "epochs"
    if not epochs.exists():
        return roots
    entries = sorted(epochs.iterdir())
    for number, entry in enumerate(entries, 1):
        expected = f"epoch-{number:04d}"
        if not re.fullmatch(r"epoch-[0-9]+", entry.name) or entry.name != expected:
            raise DockerPaused(f"unexpected execution epoch: {entry}")
        execution = entry / "execution"
        if not all(
            (execution / name).is_file() for name in ("identity.json", "state.json", "bridge.json")
        ):
            raise DockerPaused(f"incomplete execution epoch: {entry}; refusing to create another")
        roots.append(execution)
    return roots


def take_execution_lock(path: Path, *, existing: bool = False) -> TextIO:
    handle = path.open("r+" if existing else "a", encoding="utf-8")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        handle.close()
        raise DockerPaused("Another controller owns this campaign.") from exc
    return handle
