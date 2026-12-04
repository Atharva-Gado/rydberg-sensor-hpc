"""Request and result contracts, including the preliminary openEMS sample reader.

The metrics reader never promotes a file to OPENEMS_VALIDATED. Convergence and
model approval are separate evidence from a metrics JSON.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from adaptive.errors import CampaignError, ResultRejected
from adaptive.serialize import (
    expect_bool,
    expect_dict,
    expect_finite,
    expect_int,
    expect_list,
    optional_dict,
    read_json,
)

DATA_CLASSES: frozenset[str] = frozenset(
    {"SYNTHETIC", "DOCUMENT_EXAMPLE", "OPENEMS_PRELIMINARY", "OPENEMS_VALIDATED"}
)
FAILURE_STATUSES: frozenset[str] = frozenset(
    {"failed", "timeout", "cancelled", "invalid", "unconverged"}
)
CLOCKS: frozenset[str] = frozenset({"simulator_logical", "host_monotonic", "wall_utc", "unknown"})
PhysicalEvidenceValidator = Callable[[Mapping[str, object]], str | None]
_physical_evidence_validator: PhysicalEvidenceValidator | None = None
SYNTHETIC_EVIDENCE_TOKEN = "SYNTHETIC_INJECTED_VALIDATOR"

BASELINE_CONFIG_SHA256 = "792ff2b536958e2fab2c5a0d17a0bead9842e7ed7117313a3e539ef1dbe8ecc4"
BASELINE_METRICS_SHA256 = "db375191da43bed7a340f27b126635d356dd295c9af6019d512580ee8e72e299"
BASELINE_MEAN_ENHANCEMENT = 3.8667627115443817
BASELINE_FIELD_CV = 0.46162726960268041


@dataclass(frozen=True)
class ParsedMetrics:
    """Fields read from a metrics JSON. Runtime is never invented here."""

    data_class: str
    status: str
    optimization_ready: bool
    optimization_ready_present: bool
    mean_field_enhancement: float | None
    field_cv: float | None
    peak_over_reference_mean: float | None
    ey_mean_enhancement: float | None
    reason: str
    raw: dict[str, object]


@dataclass(frozen=True)
class ParsedExecution:
    status: str
    solver_exit_code: int | None
    solver_wall_seconds: float | None
    threads: int | None
    convergence_checked: bool
    optimization_ready: bool
    error: str | None
    raw: dict[str, object]


@dataclass(frozen=True)
class Classification:
    kind: str
    objective_value: float | None
    reason: str


def _optional_number(value: object) -> float | None:
    if value is None:
        return None
    return expect_finite(value, "metric")


def read_openems_metrics(path: Path) -> ParsedMetrics:
    """Classify a compare_slot-style metrics file without treating it as validated."""
    raw = expect_dict(read_json(path), "metrics")
    status = raw.get("status")
    status_text = status if isinstance(status, str) else "missing"
    ready_present = "optimization_ready" in raw
    ready = False
    if ready_present:
        ready = expect_bool(raw.get("optimization_ready"), "optimization_ready")
    metrics = raw.get("metrics")
    enhancement = None
    field_cv = None
    peak = None
    ey = None
    metric_map = optional_dict(metrics)
    if metric_map is not None:
        if "mean_field_enhancement" in metric_map:
            enhancement = _optional_number(metric_map.get("mean_field_enhancement"))
        if "field_cv" in metric_map:
            field_cv = _optional_number(metric_map.get("field_cv"))
        if "peak_over_reference_mean" in metric_map:
            peak = _optional_number(metric_map.get("peak_over_reference_mean"))
        if "ey_mean_enhancement" in metric_map:
            ey = _optional_number(metric_map.get("ey_mean_enhancement"))
    reason = "preliminary metrics are not an approved physical observation"
    data_class = "OPENEMS_PRELIMINARY"
    if status_text == "postprocessed_preliminary" or not ready:
        data_class = "OPENEMS_PRELIMINARY"
    if ready and status_text == "postprocessed_preliminary":
        reason = (
            "optimization_ready true is not accepted from a preliminary status "
            "without separate convergence and model-approval evidence"
        )
    elif ready:
        reason = (
            "a metrics file with optimization_ready true is still not "
            "OPENEMS_VALIDATED; convergence evidence is a separate artifact"
        )
    elif not ready_present:
        reason = "optimization_ready is absent and does not default to true"
    return ParsedMetrics(
        data_class=data_class,
        status=status_text,
        optimization_ready=ready,
        optimization_ready_present=ready_present,
        mean_field_enhancement=enhancement,
        field_cv=field_cv,
        peak_over_reference_mean=peak,
        ey_mean_enhancement=ey,
        reason=reason,
        raw=raw,
    )


def read_execution(path: Path) -> ParsedExecution:
    """Read one run_slot execution.json. Missing flags stay false."""
    raw = expect_dict(read_json(path), "execution")
    status = raw.get("status")
    status_text = status if isinstance(status, str) else "missing"
    exit_code = raw.get("solver_exit_code")
    parsed_exit: int | None
    if exit_code is None:
        parsed_exit = None
    else:
        parsed_exit = expect_int(exit_code, "solver_exit_code")
    wall = raw.get("solver_wall_seconds")
    parsed_wall = None if wall is None else expect_finite(wall, "solver_wall_seconds")
    threads = raw.get("threads")
    parsed_threads = None if threads is None else expect_int(threads, "threads")
    checked = False
    if "convergence_checked" in raw:
        checked = expect_bool(raw.get("convergence_checked"), "convergence_checked")
    ready = False
    if "optimization_ready" in raw:
        ready = expect_bool(raw.get("optimization_ready"), "optimization_ready")
    error = raw.get("error")
    error_text = error if isinstance(error, str) else None
    return ParsedExecution(
        status=status_text,
        solver_exit_code=parsed_exit,
        solver_wall_seconds=parsed_wall,
        threads=parsed_threads,
        convergence_checked=checked,
        optimization_ready=ready,
        error=error_text,
        raw=raw,
    )


def install_physical_evidence_validator(validator: PhysicalEvidenceValidator | None) -> None:
    """Install a test-only evidence checker. Production leaves this unset.

    A nonempty ``convergence_evidence`` string is not validation. The default
    is disabled, so a validated physical observation cannot be accepted.
    """
    global _physical_evidence_validator
    _physical_evidence_validator = validator


def physical_evidence_validator_installed() -> bool:
    return _physical_evidence_validator is not None


def synthetic_injected_validator(envelope: Mapping[str, object]) -> str | None:
    """Visibly synthetic checker. It is not installed by any production path."""
    provenance_map = optional_dict(envelope.get("provenance"))
    evidence = "" if provenance_map is None else provenance_map.get("convergence_evidence")
    if evidence != SYNTHETIC_EVIDENCE_TOKEN:
        return "injected synthetic validator did not recognize the evidence artifact"
    return None


def validated_physical_evidence(envelope: Mapping[str, object]) -> str | None:
    """Return a reason when a completed physical envelope is not validated.

    Self-asserted flags and a nonempty evidence string are not enough. When no
    validator is installed, validated acceptance stays disabled.
    """
    if envelope.get("optimization_ready") is not True:
        return "optimization_ready is not true"
    if envelope.get("convergence_checked") is not True:
        return "convergence_checked is not true"
    if envelope.get("data_class") != "OPENEMS_VALIDATED":
        return "data_class is not OPENEMS_VALIDATED"
    for key in ("reference_exit_code", "silicon_exit_code"):
        if envelope.get(key) != 0:
            return f"{key} is not a successful exit"
    provenance_map = optional_dict(envelope.get("provenance"))
    if provenance_map is None:
        return "provenance object is missing"
    if provenance_map.get("model_approved") is not True:
        return "model_approved metadata is missing"
    if _physical_evidence_validator is None:
        return (
            "validated physical acceptance is disabled; no evidence validator is installed. "
            "A nonempty convergence_evidence string is not evidence."
        )
    return _physical_evidence_validator(envelope)


def _clock_error(timestamps: Mapping[str, object]) -> str | None:
    clock = timestamps.get("clock")
    if not isinstance(clock, str) or clock not in CLOCKS:
        return "timestamps.clock is missing or unknown to this contract"
    started = timestamps.get("started")
    completed = timestamps.get("completed")
    if clock == "unknown" and started is None and completed is None:
        return None
    if started is None or completed is None:
        return "timestamps need both started and completed unless the clock is unknown"
    try:
        start_value = expect_finite(started, "timestamps.started")
        end_value = expect_finite(completed, "timestamps.completed")
    except CampaignError as exc:
        return str(exc)
    if end_value < start_value:
        return "timestamp completed is earlier than started"
    if clock in {"simulator_logical", "host_monotonic"} and (start_value < 0 or end_value < 0):
        return "logical or monotonic timestamps must be non-negative"
    return None


def classify_result(
    envelope: Mapping[str, object],
    *,
    request: Mapping[str, object],
    campaign_data_class: str,
) -> Classification:
    """Decide whether an envelope trains, terminates as ineligible, or is rejected.

    Rejection leaves the reservation pending. A well-formed failure or unready
    physical result ends the attempt with a null accepted objective.
    """
    if envelope.get("schema_version") != 1:
        raise ResultRejected("result schema_version must be 1")
    for key in ("campaign_id", "request_id", "candidate_id", "input_digest", "config_digest"):
        if envelope.get(key) != request.get(key if key != "config_digest" else "config_digest"):
            raise ResultRejected(f"result {key} does not match the reserved request")
    if envelope.get("campaign_id") != request.get("campaign_id"):
        raise ResultRejected("result campaign_id does not match the reserved request")
    if envelope.get("objective_name") != request.get("objective_name"):
        raise ResultRejected("objective_name does not match the campaign request")
    if envelope.get("objective_definition") != request.get("objective_definition"):
        raise ResultRejected("objective_definition does not match the campaign request")
    if "parameters" in envelope and envelope.get("parameters") != request.get("parameters"):
        raise ResultRejected("parameters do not match the reserved candidate")
    data_class = envelope.get("data_class")
    if not isinstance(data_class, str) or data_class not in DATA_CLASSES:
        raise ResultRejected("data_class is missing or not in the result contract")
    if "optimization_ready" not in envelope:
        raise ResultRejected("optimization_ready is missing and does not default to true")
    try:
        expect_bool(envelope.get("optimization_ready"), "optimization_ready")
    except CampaignError as exc:
        raise ResultRejected(str(exc)) from exc
    status = envelope.get("status")
    if not isinstance(status, str):
        raise ResultRejected("status is missing")
    timestamps = optional_dict(envelope.get("timestamps"))
    if timestamps is None:
        raise ResultRejected("timestamps object is missing")
    clock_problem = _clock_error(timestamps)
    if clock_problem is not None:
        raise ResultRejected(clock_problem)
    objective = envelope.get("objective_value", None)
    if objective is not None:
        try:
            objective_number = expect_finite(objective, "objective_value")
        except CampaignError as exc:
            raise ResultRejected(str(exc)) from exc
    else:
        objective_number = None
    if campaign_data_class == "OPENEMS_VALIDATED" and data_class == "OPENEMS_PRELIMINARY":
        if envelope.get("optimization_ready") is not False:
            raise ResultRejected("a preliminary result cannot set optimization_ready true")
        if objective is not None:
            raise ResultRejected("a preliminary result must report a null objective_value")
        if status in FAILURE_STATUSES:
            return Classification("failure", None, status)
        if status != "completed":
            raise ResultRejected(f"unsupported preliminary status {status}")
        return Classification(
            "ineligible",
            None,
            "preliminary openEMS result is ineligible; accepted objective is null",
        )
    if campaign_data_class == "OPENEMS_PRELIMINARY":
        if data_class != "OPENEMS_PRELIMINARY":
            raise ResultRejected(
                f"data_class {data_class} cannot update an OPENEMS_PRELIMINARY campaign"
            )
        if envelope.get("optimization_ready") is not False:
            raise ResultRejected("preliminary search cannot set optimization_ready true")
        if envelope.get("physically_validated") is not False:
            raise ResultRejected("preliminary search cannot claim physical validation")
        if status in FAILURE_STATUSES:
            if objective is not None:
                raise ResultRejected("a failed evaluation must report a null objective_value")
            return Classification("failure", None, status)
        if status != "completed":
            raise ResultRejected(f"unsupported preliminary status {status}")
        if objective_number is None or objective_number <= 0:
            raise ResultRejected(
                "an exploratory preliminary result needs a positive finite objective"
            )
        return Classification(
            "accept",
            objective_number,
            "accepted for exploratory search; not physically validated",
        )
    if data_class != campaign_data_class:
        raise ResultRejected(
            f"data_class {data_class} cannot update a {campaign_data_class} campaign"
        )
    if status in FAILURE_STATUSES:
        if objective is not None:
            raise ResultRejected("a failed evaluation must report a null objective_value")
        if envelope.get("optimization_ready") is not False:
            raise ResultRejected("a failed evaluation cannot set optimization_ready true")
        return Classification("failure", None, status)
    if status != "completed":
        raise ResultRejected(f"unsupported result status {status}")
    if campaign_data_class == "SYNTHETIC":
        if objective_number is None:
            raise ResultRejected("a completed synthetic result needs a finite objective_value")
        return Classification("accept", objective_number, "synthetic observation accepted")
    evidence_problem = validated_physical_evidence(envelope)
    if evidence_problem is None and campaign_data_class == "OPENEMS_VALIDATED":
        if objective_number is None:
            raise ResultRejected("a validated physical result needs a finite objective_value")
        return Classification("accept", objective_number, "validated physical observation accepted")
    reason = evidence_problem or "physical result is not eligible for the approved objective"
    return Classification("ineligible", None, reason)


def auxiliary_metrics(envelope: Mapping[str, object]) -> dict[str, object]:
    if "auxiliary" not in envelope or envelope.get("auxiliary") is None:
        return {}
    try:
        return expect_dict(envelope.get("auxiliary"), "auxiliary")
    except CampaignError as exc:
        raise ResultRejected("auxiliary must be an object when present") from exc


def raw_result(envelope: Mapping[str, object]) -> dict[str, object]:
    if "raw_result" not in envelope or envelope.get("raw_result") is None:
        return {}
    try:
        return expect_dict(envelope.get("raw_result"), "raw_result")
    except CampaignError as exc:
        raise ResultRejected("raw_result must be an object when present") from exc


def require_request_fields(payload: Mapping[str, object]) -> None:
    for key in (
        "schema_version",
        "campaign_id",
        "request_id",
        "candidate_id",
        "input_digest",
        "config_digest",
        "objective_name",
        "objective_definition",
        "parameters",
        "units",
    ):
        if key not in payload:
            raise CampaignError(f"request is missing {key}")
    if payload.get("schema_version") != 1:
        raise CampaignError("request schema_version must be 1")
    try:
        parameters = expect_dict(payload.get("parameters"), "parameters")
    except CampaignError as exc:
        raise CampaignError("request parameters must be an object") from exc
    if not parameters:
        raise CampaignError("request parameters must be an object")
    expect_list(list(parameters.values()), "parameters")


def public_parameters(names: list[str], values: list[float]) -> dict[str, float]:
    return {name: float(value) for name, value in zip(names, values, strict=True)}


def string_map(value: object, label: str) -> dict[str, str]:
    raw = expect_dict(value, label)
    result: dict[str, str] = {}
    for key, item in raw.items():
        if not isinstance(item, str):
            raise CampaignError(f"{label}.{key} must be a string")
        result[key] = item
    return result
