"""Nine-point measured table and offline policy replay.

The dataset is a finite numerical reference table. It is not physical ground
truth. Replay reveals one measured score after each ask and does not start a
solver.
"""

from __future__ import annotations

import csv
import math
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from statistics import median, quantiles
from typing import Any, cast

from adaptive.errors import CampaignError
from adaptive.evaluator_bridge import artifact_problem
from adaptive.serialize import dumps, read_json, sha256_file, sha256_json, write_json
from adaptive.state import ask, create_campaign, read_events, tell

GRID_LOWER = 2.0
GRID_STEP = 0.025
GRID_COUNT = 9
REPLAY_ORIGIN = "OFFLINE_REPLAY_FROM_OPENEMS_PRELIMINARY"
REPLAY_SEEDS = (0, 1, 2, 3, 4)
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


def build_measured_dataset(
    run_dirs: Sequence[Path],
    out_dir: Path,
    *,
    repo_root: Path,
) -> Path:
    """Merge accepted real runs into one nine-point table. Sources stay unchanged."""
    if out_dir.exists():
        raise FileExistsError(f"{out_dir} already exists")
    if not run_dirs:
        raise CampaignError("measured dataset needs at least one run")
    rows: list[dict[str, object]] = []
    fidelities: list[dict[str, object]] = []
    for run_dir in run_dirs:
        found, fidelity = _run_rows(run_dir, repo_root)
        rows.extend(found)
        fidelities.append(fidelity)
    _require_same_fidelity(fidelities)
    by_index: dict[int, dict[str, object]] = {}
    for row in rows:
        index = cast(int, row["grid_index"])
        if index in by_index:
            raise CampaignError(
                f"duplicate rail width {row['width_mm']} from "
                f"{by_index[index]['source_run']} and {row['source_run']}"
            )
        by_index[index] = row
    missing = [canonical_width(index) for index in range(GRID_COUNT) if index not in by_index]
    if missing:
        raise CampaignError(f"measured grid is missing rail width {missing[0]}")
    ordered = [by_index[index] for index in range(GRID_COUNT)]
    body: dict[str, object] = {
        "fidelity": fidelities[0],
        "grid_mm": [canonical_width(index) for index in range(GRID_COUNT)],
        "kind": "measured_reference_table",
        "label": "OPENEMS_PRELIMINARY",
        "observations": ordered,
        "schema_version": 1,
        "sources": [str(row["source_run"]) for row in ordered],
        "statement": (
            "Finite numerical-model measured reference table. "
            "Not validated physical ground truth."
        ),
    }
    body["dataset_digest"] = sha256_json(body)
    out_dir.mkdir(parents=True)
    write_json(out_dir / "dataset.json", body)
    _write_observations(out_dir / "observations.csv", ordered)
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
    observations = document.get("observations")
    if isinstance(observations, list):
        observation_count = len(cast(list[object], observations))
    else:
        observation_count = 0
    if observation_count != GRID_COUNT:
        raise CampaignError("dataset does not contain the nine-point grid")
    return document


def replay_measured_benchmark(dataset_path: Path, out_dir: Path) -> Path:
    """Replay three policies on five seeds. This function does not call a solver."""
    if out_dir.exists():
        raise FileExistsError(f"{out_dir} already exists")
    dataset = load_dataset(dataset_path)
    answers = _answer_table(dataset)
    fidelity = _object(dataset.get("fidelity"), "fidelity")
    out_dir.mkdir(parents=True)
    (out_dir / "campaigns").mkdir()
    write_json(out_dir / "dataset.json", dataset)
    campaigns: list[dict[str, object]] = []
    coverage: dict[int, set[int]] = {}
    for seed in REPLAY_SEEDS:
        seed_rows: list[dict[str, object]] = []
        for policy in REPLAY_POLICIES:
            row = _replay_campaign(
                out_dir / "campaigns" / f"{policy}-seed-{seed}",
                policy=policy,
                seed=seed,
                answers=answers,
                fidelity=fidelity,
            )
            seed_rows.append(row)
            campaigns.append(row)
        digests = {str(row["pool_digest"]) for row in seed_rows}
        warmups = {str(row["warmup_widths_mm"]) for row in seed_rows}
        if len(digests) != 1 or len(warmups) != 1:
            raise CampaignError(f"seed {seed} does not share one pool and warmup")
        raw_widths = cast(list[object], seed_rows[0]["pool_widths_mm"])
        coverage[seed] = {grid_index(_finite(item, "pool width")) for item in raw_widths}
    expected = set(range(GRID_COUNT))
    if any(points != expected for points in coverage.values()):
        raise CampaignError("a replay seed does not cover the same nine coordinates")
    traces = {
        "campaigns": campaigns,
        "dataset_digest": dataset["dataset_digest"],
        "logical_evaluations": len(campaigns) * REPLAY_BUDGET,
        "real_solver_calls": 0,
    }
    write_json(out_dir / "traces.json", traces)
    write_json(out_dir / "manifest.json", {
        "budget": REPLAY_BUDGET,
        "campaigns": len(campaigns),
        "concurrency": 1,
        "dataset_digest": dataset["dataset_digest"],
        "label": REPLAY_ORIGIN,
        "logical_evaluations": len(campaigns) * REPLAY_BUDGET,
        "note": (
            "Five seeds reorder one measured table. "
            "They are not independent physical repeats."
        ),
        "policies": list(REPLAY_POLICIES),
        "real_solver_calls": 0,
        "seeds": list(REPLAY_SEEDS),
        "solver_ran": False,
        "warmup": REPLAY_WARMUP,
    })
    return out_dir


def write_replay_report(study_dir: Path, out_dir: Path) -> Path:
    """Recompute the comparison from the stored traces. This does not refit a model."""
    if out_dir.exists() and any(out_dir.iterdir()):
        raise FileExistsError(f"{out_dir} already contains a report")
    dataset = load_dataset(study_dir / "dataset.json")
    traces = _object(read_json(study_dir / "traces.json"), "traces")
    if traces.get("dataset_digest") != dataset.get("dataset_digest"):
        raise CampaignError("replay traces are not bound to this dataset")
    maximum = _dataset_maximum(dataset)
    campaigns = [
        _object(item, "campaign trace")
        for item in cast(list[object], traces.get("campaigns"))
    ]
    scored = [_score_campaign(row, maximum) for row in campaigns]
    out_dir.mkdir(parents=True, exist_ok=True)
    _write_summary(out_dir / "summary.csv", scored)
    _write_per_seed(out_dir / "per_seed.csv", scored)
    _write_comparison_plots(out_dir, scored)
    seed0 = _seed0_status(scored)
    (out_dir / "report.md").write_text(
        _markdown(dataset, traces, scored, maximum, seed0),
        encoding="utf-8",
    )
    return out_dir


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
) -> tuple[list[dict[str, object]], dict[str, object]]:
    identity = _object(read_json(run_dir / "execution" / "identity.json"), "identity")
    if identity.get("data_origin") != "OPENEMS_PRELIMINARY":
        raise CampaignError(
            f"{run_dir} data_origin is not OPENEMS_PRELIMINARY"
        )
    config = _object(read_json(run_dir / "campaign" / "config.json"), "campaign config")
    accepted = _accepted_journal(run_dir / "campaign")
    fidelity = _fidelity(identity, config)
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
    width = _finite(
        _object(observed.get("geometry"), "geometry").get("rail_width_mm"),
        "rail_width_mm",
    )
    index = grid_index(width)
    if grid_index(journal[2][0]) != index:
        raise CampaignError(f"{request_id} result width does not match the journal")
    duration = _finite(result.get("evaluation_wall_seconds"), "evaluation_wall_seconds")
    if duration <= 0:
        raise CampaignError(f"{request_id} duration is not positive")
    version = _solver_version(evaluation / "reference" / "solver.log")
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
    return row, _input_signature(observed), version


def _accepted_journal(
    campaign: Path,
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
            if len(parameters) != 1:
                raise CampaignError(f"{request_id} is not a one-dimensional width")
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


def _input_signature(document: Mapping[str, object]) -> str:
    cloned = cast(dict[str, object], json_copy(document))
    geometry = cloned.get("geometry")
    if isinstance(geometry, dict):
        cast(dict[str, object], geometry).pop("rail_width_mm", None)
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
) -> dict[str, object]:
    campaign = create_campaign(_replay_config(policy, seed, fidelity), campaign_dir)
    revealed: list[int] = []
    steps: list[dict[str, object]] = []
    for step in range(1, REPLAY_BUDGET + 1):
        request = ask(campaign, 1)[0]
        stored = _stored_request(campaign_dir, str(request["request_id"]))
        metadata = _object(stored.get("selection_metadata"), "selection metadata")
        seen = metadata.get("observations")
        if seen != step - 1:
            raise CampaignError("selector saw a different number of revealed observations")
        if metadata.get("pending_ids") not in ([], ()):
            raise CampaignError("selector saw a pending candidate before its score was revealed")
        parameters = cast(list[object], request["parameter_values"])
        width = _finite(parameters[0], "selected width")
        index = grid_index(width)
        if index in revealed:
            raise CampaignError("selector repeated a revealed candidate")
        objective, duration = answers[index]
        told = tell(campaign, _replay_envelope(request, objective))
        if told.get("kind") != "accept":
            raise CampaignError("offline measured answer was not accepted")
        revealed.append(index)
        steps.append({
            "acquisition": stored.get("acquisition"),
            "candidate_id": request["candidate_id"],
            "duration_seconds": duration,
            "k": step,
            "objective": objective,
            "observations_before": seen,
            "selection_reason": stored.get("selection_reason"),
            "width_mm": canonical_width(index),
        })
    pool = _object(read_json(campaign_dir / "pool.json"), "pool")
    provenance = _object(read_json(campaign_dir / "provenance.json"), "provenance")
    widths = [
        canonical_width(grid_index(_finite(
            cast(list[object], _object(item, "candidate").get("parameters"))[0],
            "pool width",
        )))
        for item in cast(list[object], pool.get("candidates"))
    ]
    warmup = [
        _finite(item.get("width_mm"), "warmup width")
        for item in steps[:REPLAY_WARMUP]
    ]
    return {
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
) -> dict[str, object]:
    bo = _object(fidelity.get("bo"), "bo")
    return {
        "allow_preliminary_optimization": True,
        "approved": True,
        "bo": dict(bo),
        "budget": REPLAY_BUDGET,
        "campaign_id": f"offline-replay-{policy}-seed-{seed}",
        "concurrency": 1,
        "data_class": "OPENEMS_PRELIMINARY",
        "domain": {
            "approved": True,
            "variables": [{
                "lower": GRID_LOWER,
                "name": "rail_width_mm",
                "step": GRID_STEP,
                "unit": "mm",
                "upper": GRID_LOWER + (GRID_COUNT - 1) * GRID_STEP,
            }],
        },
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
        "pool_size": GRID_COUNT,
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
    for item in cast(list[object], dataset.get("observations")):
        row = _object(item, "observation")
        index = _as_int(row.get("grid_index"), "grid_index")
        answers[index] = (
            _finite(row.get("objective"), "objective"),
            _finite(row.get("duration_seconds"), "duration"),
        )
    if set(answers) != set(range(GRID_COUNT)):
        raise CampaignError("dataset answers do not cover the nine-point grid")
    return answers


def _score_campaign(row: Mapping[str, object], maximum: float) -> dict[str, object]:
    steps = [_object(item, "step") for item in cast(list[object], row.get("steps"))]
    values = [_finite(step.get("objective"), "objective") for step in steps]
    path = best_path(values)
    threshold = THRESHOLD_FRACTION * maximum
    hit = evaluations_to_threshold(path, threshold)
    best_warmup = path[REPLAY_WARMUP - 1]
    best_final = path[-1]
    return {
        "acquisitions": [step.get("acquisition") for step in steps],
        "best_at_6": best_final,
        "best_path": path,
        "evaluations_to_95": hit,
        "policy": row.get("policy"),
        "pool_digest": row.get("pool_digest"),
        "post_warmup_improvement": best_final - best_warmup,
        "recorded_duration_seconds": sum(
            _finite(step.get("duration_seconds"), "duration") for step in steps
        ),
        "regret_at_6": maximum - best_final,
        "regret_path": [maximum - value for value in path],
        "seed": row.get("seed"),
        "selection_reasons": [step.get("selection_reason") for step in steps],
        "threshold_status": "reached" if hit is not None else "not_reached",
        "warmup_reached": hit is not None and hit <= REPLAY_WARMUP,
        "warmup_widths_mm": row.get("warmup_widths_mm"),
        "widths_mm": [step.get("width_mm") for step in steps],
    }


def _dataset_maximum(dataset: Mapping[str, object]) -> float:
    values = [
        _finite(_object(item, "observation").get("objective"), "objective")
        for item in cast(list[object], dataset.get("observations"))
    ]
    return max(values)


def _seed0_status(rows: Sequence[Mapping[str, object]]) -> dict[str, object]:
    match = [
        row for row in rows
        if row.get("policy") == "bo_async" and row.get("seed") == 0
    ]
    if len(match) != 1:
        return {"compared": False, "matches_historical_trial": False}
    row = match[0]
    raw_widths = cast(list[object], row.get("widths_mm"))
    widths = [grid_index(_finite(item, "width")) for item in raw_widths]
    expected = [grid_index(item) for item in HISTORICAL_SEED0_WIDTHS]
    acquisitions = list(cast(list[object], row.get("acquisitions")))
    utilities_match = True
    for actual, recorded in zip(acquisitions, HISTORICAL_SEED0_ACQUISITIONS, strict=True):
        if recorded is None:
            utilities_match = actual is None
        elif isinstance(actual, (int, float)) and not isinstance(actual, bool):
            utilities_match = math.isclose(float(actual), recorded, rel_tol=0.0, abs_tol=1e-9)
        else:
            utilities_match = False
        if not utilities_match:
            break
    return {
        "acquisitions": acquisitions,
        "compared": True,
        "matches_historical_trial": widths == expected and utilities_match,
        "widths_mm": list(cast(list[object], row.get("widths_mm"))),
    }


def _write_summary(path: Path, rows: Sequence[Mapping[str, object]]) -> None:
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
        "warmup_reached_count",
        "post_warmup_improvement_median",
        "recorded_duration_median",
    )
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for policy in REPLAY_POLICIES:
            group = [row for row in rows if row.get("policy") == policy]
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


def _write_per_seed(path: Path, rows: Sequence[Mapping[str, object]]) -> None:
    fields = (
        "seed",
        "policy",
        "pool_digest",
        "warmup_widths_mm",
        "widths_mm",
        "best_at_6",
        "regret_at_6",
        "evaluations_to_95",
        "threshold_status",
        "warmup_reached",
        "post_warmup_improvement",
        "recorded_duration_seconds",
        "acquisitions",
    )
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            hit = row.get("evaluations_to_95")
            writer.writerow({
                "acquisitions": _join(row.get("acquisitions")),
                "best_at_6": row.get("best_at_6"),
                "evaluations_to_95": "not_reached" if hit is None else hit,
                "policy": row.get("policy"),
                "pool_digest": row.get("pool_digest"),
                "post_warmup_improvement": row.get("post_warmup_improvement"),
                "recorded_duration_seconds": row.get("recorded_duration_seconds"),
                "regret_at_6": row.get("regret_at_6"),
                "seed": row.get("seed"),
                "threshold_status": row.get("threshold_status"),
                "warmup_reached": row.get("warmup_reached"),
                "warmup_widths_mm": _join(row.get("warmup_widths_mm")),
                "widths_mm": _join(row.get("widths_mm")),
            })


def _write_comparison_plots(out_dir: Path, rows: Sequence[Mapping[str, object]]) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    figure, axes = plt.subplots(1, 2, figsize=(11, 4.5))
    _draw_series(axes[0], rows, "best_path", "best observed")
    _draw_series(axes[1], rows, "regret_path", "simple regret on the nine-point table")
    figure.tight_layout()
    cast(Any, figure).savefig(out_dir / "comparison.png")
    plt.close(figure)
    _one_plot(out_dir / "best-vs-evaluations.png", rows, "best_path", "best observed")
    _one_plot(
        out_dir / "regret-vs-evaluations.png",
        rows,
        "regret_path",
        "simple regret on the nine-point table",
    )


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
        series = [
            [_finite(item, key) for item in cast(list[object], row.get(key))]
            for row in group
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
) -> str:
    best = {
        str(policy): _quartile([
            _finite(row.get("best_at_6"), "best")
            for row in rows
            if row.get("policy") == policy
        ])[0]
        for policy in REPLAY_POLICIES
    }
    statement = dataset.get("statement")
    lines = [
        "# OFFLINE REPLAY · MEASURED OPENEMS DATA",
        "",
        statement if isinstance(statement, str) else "",
        "",
        f"- Dataset digest: `{dataset.get('dataset_digest')}`",
        "- Label: OFFLINE_REPLAY_FROM_OPENEMS_PRELIMINARY",
        "- solver_ran: false",
        f"- Real solver calls in this replay: {traces.get('real_solver_calls')}",
        f"- Logical evaluations: {traces.get('logical_evaluations')} "
        "(15 campaigns, not 15 physical repeats and not 90 new simulations)",
        f"- Nine-point maximum used only for scoring: {maximum}",
        f"- 95% reporting threshold: {THRESHOLD_FRACTION * maximum}",
        "- The 95% line is a method-comparison mark, not a sensor specification.",
        "- Recorded durations are a cost estimate from the source runs, not a new wall clock.",
        "- Replay CPU time is not a solver speedup.",
        "",
        _advantage_sentence(best),
        "Five seeds share one measured table, so this file does not claim "
        "statistical significance.",
        "",
        "## Seed 0 Bayesian sequence",
        "",
    ]
    if seed0.get("matches_historical_trial") is True:
        lines.append(
            "Seed 0 Bayesian optimization reproduced the historical six-point order and utilities."
        )
    else:
        lines.append(
            "Seed 0 Bayesian optimization did not reproduce the historical order and utilities."
        )
    lines.extend(["", "## Per seed", ""])
    for row in rows:
        hit = row.get("evaluations_to_95")
        shown = "not_reached" if hit is None else str(hit)
        lines.append(
            f"- seed {row.get('seed')} {row.get('policy')}: "
            f"best {row.get('best_at_6')}, regret {row.get('regret_at_6')}, "
            f"evaluations to 95% {shown}, warmup_reached {row.get('warmup_reached')}, "
            f"improvement after warmup {row.get('post_warmup_improvement')}"
        )
    lines.extend([
        "",
        "A warmup hit is shared by every policy for that seed and is not credited to "
        "Bayesian optimization.",
        "not_reached stays censored. It is not imputed as a success at evaluation 6.",
        "",
    ])
    return "\n".join(lines)


def _advantage_sentence(best: Mapping[str, float]) -> str:
    bo = best["bo_async"]
    others = [best["sobol_fixed"], best["random_fixed"]]
    if bo > max(others):
        return (
            "On this five-seed replay, Bayesian optimization has the highest "
            "median best score at evaluation 6."
        )
    if bo == others[0] == others[1]:
        return (
            "On this five-seed replay, the three policies have the same "
            "median best score at evaluation 6."
        )
    return (
        "On this five-seed replay, Bayesian optimization does not have a higher "
        "median best score than both baselines."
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
