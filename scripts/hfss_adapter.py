"""Load the lab HFSS/PyAEDT adapter named by a run config.

The adapter is ordinary Python that the cluster teammate supplies. This
module checks the config and the returned fields. It does not know how to
build or solve a model, and it never invents placeholder fields.
"""

import importlib.util
import json
import math
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import cast

Adapter = Callable[[float, Mapping[str, object]], object]

NO_FALLBACK = "refusing to fall back to fake results"


class HfssError(Exception):
    """The HFSS adapter could not be configured, run, or trusted."""


class HfssConfigError(HfssError):
    """The config file or the adapter location is unusable."""


class HfssRunError(HfssError):
    """The adapter raised while solving one slot width."""


class HfssOutputError(HfssError):
    """The adapter returned something other than the agreed fields."""


def refuse_fake(message: str) -> str:
    """Keep every HFSS failure explicit that placeholder fields were not used."""
    text = message.strip()
    if NO_FALLBACK in text:
        return text
    return f"{text}; {NO_FALLBACK}"


def load_settings(path: Path) -> dict[str, object]:
    """Read a JSON object config. Paths inside it are not rewritten."""
    if not path.is_file():
        raise HfssConfigError(f"hfss config not found: {path}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise HfssConfigError(f"hfss config is not valid JSON: {path}: {exc}") from exc
    return _object_dict(payload, f"hfss config {path}")


def resolve_adapter(settings: Mapping[str, object]) -> tuple[Path, str]:
    """Return the adapter file and function named by settings['adapter']."""
    spec = settings.get("adapter")
    if not isinstance(spec, str) or ":" not in spec:
        raise HfssConfigError(
            "hfss config is missing string field 'adapter' (expected 'path/to/runner.py:run_slot')"
        )
    file_part, function_name = spec.rsplit(":", 1)
    if file_part.strip() == "" or function_name.strip() == "":
        raise HfssConfigError("hfss adapter must look like 'path/to/runner.py:run_slot'")
    return Path(file_part), function_name


def run_adapter(
    slot_width_mm: float,
    config: Path,
    work_dir: Path | None = None,
) -> tuple[float, float]:
    """Call the configured adapter and require mean and max field magnitudes.

    work_dir is this job's private writable directory. It is added to the
    settings mapping for this call only and is not part of the saved config.
    """
    settings = dict(load_settings(config))
    if work_dir is not None:
        settings["work_dir"] = str(work_dir.resolve())
    adapter_path, function_name = resolve_adapter(settings)
    if not adapter_path.is_file():
        raise HfssConfigError(f"hfss adapter file not found: {adapter_path}")
    adapter = _load_function(adapter_path, function_name)
    try:
        payload = adapter(slot_width_mm, settings)
    except HfssError:
        raise
    except Exception as exc:
        raise HfssRunError(f"hfss adapter failed: {type(exc).__name__}: {exc}") from exc
    return validate_fields(payload)


def validate_fields(payload: object) -> tuple[float, float]:
    """Accept finite magnitudes. mean must be positive so max/mean is defined."""
    if not isinstance(payload, Mapping):
        raise HfssOutputError(
            "hfss adapter returned invalid fields: expected a mapping with "
            "mean_E_V_per_m and max_E_V_per_m"
        )
    fields = cast(Mapping[object, object], payload)
    mean_e = _require_number(fields, "mean_E_V_per_m", positive=True)
    max_e = _require_number(fields, "max_E_V_per_m", positive=False)
    return mean_e, max_e


def _load_function(path: Path, function_name: str) -> Adapter:
    module_name = "lab_hfss_adapter_" + str(abs(hash(path.resolve())))
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise HfssConfigError(f"hfss adapter could not be loaded: {path}")
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        raise HfssRunError(f"hfss adapter failed to import: {type(exc).__name__}: {exc}") from exc
    function = getattr(module, function_name, None)
    if not callable(function):
        raise HfssConfigError(f"hfss adapter {path} has no callable {function_name}")
    return cast(Adapter, function)


def _object_dict(payload: object, label: str) -> dict[str, object]:
    if not isinstance(payload, dict):
        raise HfssConfigError(f"{label} must be a JSON object")
    settings: dict[str, object] = {}
    for key, value in cast(dict[object, object], payload).items():
        if not isinstance(key, str):
            raise HfssConfigError(f"{label} has a non-string key")
        settings[key] = value
    return settings


def _require_number(payload: Mapping[object, object], key: str, *, positive: bool) -> float:
    if key not in payload:
        raise HfssOutputError(f"hfss adapter returned invalid fields: {key} is missing")
    number = _as_number(payload[key])
    if number is None:
        raise HfssOutputError(
            f"hfss adapter returned invalid fields: {key} must be a finite number"
        )
    if positive and number <= 0:
        raise HfssOutputError(f"hfss adapter returned invalid fields: {key} must be greater than 0")
    if not positive and number < 0:
        raise HfssOutputError(
            f"hfss adapter returned invalid fields: {key} must be greater than or equal to 0"
        )
    return number


def _as_number(value: object) -> float | None:
    """Accept Python numbers and numpy-style scalars from a PyAEDT post-processor."""
    if isinstance(value, bool) or isinstance(value, str):
        return None
    if isinstance(value, int | float):
        number = float(value)
        if math.isfinite(number):
            return number
        return None
    item_method = getattr(value, "item", None)
    if not callable(item_method):
        return None
    try:
        raw = item_method()
    except Exception:
        return None
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        return None
    number = float(raw)
    if not math.isfinite(number):
        return None
    return number
