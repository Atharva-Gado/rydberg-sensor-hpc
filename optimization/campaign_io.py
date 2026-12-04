"""File contract between candidate-generation code and the campaign executor."""
import json
import re
from pathlib import Path


def read_feedback(path):
    """Return completed/failed evaluations, preserving null objectives and readiness flags."""
    document = json.loads(Path(path).read_text())
    if document.get("schema_version") != 1:
        raise ValueError("Unsupported feedback schema")
    return document["completed"]


def write_candidates(candidates, path, label="Adaptive-search candidates"):
    """Write a fresh fixed-workload manifest from id/parameters dictionaries."""
    cases, seen = [], set()
    for candidate in candidates:
        name = candidate["id"]
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", name) or name in seen:
            raise ValueError(f"Invalid or duplicate candidate ID: {name!r}")
        seen.add(name)
        if not isinstance(candidate["parameters"], dict):
            raise ValueError("parameters must be a full simulation input dictionary")
        cases.append({"id": name, "parameters": candidate["parameters"]})
    if not cases:
        raise ValueError("At least one candidate is required")
    text = json.dumps({"schema_version": 1, "label": label, "cases": cases}, indent=2, allow_nan=False) + "\n"
    # Exclusive creation preserves existing candidate batches.
    with Path(path).open("x") as stream:
        stream.write(text)
