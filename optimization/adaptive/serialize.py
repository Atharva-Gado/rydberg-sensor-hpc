"""Canonical JSON, digests, and recorded runtime versions."""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import platform
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import cast

from adaptive.errors import CampaignError

ALGORITHM_FILES: tuple[str, ...] = (
    "bo.py",
    "contract.py",
    "domain.py",
    "policies.py",
    "state.py",
    "synthetic.py",
)

CORE_PACKAGES: tuple[str, ...] = ("torch", "botorch", "gpytorch", "numpy")


def dumps(value: object) -> str:
    """Serialize JSON with sorted keys and round-trippable floats."""
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))


def loads(text: str) -> object:
    return cast(object, json.loads(text))


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_json(value: object) -> str:
    return sha256_text(dumps(value))


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    digest.update(path.read_bytes())
    return digest.hexdigest()


def expect_dict(value: object, label: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise CampaignError(f"{label} must be a JSON object")
    raw = cast(dict[object, object], value)
    result: dict[str, object] = {}
    for key, item in raw.items():
        if not isinstance(key, str):
            raise CampaignError(f"{label} has a non-string key")
        result[key] = item
    return result


def optional_dict(value: object) -> dict[str, object] | None:
    """Return a string-keyed object, or None when the value is not an object."""
    if not isinstance(value, dict):
        return None
    return expect_dict(cast(object, value), "object")


def expect_list(value: object, label: str) -> list[object]:
    if not isinstance(value, list):
        raise CampaignError(f"{label} must be a JSON array")
    return list(cast(list[object], value))


def expect_str(value: object, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise CampaignError(f"{label} must be a non-empty string")
    return value


def expect_int(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise CampaignError(f"{label} must be an integer")
    return value


def expect_bool(value: object, label: str) -> bool:
    if not isinstance(value, bool):
        raise CampaignError(f"{label} must be a boolean")
    return value


def expect_finite(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CampaignError(f"{label} must be a finite number")
    number = float(value)
    if number != number or number in (float("inf"), float("-inf")):
        raise CampaignError(f"{label} must be a finite number")
    return number


def optional_finite(value: object, label: str) -> float | None:
    if value is None:
        return None
    return expect_finite(value, label)


def algorithm_source_digest() -> str:
    """Hash selection code only. Plot and report edits do not change it."""
    root = Path(__file__).resolve().parent
    digest = hashlib.sha256()
    for name in ALGORITHM_FILES:
        digest.update(name.encode("utf-8"))
        digest.update(b"\0")
        digest.update((root / name).read_bytes())
    return digest.hexdigest()


def package_version(name: str) -> str:
    try:
        module = importlib.import_module(name)
    except ImportError:
        return "missing"
    version = getattr(module, "__version__", None)
    return str(version) if version is not None else "unknown"


def runtime_versions() -> dict[str, str]:
    versions = {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "implementation": platform.python_implementation(),
    }
    for name in ("torch", "botorch", "gpytorch", "numpy", "matplotlib", "scipy"):
        versions[name] = package_version(name)
    return versions


def versions_compatible(stored: Mapping[str, object]) -> str | None:
    """Return an explanation when core numeric versions differ."""
    current = runtime_versions()
    for name in ("python", *CORE_PACKAGES):
        previous = stored.get(name)
        if not isinstance(previous, str):
            return f"stored version for {name} is missing"
        if name == "python":
            if previous.split(".")[:2] != current[name].split(".")[:2]:
                return (
                    f"Python {previous} created this campaign; this interpreter is {current[name]}"
                )
            continue
        if previous != current[name]:
            return f"{name} changed from {previous} to {current[name]}"
    return None


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    payload = dumps(value) + "\n"
    with temporary.open("w", encoding="utf-8") as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
    temporary.replace(path)


def read_json(path: Path) -> object:
    return loads(path.read_text(encoding="utf-8"))


def digest_parameters(names: Sequence[str], units: Sequence[str], values: Sequence[float]) -> str:
    return sha256_json(
        {
            "names": list(names),
            "units": list(units),
            "values": [float(item) for item in values],
        }
    )
