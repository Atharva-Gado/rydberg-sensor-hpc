"""Small shared helpers for durable local simulation campaigns."""
import hashlib
import json
import os
from pathlib import Path


def write_json(path, value):
    path = Path(path)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")
    os.replace(temporary, path)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


def process_token(pid):
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return None if fields[0] == "Z" else fields[19]
    except (FileNotFoundError, ProcessLookupError):
        return None


def alive(pid, token):
    return token is not None and process_token(pid) == token


def physical_cpus():
    available = sorted(os.sched_getaffinity(0))
    physical, siblings, seen = [], [], set()
    for cpu in available:
        base = Path(f"/sys/devices/system/cpu/cpu{cpu}/topology")
        try:
            key = ((base / "physical_package_id").read_text(), (base / "core_id").read_text())
        except FileNotFoundError:
            key = cpu
        (siblings if key in seen else physical).append(cpu)
        seen.add(key)
    return physical + siblings
