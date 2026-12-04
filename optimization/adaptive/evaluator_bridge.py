"""Map one evaluate_slot.py result onto an adaptive tell envelope.

The raw file keeps its optimization_ready flag. A successful preliminary
result can train only an explicitly opted-in OPENEMS_PRELIMINARY campaign.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from pathlib import Path
from typing import cast

from adaptive.contract import classify_result
from adaptive.errors import ResultRejected
from adaptive.serialize import dumps, sha256_json

OBJECTIVE_NAME = "mean_field_enhancement"
OBJECTIVE_DIRECTION = "maximize"
OBJECTIVE_UNITS = "dimensionless"


def freeze_input(
    baseline: Mapping[str, object],
    updates: Mapping[str, float],
    threads: int,
) -> dict[str, object]:
    """Copy a frozen baseline and change only named geometry fields."""
    document = cast(dict[str, object], json.loads(dumps(dict(baseline))))
    geometry = document.get("geometry")
    if not isinstance(geometry, dict):
        raise ValueError("baseline geometry is missing")
    geometry_map = cast(dict[str, object], geometry)
    for key, value in updates.items():
        if key not in geometry_map:
            raise ValueError(f"{key} is not a geometry field of the frozen baseline")
        if isinstance(value, bool):
            raise ValueError(f"{key} must be a number")
        geometry_map[key] = float(value)
    numerics = document.get("numerics")
    if not isinstance(numerics, dict):
        raise ValueError("baseline numerics are missing")
    numerics_map = cast(dict[str, object], numerics)
    if threads < 1:
        raise ValueError("threads must be positive")
    numerics_map["threads"] = threads
    return document


def fidelity_token(document: Mapping[str, object]) -> str:
    """Identity of the numeric setup. Different meshes or timestep caps do not mix."""
    numerics = document.get("numerics")
    excitation = document.get("excitation")
    if not isinstance(numerics, dict) or not isinstance(excitation, dict):
        raise ValueError("input is missing numerics or excitation")
    numerics_map = cast(dict[str, object], numerics)
    excitation_map = cast(dict[str, object], excitation)
    payload = {
        "center_frequency_hz": excitation_map.get("center_frequency_hz"),
        "end_criteria": numerics_map.get("end_criteria"),
        "max_timesteps": numerics_map.get("max_timesteps"),
        "mesh_step_mm": numerics_map.get("mesh_step_mm"),
        "slot_mesh_step_mm": numerics_map.get("slot_mesh_step_mm"),
        "threads": numerics_map.get("threads"),
    }
    return sha256_json(payload)


def parse_evaluator_result(
    path: Path | None,
    expected_input: Mapping[str, object],
    expected_threads: int,
) -> dict[str, object]:
    """Classify a result file without turning null, bool, NaN, or Inf into a score."""
    if path is None or not path.is_file():
        return _failure("missing_result", "evaluator produced no result.json")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return _failure("invalid_json", f"result.json is not valid JSON: {exc}")
    if not isinstance(raw, dict):
        return _failure("invalid_json", "result.json must be an object")
    document = cast(dict[str, object], raw)
    schema = document.get("schema_version")
    if type(schema) is not int or schema != 1:
        return _failure("invalid_result", "unsupported evaluator schema_version")
    status = document.get("status")
    if not isinstance(status, str):
        return _failure("invalid_result", "status is missing")
    ready = document.get("optimization_ready")
    if ready is not False:
        return _failure("invalid_result", "optimization_ready must stay false")
    objective = document.get("objective")
    if not isinstance(objective, dict):
        return _failure("invalid_result", "objective object is missing")
    objective_map = cast(dict[str, object], objective)
    if (
        objective_map.get("name") != OBJECTIVE_NAME
        or objective_map.get("direction") != OBJECTIVE_DIRECTION
        or objective_map.get("units") != OBJECTIVE_UNITS
    ):
        return _failure("objective_mismatch", "objective name, direction, or units differ")
    number = _objective_number(objective_map.get("value"))
    if number == "invalid":
        return _failure("invalid_objective", "objective is not null or a positive finite number")
    observed_input = document.get("input")
    if not isinstance(observed_input, dict):
        return _failure("input_mismatch", "result input is missing")
    observed = cast(dict[str, object], observed_input)
    try:
        if fidelity_token(observed) != fidelity_token(expected_input):
            return _failure("fidelity_mismatch", "mesh, timestep, or thread setup differs")
    except ValueError as exc:
        return _failure("fidelity_mismatch", str(exc))
    if dumps(observed) != dumps(dict(expected_input)):
        return _failure("input_mismatch", "result input does not match the dispatched candidate")
    cases = document.get("cases")
    case_map: dict[str, object] = {}
    if isinstance(cases, dict):
        raw_cases = cast(dict[object, object], cases)
        for key, item in raw_cases.items():
            if isinstance(key, str):
                case_map[key] = item
    diagnostics = {
        "error": document.get("error"),
        "evaluation_wall_seconds": document.get("evaluation_wall_seconds"),
        "failed_stage": document.get("failed_stage"),
        "metrics": document.get("metrics"),
        "optimization_ready": False,
    }
    if status == "failed":
        return {
            "diagnostics": diagnostics,
            "kind": "failure",
            "objective_value": None,
            "reason": _text(document.get("error"), "evaluator failed"),
            "status": "failed",
        }
    if status != "completed_preliminary":
        return _failure("invalid_result", f"unsupported evaluator status {status}")
    if not isinstance(number, float) or number <= 0:
        return _failure(
            "invalid_objective",
            "a successful preliminary result needs a positive objective",
        )
    case_problem = _cases_ok(cast(Mapping[str, object], case_map), expected_threads)
    if case_problem is not None:
        return _failure("stopping_check", case_problem, diagnostics)
    return {
        "diagnostics": diagnostics,
        "kind": "success",
        "objective_value": number,
        "reason": "preliminary checks passed; optimization_ready remains false",
        "status": "completed",
    }


def tell_envelope(
    request: Mapping[str, object],
    parsed: Mapping[str, object],
    *,
    timestamps: Mapping[str, object],
    attempt_id: str,
    data_origin: str,
) -> dict[str, object]:
    """Bind a parsed result to the request that was actually dispatched."""
    success = parsed.get("kind") == "success"
    value = parsed.get("objective_value") if success else None
    return {
        "attempt_id": attempt_id,
        "auxiliary": {
            "attempt_id": attempt_id,
            "data_origin": data_origin,
            "diagnostics": parsed.get("diagnostics"),
            "physically_validated": False,
        },
        "campaign_id": request["campaign_id"],
        "candidate_id": request["candidate_id"],
        "config_digest": request["config_digest"],
        "data_class": "OPENEMS_PRELIMINARY",
        "data_origin": data_origin,
        "input_digest": request["input_digest"],
        "objective_definition": request["objective_definition"],
        "objective_name": request["objective_name"],
        "objective_value": value,
        "optimization_ready": False,
        "parameters": request["parameters"],
        "physically_validated": False,
        "request_id": request["request_id"],
        "schema_version": 1,
        "status": "completed" if success else "failed",
        "timestamps": dict(timestamps),
    }


def assess_single_result(
    result_path: Path | None,
    expected_input: Mapping[str, object],
    expected_threads: int,
    request: Mapping[str, object],
    *,
    attempt_id: str,
    data_origin: str,
    evaluation_dir: Path | None = None,
) -> dict[str, object]:
    """Map one real result onto parsed, eligible, accepted, and trained.

    This does not call tell. A preliminary observation can be eligible for an
    opted-in campaign and still be untrained.
    """
    parsed = parse_evaluator_result(result_path, expected_input, expected_threads)
    file_read = parsed.get("code") not in {"missing_result", "invalid_json"}
    envelope = tell_envelope(
        request,
        parsed,
        timestamps={"clock": "unknown", "completed": None, "started": None},
        attempt_id=attempt_id,
        data_origin=data_origin,
    )
    eligible = False
    reason = str(parsed.get("reason") or parsed.get("code") or "")
    if parsed.get("kind") == "success" and result_path is not None:
        artifact_problem = _artifacts_and_metrics(result_path, evaluation_dir)
        if artifact_problem is not None:
            reason = artifact_problem
        else:
            try:
                classification = classify_result(
                    envelope,
                    request=request,
                    campaign_data_class="OPENEMS_PRELIMINARY",
                )
            except ResultRejected as exc:
                reason = str(exc)
            else:
                eligible = classification.kind == "accept"
                if eligible:
                    reason = (
                        "eligible for an explicitly opted-in exploratory campaign; "
                        "not ingested or trained"
                    )
                else:
                    reason = classification.reason
    return {
        "accepted": False,
        "eligible": eligible,
        "envelope": envelope,
        "parsed": file_read,
        "parser": parsed,
        "physically_validated": False,
        "reason": reason,
        "trained": False,
    }


def frozen_input_differences(
    left: Mapping[str, object],
    right: Mapping[str, object],
) -> list[str]:
    """Paths that differ across a frozen evaluator input.

    This is the baseline-reproduction identity. It is not the scheduler's
    fixed-workload key and it does not replace fidelity_token.
    """
    try:
        return _structural_differences(
            json.dumps(left, sort_keys=True),
            json.dumps(right, sort_keys=True),
            "",
        )
    except TypeError:
        return ["<unserializable>"]


def _structural_differences(left_text: str, right_text: str, prefix: str) -> list[str]:
    if left_text == right_text:
        return []
    left = json.loads(left_text)
    right = json.loads(right_text)
    if isinstance(left, dict) and isinstance(right, dict):
        left_map = cast(dict[object, object], left)
        right_map = cast(dict[object, object], right)
        found: list[str] = []
        keys = set(left_map) | set(right_map)
        for key in sorted(keys, key=str):
            path = f"{prefix}.{key}" if prefix else str(key)
            if key not in left_map or key not in right_map:
                found.append(path)
            else:
                found.extend(
                    _structural_differences(
                        json.dumps(left_map[key], sort_keys=True),
                        json.dumps(right_map[key], sort_keys=True),
                        path,
                    )
                )
        return found
    if isinstance(left, list) and isinstance(right, list):
        left_list = cast(list[object], left)
        right_list = cast(list[object], right)
        found = []
        for index in range(max(len(left_list), len(right_list))):
            path = f"{prefix}[{index}]"
            if index >= len(left_list) or index >= len(right_list):
                found.append(path)
            else:
                found.extend(
                    _structural_differences(
                        json.dumps(left_list[index], sort_keys=True),
                        json.dumps(right_list[index], sort_keys=True),
                        path,
                    )
                )
        return found
    return [prefix or "<root>"]


def artifact_problem(result_path: Path, evaluation_dir: Path | None) -> str | None:
    """Return why a successful result still cannot be delivered."""
    return _artifacts_and_metrics(result_path, evaluation_dir)


def _artifacts_and_metrics(result_path: Path, evaluation_dir: Path | None) -> str | None:
    try:
        document = json.loads(result_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeError) as exc:
        return f"result.json cannot be read: {exc}"
    if not isinstance(document, dict):
        return "result.json must be an object"
    result = cast(dict[str, object], document)
    objective = result.get("objective")
    metrics = result.get("metrics")
    if not isinstance(objective, dict) or not isinstance(metrics, dict):
        return "result metrics do not match the objective"
    objective_map = cast(dict[str, object], objective)
    metric_map = cast(dict[str, object], metrics)
    if metric_map.get("mean_field_enhancement") != objective_map.get("value"):
        return "result metrics do not match the objective"
    if evaluation_dir is None:
        return None
    metrics_path = evaluation_dir / "metrics.json"
    if not metrics_path.is_file():
        return "metrics.json is missing"
    try:
        sidecar = json.loads(metrics_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeError) as exc:
        return f"metrics.json cannot be read: {exc}"
    if not isinstance(sidecar, dict):
        return "metrics.json must be an object"
    sidecar_map = cast(dict[str, object], sidecar)
    sidecar_metrics = sidecar_map.get("metrics")
    if not isinstance(sidecar_metrics, dict):
        return "metrics.json has no metrics object"
    sidecar_values = cast(dict[str, object], sidecar_metrics)
    if sidecar_values.get("mean_field_enhancement") != objective_map.get("value"):
        return "metrics.json does not match the objective"
    for mode in ("reference", "silicon"):
        field = evaluation_dir / mode / "E_slot.h5"
        log = evaluation_dir / mode / "solver.log"
        if not field.is_file() or field.stat().st_size <= 0:
            return f"{mode} field output is missing or empty"
        if not log.is_file() or log.stat().st_size <= 0:
            return f"{mode} solver log is missing or empty"
    return None


def _failure(
    code: str,
    reason: str,
    diagnostics: dict[str, object] | None = None,
) -> dict[str, object]:
    return {
        "code": code,
        "diagnostics": diagnostics or {"optimization_ready": False},
        "kind": "failure",
        "objective_value": None,
        "reason": reason,
        "status": "failed",
    }


def _objective_number(value: object) -> float | None | str:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "invalid"
    number = float(value)
    if not math.isfinite(number):
        return "invalid"
    return number


def _cases_ok(cases: Mapping[str, object], expected_threads: int) -> str | None:
    for mode in ("reference", "silicon"):
        raw = cases.get(mode)
        if not isinstance(raw, dict):
            return f"{mode} case record is missing"
        record = cast(dict[str, object], raw)
        if record.get("logged_stopping_check_passed") is not True:
            return f"{mode} stopping check is not true"
        if record.get("solver_exit_code") != 0:
            return f"{mode} solver exit code is not 0"
        if record.get("threads") != expected_threads:
            return f"{mode} threads do not match the frozen campaign"
    return None


def _text(value: object, default: str) -> str:
    if isinstance(value, str) and value:
        return value
    return default
