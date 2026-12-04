"""Measured finite tables and offline policy replay.

The one-dimensional nine-point schema stays the default. The two-dimensional
fifteen-point schema uses the same ask/tell path. The table is a finite
numerical reference. It is not physical ground truth. Replay reveals one
measured score after each ask and does not start a solver.
"""

from __future__ import annotations

import csv
import math
import re
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from statistics import median, quantiles
from typing import Any, cast

from adaptive.docker_gateway import aggregate_source_digest, execution_labels, source_manifest
from adaptive.errors import CampaignError, ModelFitError
from adaptive.evaluator_bridge import artifact_problem, freeze_input, parse_evaluator_result
from adaptive.serialize import dumps, read_json, sha256_file, sha256_json, write_json
from adaptive.state import ask, create_campaign, read_events, tell

SCHEMA_WIDTH_1D = "width_1d"
SCHEMA_WIDTH_GAP_2D = "width_gap_2d"
GRID_LOWER = 2.0
GRID_STEP = 0.025
GRID_COUNT = 9
WIDTH_2D_LOWER = 2.0
WIDTH_2D_STEP = 0.1
WIDTH_2D_COUNT = 5
GAP_2D_LOWER = 0.5
GAP_2D_STEP = 0.125
GAP_2D_COUNT = 3
GRID_2D_COUNT = WIDTH_2D_COUNT * GAP_2D_COUNT
REPLAY_ORIGIN = "OFFLINE_REPLAY_FROM_OPENEMS_PRELIMINARY"
REPLAY_SEEDS = (0, 1, 2, 3, 4)
REPLAY_SEEDS_2D = tuple(range(20))
REPLAY_POLICIES = ("bo_async", "sobol_fixed", "random_fixed")
REPLAY_BUDGET = 6
REPLAY_WARMUP = 4
THRESHOLD_FRACTION = 0.95
SOURCE_FILES = (
    "scripts/build_slot.m",
    "scripts/compare_slot.m",
    "scripts/evaluate_slot.py",
    "scripts/execution_resources.py",
    "scripts/load_openems.m",
    "scripts/prepare_slot.py",
    "scripts/run_slot.py",
)
HISTORICAL_SEED0_WIDTHS = (2.1, 2.2, 2.0, 2.05, 2.175, 2.15)
HISTORICAL_SEED0_ACQUISITIONS = (
    None,
    None,
    None,
    None,
    -3.879198435548372,
    -43.87667497221489,
)
HISTORICAL_SEED0_PAIRS_2D = (
    (2.2, 0.625),
    (2.2, 0.5),
    (2.4, 0.75),
    (2.0, 0.625),
    (2.4, 0.5),
    (2.1, 0.75),
)
HISTORICAL_SEED0_ACQUISITIONS_2D = (
    None,
    None,
    None,
    None,
    -2.4288235526192774,
    -2.5767904378013955,
)
POLICY_LABELS = {
    "bo_async": "Bayesian optimization",
    "sobol_fixed": "Fixed Sobol",
    "random_fixed": "Random search",
}


def grid_index(value: object) -> int:
    """Map one rail width onto the fixed nine-point grid."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CampaignError("rail width is not a number")
    number = float(value)
    if not math.isfinite(number):
        raise CampaignError("rail width is not finite")
    index = int(round((number - GRID_LOWER) / GRID_STEP))
    if index < 0 or index >= GRID_COUNT:
        raise CampaignError(f"rail width {number} is outside the nine-point grid")
    snapped = GRID_LOWER + index * GRID_STEP
    if abs(snapped - number) > 1e-6:
        raise CampaignError(f"rail width {number} is not on the 0.025 mm grid")
    return index


def canonical_width(index: int) -> float:
    return GRID_LOWER + index * GRID_STEP


def width_index_2d(value: object) -> int:
    return _axis_index(value, WIDTH_2D_LOWER, WIDTH_2D_STEP, WIDTH_2D_COUNT, "rail width")


def gap_index_2d(value: object) -> int:
    return _axis_index(value, GAP_2D_LOWER, GAP_2D_STEP, GAP_2D_COUNT, "slot gap")


def canonical_width_2d(index: int) -> float:
    return WIDTH_2D_LOWER + index * WIDTH_2D_STEP


def canonical_gap_2d(index: int) -> float:
    return GAP_2D_LOWER + index * GAP_2D_STEP


def pair_key(width: object, gap: object) -> int:
    """Map one width/gap pair onto the fixed fifteen-point table."""
    return width_index_2d(width) * GAP_2D_COUNT + gap_index_2d(gap)


def canonical_pair(key: int) -> tuple[float, float]:
    if key < 0 or key >= GRID_2D_COUNT:
        raise CampaignError(f"pair key {key} is outside the fifteen-point grid")
    width = key // GAP_2D_COUNT
    gap = key % GAP_2D_COUNT
    return (canonical_width_2d(width), canonical_gap_2d(gap))


def two_parameter_universe() -> set[tuple[float, float]]:
    return {
        (canonical_width_2d(width), canonical_gap_2d(gap))
        for width in range(WIDTH_2D_COUNT)
        for gap in range(GAP_2D_COUNT)
    }


def accepted_pairs_from_run(run_dir: Path) -> set[tuple[float, float]]:
    """Read accepted width/gap pairs from one campaign journal."""
    accepted = _accepted_journal(run_dir / "campaign", dimension=2)
    return {(parameters[0], parameters[1]) for _value, _candidate, parameters in accepted.values()}


def completion_targets(
    pilot_run: Path,
) -> dict[str, object]:
    """Compute the nine missing pairs and the three fixed collection batches."""
    universe = two_parameter_universe()
    accepted = accepted_pairs_from_run(pilot_run)
    missing = sorted(universe - accepted)
    expected = {
        (2.0, 0.5),
        (2.1, 0.5),
        (2.3, 0.5),
        (2.1, 0.625),
        (2.3, 0.625),
        (2.4, 0.625),
        (2.0, 0.75),
        (2.2, 0.75),
        (2.3, 0.75),
    }
    if set(missing) != expected:
        raise CampaignError(
            "completion difference set does not match the authorized nine pairs: "
            f"{missing}"
        )
    batches = (
        {
            "gap_mm": 0.5,
            "widths_mm": [2.0, 2.1, 2.3],
            "config": "mac_two_parameter_completion_gap_0_5.json",
        },
        {
            "gap_mm": 0.625,
            "widths_mm": [2.1, 2.3, 2.4],
            "config": "mac_two_parameter_completion_gap_0_625.json",
        },
        {
            "gap_mm": 0.75,
            "widths_mm": [2.0, 2.2, 2.3],
            "config": "mac_two_parameter_completion_gap_0_75.json",
        },
    )
    return {
        "accepted_pairs": sorted(accepted),
        "batches": list(batches),
        "missing_pairs": missing,
        "pilot_run": str(pilot_run),
        "universe": sorted(universe),
    }


def build_measured_dataset(
    run_dirs: Sequence[Path],
    out_dir: Path,
    *,
    repo_root: Path,
    schema: str = SCHEMA_WIDTH_1D,
) -> Path:
    """Merge accepted real runs into one measured table. Sources stay unchanged."""
    if out_dir.exists():
        raise FileExistsError(f"{out_dir} already exists")
    if not run_dirs:
        raise CampaignError("measured dataset needs at least one run")
    if schema not in {SCHEMA_WIDTH_1D, SCHEMA_WIDTH_GAP_2D}:
        raise CampaignError(f"unknown measured schema {schema}")
    rows: list[dict[str, object]] = []
    fidelities: list[dict[str, object]] = []
    for run_dir in run_dirs:
        found, fidelity = _run_rows(run_dir, repo_root, schema=schema)
        rows.extend(found)
        fidelities.append(fidelity)
    _require_same_fidelity(fidelities)
    if schema == SCHEMA_WIDTH_1D:
        ordered = _order_width_rows(rows)
        body = _dataset_body(
            schema=schema,
            fidelity=fidelities[0],
            ordered=ordered,
            grid={"grid_mm": [canonical_width(index) for index in range(GRID_COUNT)]},
            statement=(
                "Finite numerical-model measured reference table. "
                "Not validated physical ground truth."
            ),
        )
        out_dir.mkdir(parents=True)
        write_json(out_dir / "dataset.json", body)
        _write_observations(out_dir / "observations.csv", ordered)
        return out_dir
    ordered = _order_pair_rows(rows)
    body = _dataset_body(
        schema=schema,
        fidelity=fidelities[0],
        ordered=ordered,
        grid={
            "gap_mm": [canonical_gap_2d(index) for index in range(GAP_2D_COUNT)],
            "pairs_mm": [list(canonical_pair(key)) for key in range(GRID_2D_COUNT)],
            "width_mm": [canonical_width_2d(index) for index in range(WIDTH_2D_COUNT)],
        },
        statement=(
            "Preliminary finite numerical-model table, not physical ground truth. "
            "Fifteen width/gap pairs from matched openEMS preliminary evaluations."
        ),
    )
    out_dir.mkdir(parents=True)
    write_json(out_dir / "dataset.json", body)
    _write_observations_2d(out_dir / "observations.csv", ordered)
    return out_dir


def load_dataset(path: Path) -> dict[str, object]:
    """Read a dataset and refuse a digest that no longer matches its contents."""
    document = _object(read_json(path), "dataset")
    recorded = document.get("dataset_digest")
    body: dict[str, object] = {}
    for key, value in document.items():
        if key != "dataset_digest":
            body[key] = value
    if recorded != sha256_json(body):
        raise CampaignError("dataset digest does not match the measured table")
    schema = document.get("schema", SCHEMA_WIDTH_1D)
    observations = document.get("observations")
    if isinstance(observations, list):
        observation_count = len(cast(list[object], observations))
    else:
        observation_count = 0
    if schema == SCHEMA_WIDTH_GAP_2D:
        if observation_count != GRID_2D_COUNT:
            raise CampaignError("dataset does not contain the fifteen-point grid")
    elif observation_count != GRID_COUNT:
        raise CampaignError("dataset does not contain the nine-point grid")
    return document


def replay_measured_benchmark(
    dataset_path: Path,
    out_dir: Path,
    *,
    collection_metadata: Path | None = None,
) -> Path:
    """Replay three policies on the measured table. This does not call a solver."""
    if out_dir.exists():
        raise FileExistsError(f"{out_dir} already exists")
    dataset = load_dataset(dataset_path)
    metadata = load_collection_metadata(dataset, collection_metadata, beside=dataset_path.parent)
    host_started, cpu_started = time.perf_counter(), time.process_time()
    schema = str(dataset.get("schema", SCHEMA_WIDTH_1D))
    answers = _answer_table(dataset)
    fidelity = _object(dataset.get("fidelity"), "fidelity")
    seeds = REPLAY_SEEDS_2D if schema == SCHEMA_WIDTH_GAP_2D else REPLAY_SEEDS
    if schema == SCHEMA_WIDTH_GAP_2D and (not seeds or seeds[0] != 0):
        raise CampaignError("seed 0 must be replayed first")
    out_dir.mkdir(parents=True)
    (out_dir / "campaigns").mkdir()
    write_json(out_dir / "dataset.json", dataset)
    if metadata is not None:
        write_json(out_dir / "collection_metadata.json", metadata)
    campaigns: list[dict[str, object]] = []
    for seed in seeds:
        seed_rows: list[dict[str, object]] = []
        for policy in REPLAY_POLICIES:
            row = _replay_campaign(
                out_dir / "campaigns" / f"{policy}-seed-{seed}",
                policy=policy,
                seed=seed,
                answers=answers,
                fidelity=fidelity,
                schema=schema,
            )
            seed_rows.append(row)
            campaigns.append(row)
            if schema == SCHEMA_WIDTH_GAP_2D and seed == 0 and policy == "bo_async":
                scored = [_score_campaign(row, _dataset_maximum(dataset), schema=schema)]
                _require_seed0_gate(scored, out_dir, campaigns, dataset)
        digests = {str(row["pool_digest"]) for row in seed_rows}
        if schema == SCHEMA_WIDTH_GAP_2D:
            warmups = {str(row["warmup_parameters"]) for row in seed_rows}
        else:
            warmups = {str(row["warmup_widths_mm"]) for row in seed_rows}
        if len(digests) != 1 or len(warmups) != 1:
            raise CampaignError(f"seed {seed} does not share one pool and warmup")
        if schema == SCHEMA_WIDTH_GAP_2D:
            raw_pairs = cast(list[object], seed_rows[0]["pool_pairs_mm"])
            covered = {
                pair_key(
                    cast(list[object], item)[0],
                    cast(list[object], item)[1],
                )
                for item in raw_pairs
            }
            if covered != set(range(GRID_2D_COUNT)):
                raise CampaignError("a replay seed does not cover the same fifteen coordinates")
        else:
            raw_widths = cast(list[object], seed_rows[0]["pool_widths_mm"])
            covered = {grid_index(_finite(item, "pool width")) for item in raw_widths}
            if covered != set(range(GRID_COUNT)):
                raise CampaignError("a replay seed does not cover the same nine coordinates")
    complete = [row for row in campaigns if row.get("complete") is True]
    logical = sum(len(cast(list[object], row["steps"])) for row in campaigns)
    traces = {
        "campaigns": campaigns,
        "complete_campaigns": len(complete),
        "dataset_digest": dataset["dataset_digest"],
        "incomplete_campaigns": len(campaigns) - len(complete),
        "logical_evaluations": logical,
        "real_solver_calls": 0,
        "schema": schema,
    }
    write_json(out_dir / "traces.json", traces)
    note = (
        "Twenty seeds reorder one measured fifteen-point table. "
        "They are not independent physical repeats."
        if schema == SCHEMA_WIDTH_GAP_2D
        else ("Five seeds reorder one measured table. They are not independent physical repeats.")
    )
    write_json(
        out_dir / "manifest.json",
        {
            "budget": REPLAY_BUDGET,
            "campaigns": len(campaigns),
            "complete_campaigns": len(complete),
            "concurrency": 1,
            "dataset_digest": dataset["dataset_digest"],
            "incomplete_campaigns": len(campaigns) - len(complete),
            "label": REPLAY_ORIGIN,
            "logical_evaluations": logical,
            "note": note,
            "policies": list(REPLAY_POLICIES),
            "real_solver_calls": 0,
            "schema": schema,
            "seeds": list(seeds),
            "solver_ran": False,
            "replay_host_wall_seconds": time.perf_counter() - host_started,
            "replay_host_cpu_seconds": time.process_time() - cpu_started,
            "warmup": REPLAY_WARMUP,
        },
    )
    return out_dir


def write_replay_report(
    study_dir: Path,
    out_dir: Path,
    *,
    collection_metadata: Path | None = None,
) -> Path:
    """Recompute the comparison from the stored traces. This does not refit a model."""
    if out_dir.exists() and any(out_dir.iterdir()):
        raise FileExistsError(f"{out_dir} already contains a report")
    dataset = load_dataset(study_dir / "dataset.json")
    metadata = load_collection_metadata(dataset, collection_metadata, beside=study_dir)
    traces = _object(read_json(study_dir / "traces.json"), "traces")
    if traces.get("dataset_digest") != dataset.get("dataset_digest"):
        raise CampaignError("replay traces are not bound to this dataset")
    schema = str(dataset.get("schema", SCHEMA_WIDTH_1D))
    maximum = _dataset_maximum(dataset)
    campaigns = [
        _object(item, "campaign trace") for item in cast(list[object], traces.get("campaigns"))
    ]
    scored = [_score_campaign(row, maximum, schema=schema) for row in campaigns]
    complete = [row for row in scored if row.get("complete") is True]
    if schema == SCHEMA_WIDTH_GAP_2D:
        _require_seed0_gate(scored, out_dir, campaigns, dataset)
    out_dir.mkdir(parents=True, exist_ok=True)
    _write_summary(out_dir / "summary.csv", complete, schema=schema)
    _write_per_seed(out_dir / "per_seed.csv", scored, schema=schema)
    _write_comparison_plots(out_dir, complete, schema=schema)
    if schema == SCHEMA_WIDTH_GAP_2D:
        _write_grid_plot(out_dir / "measured-grid.png", dataset)
    seed0 = _seed0_status(scored, schema=schema)
    (out_dir / "report.md").write_text(
        _markdown(dataset, traces, scored, maximum, seed0, schema=schema)
        + _report_details(dataset, scored, maximum, metadata, study_dir, out_dir),
        encoding="utf-8",
    )
    return out_dir


def _require_seed0_gate(
    scored: Sequence[Mapping[str, object]],
    out_dir: Path,
    campaigns: Sequence[Mapping[str, object]],
    dataset: Mapping[str, object],
) -> None:
    seed0 = _seed0_status(scored, schema=SCHEMA_WIDTH_GAP_2D)
    complete = any(
        row.get("seed") == 0 and row.get("policy") == "bo_async" and row.get("complete") is True
        for row in scored
    )
    if complete and seed0.get("matches_historical_trial") is True:
        return
    diagnostic = {
        "status": "gate_failed" if complete else "incomplete",
        "seed0": seed0,
        "dataset_digest": dataset["dataset_digest"],
        "campaigns": list(campaigns),
        "real_solver_calls": 0,
    }
    write_json(out_dir / "gate_diagnostic.json", diagnostic)
    raise CampaignError("seed 0 historical order/utility gate failed or incomplete")


def best_path(values: Sequence[float]) -> list[float]:
    best: list[float] = []
    current: float | None = None
    for value in values:
        current = value if current is None else max(current, value)
        best.append(current)
    return best


def evaluations_to_threshold(path: Sequence[float], threshold: float) -> int | None:
    for index, value in enumerate(path, start=1):
        if value >= threshold:
            return index
    return None


def _run_rows(
    run_dir: Path,
    repo_root: Path,
    *,
    schema: str,
) -> tuple[list[dict[str, object]], dict[str, object]]:
    identity = _object(read_json(run_dir / "execution" / "identity.json"), "identity")
    if identity.get("data_origin") != "OPENEMS_PRELIMINARY":
        raise CampaignError(
            f"{run_dir} data_origin is not OPENEMS_PRELIMINARY"
        )
    config = _object(read_json(run_dir / "campaign" / "config.json"), "campaign config")
    dimension = 2 if schema == SCHEMA_WIDTH_GAP_2D else 1
    accepted = _accepted_journal(run_dir / "campaign", dimension=dimension)
    if schema == SCHEMA_WIDTH_GAP_2D:
        _verify_run_evidence(run_dir, identity, config)
    fidelity = _fidelity(identity, config)
    if schema == SCHEMA_WIDTH_GAP_2D:
        for key in ("case_timeout", "reference_timeout", "silicon_timeout"):
            fidelity[key] = identity[key]
    rows: list[dict[str, object]] = []
    for request_id, journal in accepted.items():
        evaluation = _accepted_evaluation(run_dir, request_id)
        result = _object(read_json(evaluation / "result.json"), "result")
        row, signature, version = _measurement(
            run_dir,
            repo_root,
            identity,
            request_id,
            journal,
            evaluation,
            result,
            schema=schema,
        )
        fidelity.setdefault("input_signature", signature)
        fidelity.setdefault("solver_version", version)
        if fidelity["input_signature"] != signature:
            raise CampaignError(f"{request_id} input fidelity differs")
        if fidelity["solver_version"] != version:
            raise CampaignError(f"{request_id} solver version differs")
        rows.append(row)
    if not rows:
        raise CampaignError(f"{run_dir} has no accepted measured evaluation")
    return rows, fidelity


def _measurement(
    run_dir: Path,
    repo_root: Path,
    identity: Mapping[str, object],
    request_id: str,
    journal: tuple[float, str, tuple[float, ...]],
    evaluation: Path,
    result: Mapping[str, object],
    *,
    schema: str,
) -> tuple[dict[str, object], str, str]:
    if result.get("status") != "completed_preliminary":
        raise CampaignError(f"{request_id} status is not completed_preliminary")
    if result.get("optimization_ready") is not False:
        raise CampaignError(f"{request_id} sets optimization_ready")
    objective = _object(result.get("objective"), f"{request_id} objective")
    if (
        objective.get("name") != "mean_field_enhancement"
        or objective.get("direction") != "maximize"
        or objective.get("units") != "dimensionless"
    ):
        raise CampaignError(f"{request_id} objective name, direction, or units differ")
    value = _finite(objective.get("value"), f"{request_id} objective")
    if value != journal[0]:
        raise CampaignError(f"{request_id} journal objective does not match the result")
    metrics = _object(result.get("metrics"), f"{request_id} metrics")
    if metrics.get("mean_field_enhancement") != value:
        raise CampaignError(f"{request_id} metrics do not match the objective")
    problem = artifact_problem(evaluation / "result.json", evaluation)
    if problem is not None:
        raise CampaignError(f"{request_id} {problem}")
    _require_cases(result, _as_int(identity.get("threads"), "threads"))
    observed = _object(result.get("input"), f"{request_id} input")
    geometry = _object(observed.get("geometry"), "geometry")
    width = _finite(geometry.get("rail_width_mm"), "rail_width_mm")
    duration = _finite(result.get("evaluation_wall_seconds"), "evaluation_wall_seconds")
    if duration <= 0:
        raise CampaignError(f"{request_id} duration is not positive")
    version = _solver_version(evaluation / "reference" / "solver.log")
    if schema == SCHEMA_WIDTH_GAP_2D:
        _verify_measurement_evidence(run_dir, identity, request_id, evaluation, journal)
        gap = _finite(geometry.get("slot_gap_mm"), "slot_gap_mm")
        key = pair_key(width, gap)
        journal_key = pair_key(journal[2][0], journal[2][1])
        if key != journal_key:
            raise CampaignError(f"{request_id} result coordinates do not match the journal")
        sampling = result.get("sampling")
        if not isinstance(sampling, dict):
            raise CampaignError(f"{request_id} sampling ROI is missing")
        row = {
            "attempt": evaluation.parent.name,
            "candidate_id": journal[1],
            "duration_seconds": duration,
            "ey_mean_enhancement": _optional_metric(metrics, "ey_mean_enhancement"),
            "field_cv": _finite(metrics.get("field_cv"), "field_cv"),
            "gap_mm": canonical_gap_2d(gap_index_2d(gap)),
            "grid_key": key,
            "input_sha256": sha256_file(evaluation / "input.json"),
            "objective": value,
            "peak_over_reference_mean": _optional_metric(metrics, "peak_over_reference_mean"),
            "recorded_gap_mm": gap,
            "recorded_width_mm": width,
            "request_id": request_id,
            "result_sha256": sha256_file(evaluation / "result.json"),
            "sampling_roi": cast(dict[str, object], sampling),
            "source_run": _relative(run_dir, repo_root),
            "source_sha256": identity.get("source_sha256"),
            "width_mm": canonical_width_2d(width_index_2d(width)),
        }
        return row, _input_signature(observed, pop=("rail_width_mm", "slot_gap_mm")), version
    index = grid_index(width)
    if grid_index(journal[2][0]) != index:
        raise CampaignError(f"{request_id} result width does not match the journal")
    row = {
        "attempt": evaluation.parent.name,
        "candidate_id": journal[1],
        "duration_seconds": duration,
        "field_cv": _finite(metrics.get("field_cv"), "field_cv"),
        "grid_index": index,
        "input_sha256": sha256_file(evaluation / "input.json"),
        "recorded_width_mm": width,
        "request_id": request_id,
        "result_sha256": sha256_file(evaluation / "result.json"),
        "source_run": _relative(run_dir, repo_root),
        "source_sha256": identity.get("source_sha256"),
        "width_mm": canonical_width(index),
        "objective": value,
    }
    return row, _input_signature(observed, pop=("rail_width_mm",)), version


def _accepted_journal(
    campaign: Path,
    *,
    dimension: int,
) -> dict[str, tuple[float, str, tuple[float, ...]]]:
    requests: dict[str, dict[str, object]] = {}
    accepted: dict[str, tuple[float, str, tuple[float, ...]]] = {}
    for event in read_events(campaign):
        if event.get("type") == "reserved":
            payload = _object(event.get("payload"), "reserved payload")
            request = _object(payload.get("request"), "request")
            requests[str(request.get("request_id"))] = request
        elif event.get("type") == "result":
            payload = _object(event.get("payload"), "result payload")
            if payload.get("kind") != "accept":
                continue
            request_id = str(payload.get("request_id"))
            request = requests.get(request_id)
            if request is None:
                raise CampaignError(f"{request_id} was accepted without a reservation")
            if request_id in accepted:
                raise CampaignError(f"duplicate accept for {request_id}")
            value = _finite(payload.get("objective_value"), "journal objective")
            parameters = tuple(
                _finite(item, "parameter")
                for item in cast(list[object], request.get("parameter_values"))
            )
            if len(parameters) != dimension:
                if dimension == 1:
                    raise CampaignError(f"{request_id} is not a one-dimensional width")
                raise CampaignError(f"{request_id} is not a two-dimensional width/gap pair")
            accepted[request_id] = (value, str(request.get("candidate_id")), parameters)
    return accepted


def _accepted_evaluation(run_dir: Path, request_id: str) -> Path:
    matches: list[Path] = []
    case_dir = run_dir / "execution" / "cases" / request_id
    for result_path in sorted(case_dir.glob("attempt-*/evaluation/result.json")):
        try:
            document = _object(read_json(result_path), "result")
        except (OSError, CampaignError):
            continue
        if document.get("status") == "completed_preliminary":
            matches.append(result_path.parent)
    if len(matches) != 1:
        raise CampaignError(f"{request_id} does not have one matching measured attempt")
    return matches[0]


def _verify_run_evidence(
    run_dir: Path,
    identity: Mapping[str, object],
    config: Mapping[str, object],
) -> None:
    """Validate each frozen execution before comparing fidelity across runs."""
    execution = run_dir / "execution"
    if identity.get("backend") == "singularity":
        raise CampaignError(
            "Singularity measured import is unsupported: SIF/process evidence validation "
            "is required; use integration-report for this execution"
        )
    if (
        identity.get("identity_version"),
        identity.get("backend"),
        identity.get("execution_kind"),
    ) != (2, "docker", "evaluator"):
        raise CampaignError("unsupported measured execution identity")
    if sha256_json(dict(config)) != identity.get("config_digest"):
        raise CampaignError("campaign config digest differs")
    baseline = _object(read_json(execution / "baseline.json"), "frozen baseline")
    if sha256_json(baseline) != identity.get("baseline_sha256"):
        raise CampaignError("frozen baseline digest differs")
    manifest = source_manifest(run_dir / "source", "evaluator")
    if manifest != identity.get("source_manifest") or aggregate_source_digest(
        manifest
    ) != identity.get("source_sha256"):
        raise CampaignError("frozen source manifest or aggregate differs")
    settings = _object(
        _object(read_json(execution / "state.json"), "state").get("settings"), "settings"
    )
    resources = _object(config.get("resources"), "resources")
    for key, resource in (
        ("threads", "threads_per_evaluation"),
        ("cpu_budget", "cpu_budget"),
        ("memory", "memory"),
        ("workers", "workers"),
        ("case_timeout", "case_timeout_seconds"),
        ("reference_timeout", "reference_timeout_seconds"),
        ("silicon_timeout", "silicon_timeout_seconds"),
    ):
        value = identity.get(key)
        if value is None or value != settings.get(key) or value != resources.get(resource):
            raise CampaignError(f"{key} differs between identity, settings and campaign")
    if (
        identity.get("cpus") != identity.get("threads")
        or identity.get("omp_threads") != identity.get("threads")
        or resources.get("timeout_seconds") != identity.get("case_timeout")
        or _object(baseline.get("numerics"), "numerics").get("threads") != identity.get("threads")
    ):
        raise CampaignError("CPU/thread or timeout evidence differs")


def _verify_measurement_evidence(
    run_dir: Path,
    identity: Mapping[str, object],
    request_id: str,
    evaluation: Path,
    journal: tuple[float, str, tuple[float, ...]],
) -> None:
    directory = evaluation.parent
    terminal = _object(read_json(directory / "daemon_terminal.json"), "daemon terminal")
    dispatch = _object(read_json(directory / "dispatch.json"), "dispatch")
    attempt = _object(read_json(directory / "attempt.json"), "attempt")
    for key, expected in (
        ("execution_id", identity.get("execution_id")),
        ("request_id", request_id),
        ("attempt", directory.name),
    ):
        if not expected or terminal.get(key) != expected or dispatch.get(key) != expected:
            raise CampaignError(f"{request_id} daemon/dispatch {key} differs")
    container = terminal.get("container_id")
    if (
        not isinstance(container, str)
        or not container
        or dispatch.get("container_id") != container
        or attempt.get("container_id") != container
    ):
        raise CampaignError(f"{request_id} container identity differs")
    for record in (terminal, attempt):
        if (
            record.get("status") != "completed"
            or type(record.get("container_exit")) is not int
            or record.get("container_exit") != 0
            or record.get("log_status") != "collected"
            or record.get("error")
            or record.get("log_error")
        ):
            raise CampaignError(f"{request_id} daemon/attempt is not a normal logged exit 0")
    bridge = _object(read_json(run_dir / "execution" / "bridge.json"), "bridge")
    record = _object(_object(bridge.get("requests"), "requests").get(request_id), "reservation")
    request = _object(record.get("request"), "request")
    reserved = next(
        (
            _object(_object(event.get("payload"), "payload").get("request"), "request")
            for event in read_events(run_dir / "campaign")
            if event.get("type") == "reserved"
            and _object(_object(event.get("payload"), "payload").get("request"), "request").get(
                "request_id"
            )
            == request_id
        ),
        dict[str, object](),
    )
    if (
        not request
        or any(reserved.get(key) != value for key, value in request.items())
        or request.get("candidate_id") != journal[1]
        or tuple(cast(list[float], request.get("parameter_values"))) != journal[2]
    ):
        raise CampaignError(f"{request_id} bridge reservation differs from journal")
    config = _object(read_json(run_dir / "campaign" / "config.json"), "config")
    if request.get("resources") != config.get("resources"):
        raise CampaignError(f"{request_id} dispatched resources differ")
    state = _object(read_json(run_dir / "execution" / "state.json"), "state")
    tasks = [_object(item, "task") for item in cast(list[object], state.get("tasks"))]
    task = next((item for item in tasks if item.get("id") == request_id), dict[str, object]())
    attempts = [_object(item, "attempt") for item in cast(list[object], task.get("attempts", []))]
    recorded_attempt = next(
        (item for item in attempts if Path(str(item.get("directory"))).name == directory.name),
        dict[str, object](),
    )
    if task.get("status") != "completed" or any(
        recorded_attempt.get(key) != attempt.get(key)
        for key in ("container_id", "container_exit", "status", "log_status", "backend")
    ):
        raise CampaignError(f"{request_id} execution state differs from attempt")
    frozen_path = run_dir / "execution" / "inputs" / f"{request_id}.json"
    digest = record.get("input_sha256")
    if not digest or sha256_file(frozen_path) != digest or dispatch.get("input_sha256") != digest:
        raise CampaignError(f"{request_id} frozen input/dispatch digest differs")
    labels = execution_labels(identity, request_id, directory.name, str(digest))
    if (
        dispatch.get("labels") != labels
        or dispatch.get("campaign_id") != identity.get("campaign_id")
        or dispatch.get("image_id") != identity.get("image_id")
        or dispatch.get("started") is not True
    ):
        raise CampaignError(f"{request_id} dispatch identity differs")
    baseline = _object(read_json(run_dir / "execution" / "baseline.json"), "baseline")
    updates: dict[str, float] = dict(zip(("rail_width_mm", "slot_gap_mm"), journal[2], strict=True))
    expected = freeze_input(baseline, updates, _as_int(identity.get("threads"), "threads"))
    frozen = _object(read_json(frozen_path), "frozen input")
    if frozen != expected or read_json(evaluation / "input.json") != frozen:
        raise CampaignError(f"{request_id} evaluation/frozen input differs")
    parsed = parse_evaluator_result(
        evaluation / "result.json", frozen, _as_int(identity.get("threads"), "threads")
    )
    if parsed.get("kind") != "success":
        raise CampaignError(f"{request_id} {parsed.get('reason')}")


def _fidelity(identity: Mapping[str, object], config: Mapping[str, object]) -> dict[str, object]:
    manifest = _object(identity.get("source_manifest"), "source manifest")
    missing = [name for name in SOURCE_FILES if name not in manifest]
    if missing:
        raise CampaignError(f"source manifest is missing {missing[0]}")
    bo = _object(config.get("bo"), "bo")
    return {
        "baseline_sha256": _text(identity.get("baseline_sha256"), "baseline_sha256"),
        "bo": {
            "chunk_size": _as_int(bo.get("chunk_size"), "chunk_size"),
            "fit_maxiter": _as_int(bo.get("fit_maxiter"), "fit_maxiter"),
            "mc_samples": _as_int(bo.get("mc_samples"), "mc_samples"),
            "torch_threads": _as_int(bo.get("torch_threads"), "torch_threads"),
        },
        "cpus": _as_int(identity.get("cpus"), "cpus"),
        "data_origin": "OPENEMS_PRELIMINARY",
        "image_id": _text(identity.get("image_id"), "image_id"),
        "memory": _text(identity.get("memory"), "memory"),
        "objective_definition": _text(config.get("objective_definition"), "objective_definition"),
        "objective_name": _text(config.get("objective_name"), "objective_name"),
        "source_manifest": {name: _text(manifest.get(name), name) for name in SOURCE_FILES},
        "source_sha256": _text(identity.get("source_sha256"), "source_sha256"),
        "threads": _as_int(identity.get("threads"), "threads"),
    }


def _require_same_fidelity(fidelities: Sequence[Mapping[str, object]]) -> None:
    first = fidelities[0]
    for item in fidelities[1:]:
        for key, value in first.items():
            if dumps(value) != dumps(item.get(key)):
                raise CampaignError(f"{key} differs")


def _require_cases(result: Mapping[str, object], threads: int) -> None:
    cases = _object(result.get("cases"), "cases")
    for mode in ("reference", "silicon"):
        record = _object(cases.get(mode), f"{mode} case")
        if record.get("logged_stopping_check_passed") is not True:
            raise CampaignError(f"{mode} stopping check is not true")
        if record.get("solver_exit_code") != 0:
            raise CampaignError(f"{mode} solver exit code is not 0")
        if record.get("threads") != threads:
            raise CampaignError(f"{mode} threads differ")


def _input_signature(document: Mapping[str, object], *, pop: Sequence[str]) -> str:
    cloned = cast(dict[str, object], json_copy(document))
    geometry = cloned.get("geometry")
    if isinstance(geometry, dict):
        body = cast(dict[str, object], geometry)
        for name in pop:
            body.pop(name, None)
    return sha256_json(cloned)


def _solver_version(path: Path) -> str:
    if not path.is_file() or path.stat().st_size <= 0:
        raise CampaignError("reference solver log is missing or empty")
    match = re.search(r"version v([0-9.]+)", path.read_text(encoding="utf-8", errors="replace"))
    if match is None:
        raise CampaignError("solver version is not recorded")
    return match.group(1)


def _replay_campaign(
    campaign_dir: Path,
    *,
    policy: str,
    seed: int,
    answers: Mapping[int, tuple[float, float]],
    fidelity: Mapping[str, object],
    schema: str,
) -> dict[str, object]:
    campaign = create_campaign(
        _replay_config(policy, seed, fidelity, schema=schema),
        campaign_dir,
    )
    revealed: list[int] = []
    steps: list[dict[str, object]] = []
    pause_reason: str | None = None
    for step in range(1, REPLAY_BUDGET + 1):
        try:
            batch = ask(campaign, 1)
        except ModelFitError as exc:
            pause_reason = str(exc)
            break
        if not batch:
            pause_reason = "ask returned no request"
            break
        request = batch[0]
        stored = _stored_request(campaign_dir, str(request["request_id"]))
        metadata = _object(stored.get("selection_metadata"), "selection metadata")
        seen = metadata.get("observations")
        if seen != step - 1:
            raise CampaignError("selector saw a different number of revealed observations")
        if metadata.get("pending_ids") not in ([], ()):
            raise CampaignError("selector saw a pending candidate before its score was revealed")
        parameters = cast(list[object], request["parameter_values"])
        if schema == SCHEMA_WIDTH_GAP_2D:
            if len(parameters) != 2:
                raise CampaignError("selector did not return a width/gap pair")
            width = _finite(parameters[0], "selected width")
            gap = _finite(parameters[1], "selected gap")
            index = pair_key(width, gap)
            label = {
                "gap_mm": canonical_gap_2d(gap_index_2d(gap)),
                "width_mm": canonical_width_2d(width_index_2d(width)),
            }
        else:
            width = _finite(parameters[0], "selected width")
            index = grid_index(width)
            label = {"width_mm": canonical_width(index)}
        if index in revealed:
            raise CampaignError("selector repeated a revealed candidate")
        objective, duration = answers[index]
        told = tell(campaign, _replay_envelope(request, objective))
        if told.get("kind") != "accept":
            raise CampaignError("offline measured answer was not accepted")
        revealed.append(index)
        step_row: dict[str, object] = {
            "acquisition": stored.get("acquisition"),
            "candidate_id": request["candidate_id"],
            "duration_seconds": duration,
            "k": step,
            "objective": objective,
            "observations_before": seen,
            "selection_reason": stored.get("selection_reason"),
        }
        step_row.update(label)
        steps.append(step_row)
    pool = _object(read_json(campaign_dir / "pool.json"), "pool")
    provenance = _object(read_json(campaign_dir / "provenance.json"), "provenance")
    complete = len(steps) == REPLAY_BUDGET and pause_reason is None
    if schema == SCHEMA_WIDTH_GAP_2D:
        pairs: list[list[float]] = []
        for item in cast(list[object], pool.get("candidates")):
            values = cast(list[object], _object(item, "candidate").get("parameters"))
            width = _finite(values[0], "pool width")
            gap = _finite(values[1], "pool gap")
            pairs.append(list(canonical_pair(pair_key(width, gap))))
        warmup = [
            {
                "gap_mm": _finite(item.get("gap_mm"), "warmup gap"),
                "width_mm": _finite(item.get("width_mm"), "warmup width"),
            }
            for item in steps[: min(REPLAY_WARMUP, len(steps))]
        ]
        return {
            "complete": complete,
            "pause_reason": pause_reason,
            "policy": policy,
            "pool_digest": provenance.get("table_digest"),
            "pool_pairs_mm": pairs,
            "seed": seed,
            "steps": steps,
            "warmup_parameters": warmup,
        }
    widths = [
        canonical_width(grid_index(_finite(
            cast(list[object], _object(item, "candidate").get("parameters"))[0],
            "pool width",
        )))
        for item in cast(list[object], pool.get("candidates"))
    ]
    warmup = [
        _finite(item.get("width_mm"), "warmup width")
        for item in steps[: min(REPLAY_WARMUP, len(steps))]
    ]
    return {
        "complete": complete,
        "pause_reason": pause_reason,
        "policy": policy,
        "pool_digest": provenance.get("table_digest"),
        "pool_widths_mm": widths,
        "seed": seed,
        "steps": steps,
        "warmup_widths_mm": warmup,
    }


def _replay_config(
    policy: str,
    seed: int,
    fidelity: Mapping[str, object],
    *,
    schema: str,
) -> dict[str, object]:
    bo = _object(fidelity.get("bo"), "bo")
    if schema == SCHEMA_WIDTH_GAP_2D:
        domain = {
            "approved": True,
            "variables": [
                {
                    "lower": WIDTH_2D_LOWER,
                    "name": "rail_width_mm",
                    "step": WIDTH_2D_STEP,
                    "unit": "mm",
                    "upper": WIDTH_2D_LOWER + (WIDTH_2D_COUNT - 1) * WIDTH_2D_STEP,
                },
                {
                    "lower": GAP_2D_LOWER,
                    "name": "slot_gap_mm",
                    "step": GAP_2D_STEP,
                    "unit": "mm",
                    "upper": GAP_2D_LOWER + (GAP_2D_COUNT - 1) * GAP_2D_STEP,
                },
            ],
        }
        pool_size = GRID_2D_COUNT
    else:
        domain = {
            "approved": True,
            "variables": [{
                "lower": GRID_LOWER,
                "name": "rail_width_mm",
                "step": GRID_STEP,
                "unit": "mm",
                "upper": GRID_LOWER + (GRID_COUNT - 1) * GRID_STEP,
            }],
        }
        pool_size = GRID_COUNT
    return {
        "allow_preliminary_optimization": True,
        "approved": True,
        "bo": dict(bo),
        "budget": REPLAY_BUDGET,
        "campaign_id": f"offline-replay-{policy}-seed-{seed}",
        "concurrency": 1,
        "data_class": "OPENEMS_PRELIMINARY",
        "domain": domain,
        "environment_profile": {"real_execution_enabled": False},
        "evaluator": "manual",
        "notes": (
            f"{REPLAY_ORIGIN}. Answers are revealed only after ask. "
            "solver_ran=false. This is not a new openEMS simulation."
        ),
        "objective_definition": fidelity["objective_definition"],
        "objective_name": "mean_field_enhancement",
        "on_model_error": "pause",
        "policy": policy,
        "pool_size": pool_size,
        "schema_version": 1,
        "seed": seed,
        "warmup": REPLAY_WARMUP,
    }


def _replay_envelope(request: Mapping[str, object], value: float) -> dict[str, object]:
    return {
        "auxiliary": {
            "data_origin": REPLAY_ORIGIN,
            "physically_validated": False,
        },
        "campaign_id": request["campaign_id"],
        "candidate_id": request["candidate_id"],
        "config_digest": request["config_digest"],
        "data_class": "OPENEMS_PRELIMINARY",
        "data_origin": REPLAY_ORIGIN,
        "input_digest": request["input_digest"],
        "objective_definition": request["objective_definition"],
        "objective_name": request["objective_name"],
        "objective_value": value,
        "optimization_ready": False,
        "parameters": request["parameters"],
        "physically_validated": False,
        "request_id": request["request_id"],
        "schema_version": 1,
        "status": "completed",
        "timestamps": {"clock": "unknown", "completed": None, "started": None},
    }


def _stored_request(campaign: Path, request_id: str) -> dict[str, object]:
    for event in read_events(campaign):
        if event.get("type") != "reserved":
            continue
        payload = _object(event.get("payload"), "reserved payload")
        request = _object(payload.get("request"), "request")
        if request.get("request_id") == request_id:
            return request
    raise CampaignError(f"{request_id} is missing from the replay journal")


def _answer_table(dataset: Mapping[str, object]) -> dict[int, tuple[float, float]]:
    answers: dict[int, tuple[float, float]] = {}
    schema = str(dataset.get("schema", SCHEMA_WIDTH_1D))
    for item in cast(list[object], dataset.get("observations")):
        row = _object(item, "observation")
        if schema == SCHEMA_WIDTH_GAP_2D:
            index = _as_int(row.get("grid_key"), "grid_key")
        else:
            index = _as_int(row.get("grid_index"), "grid_index")
        answers[index] = (
            _finite(row.get("objective"), "objective"),
            _finite(row.get("duration_seconds"), "duration"),
        )
    expected = set(range(GRID_2D_COUNT if schema == SCHEMA_WIDTH_GAP_2D else GRID_COUNT))
    if set(answers) != expected:
        if schema == SCHEMA_WIDTH_GAP_2D:
            raise CampaignError("dataset answers do not cover the fifteen-point grid")
        raise CampaignError("dataset answers do not cover the nine-point grid")
    return answers


def _score_campaign(
    row: Mapping[str, object],
    maximum: float,
    *,
    schema: str,
) -> dict[str, object]:
    steps = [_object(item, "step") for item in cast(list[object], row.get("steps"))]
    if "complete" in row:
        complete = row.get("complete") is True and len(steps) == REPLAY_BUDGET
    else:
        complete = len(steps) == REPLAY_BUDGET
    values = [_finite(step.get("objective"), "objective") for step in steps]
    path = best_path(values)
    threshold = THRESHOLD_FRACTION * maximum
    hit = evaluations_to_threshold(path, threshold) if path else None
    if complete:
        best_warmup = path[REPLAY_WARMUP - 1]
        best_final = path[-1]
        improvement: float | None = best_final - best_warmup
        regret: float | None = maximum - best_final
        found_max = best_final >= maximum - 1e-12
    else:
        best_warmup = path[REPLAY_WARMUP - 1] if len(path) >= REPLAY_WARMUP else None
        best_final = path[-1] if path else None
        improvement = None
        regret = None
        found_max = False
    scored: dict[str, object] = {
        "acquisitions": [step.get("acquisition") for step in steps],
        "best_at_6": best_final,
        "best_path": path,
        "complete": complete,
        "evaluations_to_95": hit if complete else None,
        "found_table_max": found_max if complete else False,
        "pause_reason": row.get("pause_reason"),
        "policy": row.get("policy"),
        "pool_digest": row.get("pool_digest"),
        "post_warmup_improvement": improvement,
        "recorded_duration_seconds": sum(
            _finite(step.get("duration_seconds"), "duration") for step in steps
        ),
        "regret_at_6": regret,
        "regret_path": [maximum - value for value in path],
        "seed": row.get("seed"),
        "selection_reasons": [step.get("selection_reason") for step in steps],
        "threshold_status": (
            "reached" if complete and hit is not None
            else ("not_reached" if complete else "incomplete")
        ),
        "warmup_reached": bool(complete and hit is not None and hit <= REPLAY_WARMUP),
    }
    if schema == SCHEMA_WIDTH_GAP_2D:
        scored["pairs_mm"] = [
            {
                "gap_mm": step.get("gap_mm"),
                "width_mm": step.get("width_mm"),
            }
            for step in steps
        ]
        scored["warmup_parameters"] = row.get("warmup_parameters")
    else:
        scored["warmup_widths_mm"] = row.get("warmup_widths_mm")
        scored["widths_mm"] = [step.get("width_mm") for step in steps]
    return scored


def _dataset_maximum(dataset: Mapping[str, object]) -> float:
    values = [
        _finite(_object(item, "observation").get("objective"), "objective")
        for item in cast(list[object], dataset.get("observations"))
    ]
    return max(values)


def _seed0_status(
    rows: Sequence[Mapping[str, object]],
    *,
    schema: str,
) -> dict[str, object]:
    match = [
        row for row in rows
        if row.get("policy") == "bo_async" and row.get("seed") == 0
    ]
    if len(match) != 1:
        return {"compared": False, "matches_historical_trial": False}
    row = match[0]
    acquisitions = list(cast(list[object], row.get("acquisitions")))
    if schema == SCHEMA_WIDTH_GAP_2D:
        raw_pairs = cast(list[object], row.get("pairs_mm"))
        pairs = [
            (
                _finite(cast(dict[str, object], item).get("width_mm"), "width"),
                _finite(cast(dict[str, object], item).get("gap_mm"), "gap"),
            )
            for item in raw_pairs
        ]
        expected = list(HISTORICAL_SEED0_PAIRS_2D)
        utilities = HISTORICAL_SEED0_ACQUISITIONS_2D
        utilities_match = _utilities_match(acquisitions, utilities)
        return {
            "acquisitions": acquisitions,
            "compared": True,
            "matches_historical_trial": pairs == expected and utilities_match,
            "pairs_mm": pairs,
        }
    raw_widths = cast(list[object], row.get("widths_mm"))
    widths = [grid_index(_finite(item, "width")) for item in raw_widths]
    expected_widths = [grid_index(item) for item in HISTORICAL_SEED0_WIDTHS]
    utilities_match = _utilities_match(acquisitions, HISTORICAL_SEED0_ACQUISITIONS)
    return {
        "acquisitions": acquisitions,
        "compared": True,
        "matches_historical_trial": widths == expected_widths and utilities_match,
        "widths_mm": list(cast(list[object], row.get("widths_mm"))),
    }


def _utilities_match(actuals: Sequence[object], expected: Sequence[float | None]) -> bool:
    if len(actuals) != len(expected):
        return False
    for actual, recorded in zip(actuals, expected, strict=True):
        if recorded is None:
            if actual is not None:
                return False
            continue
        if isinstance(actual, bool) or not isinstance(actual, (int, float)):
            return False
        if not math.isclose(float(actual), recorded, rel_tol=0.0, abs_tol=1e-9):
            return False
    return True


def _write_summary(
    path: Path,
    rows: Sequence[Mapping[str, object]],
    *,
    schema: str,
) -> None:
    del schema
    fields = (
        "policy",
        "n_seeds",
        "best_at_6_median",
        "best_at_6_q1",
        "best_at_6_q3",
        "best_at_6_iqr",
        "regret_at_6_median",
        "regret_at_6_q1",
        "regret_at_6_q3",
        "regret_at_6_iqr",
        "reached_95_count",
        "not_reached_count",
        "found_table_max_count",
        "warmup_reached_count",
        "post_warmup_improvement_median",
        "recorded_duration_median",
    )
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for policy in REPLAY_POLICIES:
            group = [row for row in rows if row.get("policy") == policy]
            if not group:
                continue
            best = _quartile([_finite(row.get("best_at_6"), "best") for row in group])
            regret = _quartile([_finite(row.get("regret_at_6"), "regret") for row in group])
            improvement = _quartile([
                _finite(row.get("post_warmup_improvement"), "improvement") for row in group
            ])
            duration = _quartile([
                _finite(row.get("recorded_duration_seconds"), "duration") for row in group
            ])
            reached = [row for row in group if row.get("threshold_status") == "reached"]
            writer.writerow({
                "best_at_6_iqr": best[3],
                "best_at_6_median": best[0],
                "best_at_6_q1": best[1],
                "best_at_6_q3": best[2],
                "found_table_max_count": sum(bool(row.get("found_table_max")) for row in group),
                "n_seeds": len(group),
                "not_reached_count": len(group) - len(reached),
                "policy": policy,
                "post_warmup_improvement_median": improvement[0],
                "reached_95_count": len(reached),
                "recorded_duration_median": duration[0],
                "regret_at_6_iqr": regret[3],
                "regret_at_6_median": regret[0],
                "regret_at_6_q1": regret[1],
                "regret_at_6_q3": regret[2],
                "warmup_reached_count": sum(bool(row.get("warmup_reached")) for row in group),
            })


def _write_per_seed(
    path: Path,
    rows: Sequence[Mapping[str, object]],
    *,
    schema: str,
) -> None:
    fields = [
        "seed",
        "policy",
        "complete",
        "pool_digest",
        "best_at_6",
        "regret_at_6",
        "evaluations_to_95",
        "threshold_status",
        "found_table_max",
        "warmup_reached",
        "post_warmup_improvement",
        "recorded_duration_seconds",
        "acquisitions",
        "pause_reason",
    ]
    if schema == SCHEMA_WIDTH_GAP_2D:
        fields[4:4] = ["warmup_parameters", "pairs_mm"]
    else:
        fields[4:4] = ["warmup_widths_mm", "widths_mm"]
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            hit = row.get("evaluations_to_95")
            if row.get("complete") is not True:
                shown = "incomplete"
            elif hit is None:
                shown = "not_reached"
            else:
                shown = hit
            payload: dict[str, object] = {
                "acquisitions": _join(row.get("acquisitions")),
                "best_at_6": row.get("best_at_6"),
                "complete": row.get("complete"),
                "evaluations_to_95": shown,
                "found_table_max": row.get("found_table_max"),
                "pause_reason": row.get("pause_reason"),
                "policy": row.get("policy"),
                "pool_digest": row.get("pool_digest"),
                "post_warmup_improvement": row.get("post_warmup_improvement"),
                "recorded_duration_seconds": row.get("recorded_duration_seconds"),
                "regret_at_6": row.get("regret_at_6"),
                "seed": row.get("seed"),
                "threshold_status": row.get("threshold_status"),
                "warmup_reached": row.get("warmup_reached"),
            }
            if schema == SCHEMA_WIDTH_GAP_2D:
                payload["pairs_mm"] = _join_pairs(row.get("pairs_mm"))
                payload["warmup_parameters"] = _join_pairs(row.get("warmup_parameters"))
            else:
                payload["warmup_widths_mm"] = _join(row.get("warmup_widths_mm"))
                payload["widths_mm"] = _join(row.get("widths_mm"))
            writer.writerow(payload)


def _write_comparison_plots(
    out_dir: Path,
    rows: Sequence[Mapping[str, object]],
    *,
    schema: str,
) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    regret_label = (
        "simple regret on the fifteen-point table"
        if schema == SCHEMA_WIDTH_GAP_2D
        else "simple regret on the nine-point table"
    )
    figure, axes = plt.subplots(1, 2, figsize=(11, 4.5))
    _draw_series(axes[0], rows, "best_path", "best observed")
    _draw_series(axes[1], rows, "regret_path", regret_label)
    figure.tight_layout()
    cast(Any, figure).savefig(out_dir / "comparison.png")
    plt.close(figure)
    _one_plot(out_dir / "best-vs-evaluations.png", rows, "best_path", "best observed")
    _one_plot(out_dir / "regret-vs-evaluations.png", rows, "regret_path", regret_label)


def _one_plot(
    path: Path,
    rows: Sequence[Mapping[str, object]],
    key: str,
    ylabel: str,
) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    figure, axis = plt.subplots(figsize=(7, 4.5))
    _draw_series(axis, rows, key, ylabel)
    figure.tight_layout()
    cast(Any, figure).savefig(path)
    plt.close(figure)


def _draw_series(axis: Any, rows: Sequence[Mapping[str, object]], key: str, ylabel: str) -> None:
    axis.axvspan(0.5, REPLAY_WARMUP + 0.5, color="0.85", label="warmup", zorder=0)
    colors = {"bo_async": "#1f77b4", "sobol_fixed": "#ff7f0e", "random_fixed": "#2ca02c"}
    counts = list(range(1, REPLAY_BUDGET + 1))
    for policy in REPLAY_POLICIES:
        group = [row for row in rows if row.get("policy") == policy]
        if not group:
            continue
        series = [
            [_finite(item, key) for item in cast(list[object], row.get(key))] for row in group
        ]
        medians = [median(point[index] for point in series) for index in range(REPLAY_BUDGET)]
        lower = [_quartile([point[index] for point in series])[1] for index in range(REPLAY_BUDGET)]
        upper = [_quartile([point[index] for point in series])[2] for index in range(REPLAY_BUDGET)]
        color = colors[policy]
        axis.fill_between(counts, lower, upper, color=color, alpha=0.15)
        axis.plot(counts, medians, color=color, marker="o", label=POLICY_LABELS[policy])
    axis.set_xlabel("evaluations used")
    axis.set_ylabel(ylabel)
    axis.set_title("OFFLINE REPLAY · MEASURED OPENEMS DATA")
    axis.set_xticks(counts)
    axis.legend()
    axis.text(
        0.99,
        0.01,
        "OFFLINE REPLAY · MEASURED OPENEMS DATA",
        transform=axis.transAxes,
        ha="right",
        va="bottom",
        fontsize=8,
    )


def _markdown(
    dataset: Mapping[str, object],
    traces: Mapping[str, object],
    rows: Sequence[Mapping[str, object]],
    maximum: float,
    seed0: Mapping[str, object],
    *,
    schema: str,
) -> str:
    complete = [row for row in rows if row.get("complete") is True]
    best = {
        str(policy): _quartile([
            _finite(row.get("best_at_6"), "best")
            for row in complete
            if row.get("policy") == policy
        ])[0]
        for policy in REPLAY_POLICIES
        if any(row.get("policy") == policy for row in complete)
    }
    statement = dataset.get("statement")
    if schema == SCHEMA_WIDTH_GAP_2D:
        campaign_note = (
            f"{traces.get('logical_evaluations')} logical evaluations across "
            f"{traces.get('complete_campaigns')} complete campaigns "
            "(60 planned; incomplete campaigns stay out of the complete medians)"
        )
        max_label = "Fifteen-point maximum used only for scoring"
        seed_note = (
            "Twenty seeds share one measured table, so this file does not claim "
            "statistical significance. Distinct unordered warmup sets are counted below."
        )
        seed0_ok = (
            "Seed 0 Bayesian optimization reproduced the historical two-parameter "
            "pilot order and utilities."
        )
        seed0_bad = (
            "Seed 0 Bayesian optimization did not reproduce the historical "
            "two-parameter pilot order and utilities."
        )
        advantage = _advantage_sentence(best, seed_count=20)
        warmups = {
            frozenset(
                (
                    _finite(cast(dict[str, object], item).get("width_mm"), "width"),
                    _finite(cast(dict[str, object], item).get("gap_mm"), "gap"),
                )
                for item in cast(list[object], row.get("warmup_parameters") or [])
            )
            for row in complete
            if row.get("policy") == "bo_async"
        }
        warmup_line = f"- Distinct unordered warmup sets among complete BO seeds: {len(warmups)}"
        best_row = max(
            (
                _object(item, "observation")
                for item in cast(list[object], dataset.get("observations"))
            ),
            key=lambda item: _finite(item.get("objective"), "objective"),
        )
        max_params = (
            f"{best_row.get('width_mm')} mm × {best_row.get('gap_mm')} mm"
        )
    else:
        campaign_note = (
            f"{traces.get('logical_evaluations')} "
            "(15 campaigns, not 15 physical repeats and not 90 new simulations)"
        )
        max_label = "Nine-point maximum used only for scoring"
        seed_note = (
            "Five seeds share one measured table, so this file does not claim "
            "statistical significance."
        )
        seed0_ok = (
            "Seed 0 Bayesian optimization reproduced the historical six-point order and utilities."
        )
        seed0_bad = (
            "Seed 0 Bayesian optimization did not reproduce the historical order and utilities."
        )
        advantage = _advantage_sentence(best, seed_count=5)
        warmup_line = ""
        max_params = "see observations"
    lines = [
        "# OFFLINE REPLAY · MEASURED OPENEMS DATA",
        "",
        statement if isinstance(statement, str) else "",
        "",
        f"- Dataset digest: `{dataset.get('dataset_digest')}`",
        f"- Schema: {schema}",
        "- Label: OFFLINE_REPLAY_FROM_OPENEMS_PRELIMINARY",
        "- solver_ran: false",
        f"- Real solver calls in this replay: {traces.get('real_solver_calls')}",
        f"- Logical evaluations: {campaign_note}",
        f"- Incomplete campaigns: {traces.get('incomplete_campaigns')}",
        f"- {max_label}: {maximum} at {max_params}",
        f"- 95% reporting threshold: {THRESHOLD_FRACTION * maximum}",
        "- The 95% line is a method-comparison mark, not a sensor specification.",
        "- Recorded durations are a cost estimate from the source runs, not a new wall clock.",
        "- Replay CPU time is not a solver speedup.",
        "",
        advantage,
        seed_note,
    ]
    if warmup_line:
        lines.extend(["", warmup_line])
    lines.extend(["", "## Seed 0 Bayesian sequence", ""])
    if seed0.get("matches_historical_trial") is True:
        lines.append(seed0_ok)
    else:
        lines.append(seed0_bad)
    lines.extend(["", "## Per seed", ""])
    for row in rows:
        hit = row.get("evaluations_to_95")
        if row.get("complete") is not True:
            shown = "incomplete"
        elif hit is None:
            shown = "not_reached"
        else:
            shown = str(hit)
        lines.append(
            f"- seed {row.get('seed')} {row.get('policy')}: "
            f"complete {row.get('complete')}, best {row.get('best_at_6')}, "
            f"regret {row.get('regret_at_6')}, evaluations to 95% {shown}, "
            f"found_table_max {row.get('found_table_max')}, "
            f"warmup_reached {row.get('warmup_reached')}, "
            f"improvement after warmup {row.get('post_warmup_improvement')}"
        )
    lines.extend([
        "",
        "A warmup hit is shared by every policy for that seed and is not credited to "
        "Bayesian optimization.",
        "not_reached stays censored. It is not imputed as a success at evaluation 6.",
        "Incomplete campaigns are excluded from the complete-campaign medians.",
        "",
    ])
    return "\n".join(lines)


def _advantage_sentence(best: Mapping[str, float], *, seed_count: int) -> str:
    if "bo_async" not in best:
        return "No complete Bayesian optimization campaigns were available for the median summary."
    bo = best["bo_async"]
    others = [best[name] for name in ("sobol_fixed", "random_fixed") if name in best]
    if not others:
        return (
            f"On this {seed_count}-seed replay, only Bayesian optimization produced "
            "complete campaigns."
        )
    if bo > max(others):
        return (
            f"On this {seed_count}-seed replay, Bayesian optimization has the highest "
            "median best score at evaluation 6 among complete campaigns."
        )
    if len(others) == 2 and bo == others[0] == others[1]:
        return (
            f"On this {seed_count}-seed replay, the three policies have the same "
            "median best score at evaluation 6 among complete campaigns."
        )
    return (
        f"On this {seed_count}-seed replay, Bayesian optimization does not have a higher "
        "median best score than both baselines among complete campaigns."
    )


def _write_observations(path: Path, rows: Sequence[Mapping[str, object]]) -> None:
    fields = (
        "width_mm",
        "objective",
        "field_cv",
        "duration_seconds",
        "source_run",
        "request_id",
        "attempt",
        "candidate_id",
        "input_sha256",
        "result_sha256",
        "source_sha256",
    )
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key) for key in fields})


def _write_observations_2d(path: Path, rows: Sequence[Mapping[str, object]]) -> None:
    fields = (
        "width_mm",
        "gap_mm",
        "objective",
        "field_cv",
        "ey_mean_enhancement",
        "peak_over_reference_mean",
        "duration_seconds",
        "sampling_roi",
        "source_run",
        "request_id",
        "attempt",
        "candidate_id",
        "input_sha256",
        "result_sha256",
        "source_sha256",
    )
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(fields))
        writer.writeheader()
        for row in rows:
            payload: dict[str, object] = {key: row.get(key) for key in fields}
            roi = row.get("sampling_roi")
            if isinstance(roi, dict):
                payload["sampling_roi"] = dumps(cast(dict[str, object], roi))
            cast(Any, writer).writerow(payload)


def _write_grid_plot(path: Path, dataset: Mapping[str, object]) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    rows = [
        _object(item, "observation")
        for item in cast(list[object], dataset.get("observations"))
    ]
    figure, raw_axis = plt.subplots(figsize=(7, 5))
    axis = cast(Any, raw_axis)
    widths = [_finite(row.get("width_mm"), "width") for row in rows]
    gaps = [_finite(row.get("gap_mm"), "gap") for row in rows]
    scores = [_finite(row.get("objective"), "objective") for row in rows]
    points = axis.scatter(widths, gaps, c=scores, s=120, cmap="viridis")
    for row in rows:
        axis.annotate(
            f"{_finite(row.get('objective'), 'objective'):.2f}",
            (
                _finite(row.get("width_mm"), "width"),
                _finite(row.get("gap_mm"), "gap"),
            ),
            textcoords="offset points",
            xytext=(4, 4),
            fontsize=7,
        )
        source = str(row.get("source_run", ""))
        marker = "P" if "2d-pilot" in source else "o"
        axis.scatter(
            [_finite(row.get("width_mm"), "width")],
            [_finite(row.get("gap_mm"), "gap")],
            s=40,
            facecolors="none",
            edgecolors="black",
            marker=marker,
        )
    axis.set_xlabel("rail_width_mm")
    axis.set_ylabel("slot_gap_mm")
    axis.set_title("Fifteen-point measured grid · PRELIMINARY")
    cast(Any, figure).colorbar(points, ax=axis, label="mean_field_enhancement")
    figure.tight_layout()
    cast(Any, figure).savefig(path)
    plt.close(figure)


def _dataset_body(
    *,
    schema: str,
    fidelity: Mapping[str, object],
    ordered: Sequence[Mapping[str, object]],
    grid: Mapping[str, object],
    statement: str,
) -> dict[str, object]:
    body: dict[str, object] = {
        "fidelity": dict(fidelity),
        "kind": "measured_reference_table",
        "label": "OPENEMS_PRELIMINARY",
        "physically_validated": False,
        "observations": list(ordered),
        "schema": schema,
        "schema_version": 1,
        "sources": sorted({str(row["source_run"]) for row in ordered}),
        "statement": statement,
        "variable_order": (
            ["rail_width_mm", "slot_gap_mm"] if schema == SCHEMA_WIDTH_GAP_2D else ["rail_width_mm"]
        ),
    }
    body.update(dict(grid))
    body["dataset_digest"] = sha256_json(body)
    return body


def _order_width_rows(rows: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
    by_index: dict[int, dict[str, object]] = {}
    for row in rows:
        index = cast(int, row["grid_index"])
        if index in by_index:
            raise CampaignError(
                f"duplicate rail width {row['width_mm']} from "
                f"{by_index[index]['source_run']} and {row['source_run']}"
            )
        by_index[index] = dict(row)
    missing = [canonical_width(index) for index in range(GRID_COUNT) if index not in by_index]
    if missing:
        raise CampaignError(f"measured grid is missing rail width {missing[0]}")
    return [by_index[index] for index in range(GRID_COUNT)]


def _order_pair_rows(rows: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
    by_key: dict[int, dict[str, object]] = {}
    for row in rows:
        key = cast(int, row["grid_key"])
        if key in by_key:
            raise CampaignError(
                "duplicate width/gap "
                f"{row['width_mm']}×{row['gap_mm']} from "
                f"{by_key[key]['source_run']} and {row['source_run']}"
            )
        by_key[key] = dict(row)
    missing = [canonical_pair(key) for key in range(GRID_2D_COUNT) if key not in by_key]
    if missing:
        raise CampaignError(
            "measured grid is missing width/gap "
            f"{missing[0][0]}×{missing[0][1]}"
        )
    return [by_key[key] for key in range(GRID_2D_COUNT)]


def _axis_index(
    value: object,
    lower: float,
    step: float,
    count: int,
    label: str,
) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CampaignError(f"{label} is not a number")
    number = float(value)
    if not math.isfinite(number):
        raise CampaignError(f"{label} is not finite")
    index = int(round((number - lower) / step))
    if index < 0 or index >= count:
        raise CampaignError(f"{label} {number} is outside the measured grid")
    snapped = lower + index * step
    if abs(snapped - number) > 1e-6:
        raise CampaignError(f"{label} {number} is not on the measured grid")
    return index


def _optional_metric(metrics: Mapping[str, object], name: str) -> float | None:
    value = metrics.get(name)
    if value is None:
        return None
    return _finite(value, name)


def _join_pairs(value: object) -> str:
    if not isinstance(value, list):
        return ""
    parts: list[str] = []
    for item in cast(list[object], value):
        if not isinstance(item, dict):
            parts.append(str(item))
            continue
        body = cast(dict[str, object], item)
        parts.append(f"{body.get('width_mm')}x{body.get('gap_mm')}")
    return ";".join(parts)


def _quartile(values: Sequence[float]) -> tuple[float, float, float, float]:
    if not values:
        raise CampaignError("quartile needs at least one value")
    numbers = [float(item) for item in values]
    if len(numbers) == 1:
        return numbers[0], numbers[0], numbers[0], 0.0
    q1, _, q3 = quantiles(numbers, n=4, method="inclusive")
    return median(numbers), q1, q3, q3 - q1


def _join(value: object) -> str:
    if not isinstance(value, list):
        return ""
    items = cast(list[object], value)
    return ";".join("" if item is None else str(item) for item in items)


def json_copy(value: object) -> object:
    return read_json_text(dumps(value))


def read_json_text(text: str) -> object:
    import json
    return json.loads(text)


def _relative(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.resolve().as_posix()


def _object(value: object, label: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise CampaignError(f"{label} must be an object")
    return cast(dict[str, object], value)


def _text(value: object, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise CampaignError(f"{label} is missing")
    return value


def _finite(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CampaignError(f"{label} is not a finite number")
    number = float(value)
    if not math.isfinite(number):
        raise CampaignError(f"{label} is not a finite number")
    return number


def _as_int(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise CampaignError(f"{label} is not an integer")
    return value


def load_collection_metadata(
    dataset: Mapping[str, object],
    path: Path | None = None,
    *,
    beside: Path,
) -> dict[str, object] | None:
    """Read portable collection facts bound to exactly one measured dataset."""
    if (
        dataset.get("label") != "OPENEMS_PRELIMINARY"
        or dataset.get("physically_validated", False) is not False
    ):
        raise CampaignError("measured replay requires preliminary, non-validated data")
    candidate = path if path is not None else beside / "collection_metadata.json"
    if path is None and not candidate.exists():
        return None
    metadata = _object(read_json(candidate), "collection metadata")
    if type(metadata.get("schema_version")) is not int or metadata.get("schema_version") != 1:
        raise CampaignError("unsupported collection metadata schema_version")
    if metadata.get("dataset_digest") != dataset.get("dataset_digest"):
        raise CampaignError("collection metadata dataset_digest differs")
    collection = _object(metadata.get("collection", {}), "collection facts")
    for key, value in collection.items():
        if value is not None and (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or value < 0
        ):
            raise CampaignError(f"collection metadata {key} must be nonnegative or null")
    return metadata

def _report_details(
    dataset: Mapping[str, object],
    rows: Sequence[Mapping[str, object]],
    maximum: float,
    metadata: Mapping[str, object] | None,
    study: Path,
    report: Path,
) -> str:
    complete = [row for row in rows if row.get("complete") is True]
    lines = [
        "",
        "## Main comparison",
        "",
        "- Data label: OPENEMS_PRELIMINARY; physically_validated=false; solver_calls=0.",
        "",
        "| Policy | Best@6 median [Q1, Q3]; IQR | Regret median [Q1, Q3]; IQR | "
        "Found table max | Reached 95% | not_reached | Median improvement after warmup |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    with (report / "summary.csv").open(encoding="utf-8", newline="") as stream:
        for item in csv.DictReader(stream):
            n = item["n_seeds"]
            best = (
                f"{item['best_at_6_median']} [{item['best_at_6_q1']}, "
                f"{item['best_at_6_q3']}]; {item['best_at_6_iqr']}"
            )
            regret = (
                f"{item['regret_at_6_median']} [{item['regret_at_6_q1']}, "
                f"{item['regret_at_6_q3']}]; {item['regret_at_6_iqr']}"
            )
            lines.append(
                f"| {item['policy']} | {best} | {regret} | "
                f"{item['found_table_max_count']}/{n} | {item['reached_95_count']}/{n} | "
                f"{item['not_reached_count']} | {item['post_warmup_improvement_median']} |"
            )
    lines += [
        "",
        "## Warmup and first attainment",
        "",
        "| Policy | Complete / excluded | Warmup reached 95% | Warmup contained max | "
        "Improved after warmup |",
        "|---|---:|---:|---:|---:|",
    ]
    for policy in REPLAY_POLICIES:
        all_rows = [row for row in rows if row.get("policy") == policy]
        group = [row for row in complete if row.get("policy") == policy]
        warm_max = sum(
            _finite(cast(list[object], row["best_path"])[REPLAY_WARMUP - 1], "warmup")
            >= maximum - 1e-12
            for row in group
        )
        warm_hit = sum(row.get("warmup_reached") is True for row in group)
        improved = sum(_finite(row["post_warmup_improvement"], "improvement") > 0 for row in group)
        lines.append(
            f"| {policy} | {len(group)} / {len(all_rows) - len(group)} | "
            f"{warm_hit} | {warm_max} | {improved} |"
        )
    lines += [
        "",
        "| Policy | First hit 1 | 2 | 3 | 4 | 5 | 6 | not_reached | incomplete |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for policy in REPLAY_POLICIES:
        group = [row for row in complete if row.get("policy") == policy]
        counts = [
            sum(row.get("evaluations_to_95") == k for row in group)
            for k in range(1, REPLAY_BUDGET + 1)
        ]
        counts += [
            sum(row.get("threshold_status") == "not_reached" for row in group),
            sum(row.get("policy") == policy and row.get("complete") is not True for row in rows),
        ]
        lines.append("| " + policy + " | " + " | ".join(map(str, counts)) + " |")
    lines += [
        "",
        "Warmup hits are common to all policies for a seed. Unreached targets stay "
        "not_reached; incomplete campaigns are excluded from ordinary medians. "
        f"{len({row.get('seed') for row in rows})} replay seeds reuse one finite numerical table, "
        "not independent physical repeats.",
        "",
        "## ROI and collection provenance",
        "",
        "The same sampling rules apply, but y limits and averaging area change with gap. "
        "Each score uses that candidate's own matched reference/silicon ROI.",
    ]
    rois: dict[str, list[object]] = {}
    durations: list[float] = []
    for raw in cast(list[object], dataset["observations"]):
        observation = _object(raw, "observation")
        durations.append(_finite(observation["duration_seconds"], "source duration"))
        roi = observation.get("sampling_roi")
        group = rois.setdefault(str(observation.get("gap_mm", "unknown")), [])
        if roi is not None and roi not in group:
            group.append(roi)
    lines += ["", "```json", dumps(rois) if any(rois.values()) else '"not_available"', "```"]
    origin = (
        metadata.get("maximum_observation_origin", "unknown/not_available")
        if metadata
        else "unknown/not_available"
    )
    lines += [
        "",
        f"- Maximum observation collection provenance: {dumps(origin)}",
        "",
        "## Costs and clocks",
        "",
        f"- Accepted source evaluation-duration sum (s): {sum(durations)}",
        "- These recorded source durations are not the wall time of this replay.",
    ]
    facts = _object(metadata.get("collection", {}), "collection") if metadata else {}
    for key in (
        "new_attempts",
        "accepted",
        "historical_attempts_including_cancelled",
        "historical_cancelled",
        "new_campaign_wall_seconds",
        "new_collection_makespan_seconds",
        "historical_cancelled_attempt_wall_seconds",
    ):
        value = facts.get(key)
        lines.append(f"- {key}: {value if value is not None else 'unknown/not_available'}")
    manifest_path = study / "manifest.json"
    manifest = (
        _object(read_json(manifest_path), "replay manifest") if manifest_path.is_file() else {}
    )
    for key in ("replay_host_wall_seconds", "replay_host_cpu_seconds"):
        value = manifest.get(key)
        lines.append(
            f"- This replay {key}: {value if value is not None else 'unknown/not_available'}"
        )
    lines += [
        "",
        "Historical collection clocks and this replay's host/CPU clocks are separate. "
        "No replay timing is a solver speedup. Missing costs are unknown, never zero.",
        "",
    ]
    return "\n".join(lines)
