"""Synthetic study runner.

The selector never receives this module's duration table or the finite-pool
optimum. Durations are applied only when a simulated job finishes.
"""

from __future__ import annotations

from pathlib import Path
from typing import cast

from adaptive.domain import pool_from_dict
from adaptive.serialize import (
    expect_dict,
    expect_finite,
    expect_int,
    expect_list,
    expect_str,
    read_json,
    write_json,
)
from adaptive.simulator import SimulationResult, run_simulation
from adaptive.state import create_campaign
from adaptive.synthetic import evaluate_problem, heterogeneous_duration, problem_spec


def expected_factors(path: Path) -> list[dict[str, object]]:
    """Return the frozen campaign identities declared by a study config."""
    return _factors(load_study_config(path))


def load_study_config(path: Path) -> dict[str, object]:
    return expect_dict(read_json(path), "study config")


def run_study(config_path: Path, out_dir: Path) -> Path:
    raw = load_study_config(config_path)
    if out_dir.exists():
        raise FileExistsError(f"{out_dir} already exists")
    out_dir.mkdir(parents=True)
    (out_dir / "campaigns").mkdir()
    write_json(out_dir / "study_config.json", raw)
    factors = _factors(raw)
    manifest_rows: list[dict[str, object]] = []
    duration_rows: list[dict[str, object]] = []
    duration_seen: set[tuple[str, int]] = set()
    digests: dict[tuple[str, int], str] = {}
    for factor in factors:
        campaign_dir = out_dir / "campaigns" / str(factor["campaign_id"])
        config = _campaign_config(raw, factor)
        print(
            f"campaign {factor['campaign_id']} policy={factor['policy']} "
            f"cap={factor['concurrency']} scheduling={factor['scheduling']}",
            flush=True,
        )
        campaign = create_campaign(config, campaign_dir)
        pool = pool_from_dict(expect_dict(read_json(campaign_dir / "pool.json"), "pool"))
        key = (str(factor["problem"]), expect_int(factor["seed"], "seed"))
        previous = digests.get(key)
        if previous is None:
            digests[key] = pool.table_digest
        elif previous != pool.table_digest:
            raise RuntimeError(f"pool digest changed inside {key}")
        durations = {
            candidate.candidate_id: heterogeneous_duration(
                candidate.parameters,
                seed=expect_int(factor["duration_seed"], "duration_seed"),
                low=expect_finite(factor["duration_low"], "duration_low"),
                high=expect_finite(factor["duration_high"], "duration_high"),
            )
            for candidate in pool.candidates
        }
        if key not in duration_seen:
            duration_seen.add(key)
            for candidate_id, duration in durations.items():
                duration_rows.append(
                    {
                        "candidate_id": candidate_id,
                        "duration_seconds": duration,
                        "problem": factor["problem"],
                        "seed": factor["seed"],
                        "table_digest": pool.table_digest,
                    }
                )
        problem = str(factor["problem"])
        result = run_simulation(
            campaign,
            durations=durations,
            scheduling=str(factor["scheduling"]),
            evaluate=lambda values, problem=problem: evaluate_problem(problem, values),
            initial_wait=0.0,
            submit_time=0.0,
        )
        manifest_rows.append(_manifest_row(factor, pool.table_digest, result))
    manifest = {
        "campaigns": manifest_rows,
        "label": "SYNTHETIC",
        "study_id": raw["study_id"],
        "targets": raw["targets"],
        "timing_basis": "simulator_logical",
        "timing_note": (
            "No initial submission wait is modeled. "
            "first_start_to_last_end and submission_to_end share the origin at logical time 0. "
            "Host and GP time are recorded separately and are not added to the logical clock."
        ),
    }
    write_json(out_dir / "manifest.json", manifest)
    write_json(out_dir / "durations.json", {"rows": duration_rows})
    return out_dir


def _factors(raw: dict[str, object]) -> list[dict[str, object]]:
    problems = [
        expect_str(item, "problem") for item in expect_list(raw.get("problems"), "problems")
    ]
    seeds = [expect_int(item, "seed") for item in expect_list(raw.get("seeds"), "seeds")]
    primary = expect_dict(raw.get("primary"), "primary")
    policies = [
        expect_str(item, "policy") for item in expect_list(primary.get("policies"), "policies")
    ]
    caps = [
        expect_int(item, "cap") for item in expect_list(primary.get("concurrency"), "concurrency")
    ]
    duration = expect_dict(primary.get("duration"), "duration")
    scheduling = expect_str(primary.get("scheduling"), "scheduling")
    rows: list[dict[str, object]] = []
    for problem in problems:
        for seed in seeds:
            for policy in policies:
                for cap in caps:
                    rows.append(
                        _factor(
                            raw,
                            problem=problem,
                            seed=seed,
                            policy=policy,
                            concurrency=cap,
                            scheduling=scheduling,
                            duration=duration,
                            comparison="primary",
                        )
                    )
    ablation = expect_dict(raw.get("ablation"), "ablation")
    cap = expect_int(ablation.get("concurrency"), "ablation.concurrency")
    for problem in problems:
        for seed in seeds:
            rows.append(
                _factor(
                    raw,
                    problem=problem,
                    seed=seed,
                    policy="sobol_fixed",
                    concurrency=cap,
                    scheduling="static_batch",
                    duration=duration,
                    comparison="scheduling_ablation",
                )
            )
            rows.append(
                _factor(
                    raw,
                    problem=problem,
                    seed=seed,
                    policy="bo_sync",
                    concurrency=cap,
                    scheduling="dynamic",
                    duration=duration,
                    comparison="scheduling_ablation",
                )
            )
    return rows


def _factor(
    raw: dict[str, object],
    *,
    problem: str,
    seed: int,
    policy: str,
    concurrency: int,
    scheduling: str,
    duration: dict[str, object],
    comparison: str,
) -> dict[str, object]:
    return {
        "campaign_id": f"{problem}-s{seed}-{policy}-{scheduling}-c{concurrency}",
        "comparison": comparison,
        "concurrency": concurrency,
        "duration_high": duration["high"],
        "duration_low": duration["low"],
        "duration_model": duration["model"],
        "duration_seed": duration["seed"],
        "policy": policy,
        "problem": problem,
        "scheduling": scheduling,
        "seed": seed,
        "study_id": raw["study_id"],
    }


def _campaign_config(raw: dict[str, object], factor: dict[str, object]) -> dict[str, object]:
    spec = problem_spec(str(factor["problem"]))
    variables = [
        {"lower": lower, "name": name, "unit": unit, "upper": upper}
        for name, lower, upper, unit in spec.variables
    ]
    return {
        "approved": True,
        "bo": raw["bo"],
        "budget": raw["budget"],
        "campaign_id": factor["campaign_id"],
        "concurrency": factor["concurrency"],
        "data_class": "SYNTHETIC",
        "domain": {"approved": True, "variables": variables},
        "evaluator": spec.evaluator,
        "notes": "SYNTHETIC finite-pool benchmark. Not a physical field enhancement.",
        "objective_definition": spec.objective_definition,
        "objective_name": spec.objective_name,
        "on_model_error": raw["on_model_error"],
        "policy": factor["policy"],
        "pool_size": raw["pool_size"],
        "resources": {"threads_per_evaluation": 1, "timeout_seconds": None},
        "schema_version": 1,
        "seed": factor["seed"],
        "warmup": raw["warmup"],
    }


def _manifest_row(
    factor: dict[str, object],
    table_digest: str,
    result: SimulationResult,
) -> dict[str, object]:
    return {
        "campaign_id": factor["campaign_id"],
        "comparison": factor["comparison"],
        "concurrency": factor["concurrency"],
        "duration_high": factor["duration_high"],
        "duration_low": factor["duration_low"],
        "duration_model": factor["duration_model"],
        "duration_seed": factor["duration_seed"],
        "threads_per_evaluation": 1,
        "host_seconds": result.host_seconds,
        "initial_wait": result.initial_wait,
        "policy": factor["policy"],
        "problem": factor["problem"],
        "relative_path": f"campaigns/{factor['campaign_id']}",
        "scheduling": factor["scheduling"],
        "seed": factor["seed"],
        "submit_time": result.submit_time,
        "table_digest": table_digest,
        "timing_basis": result.timing_basis,
    }


def demo_config() -> dict[str, object]:
    """Small preset. This is not the five-seed suite."""
    return {
        "ablation": {"concurrency": 2},
        "bo": {"chunk_size": 32, "fit_maxiter": 20, "mc_samples": 16, "torch_threads": 1},
        "budget": 10,
        "label": "SYNTHETIC",
        "on_model_error": "pause",
        "pool_size": 64,
        "primary": {
            "concurrency": [2],
            "duration": {"high": 5.0, "low": 1.0, "model": "heterogeneous", "seed": 7},
            "policies": ["sobol_fixed", "random_fixed", "bo_async"],
            "scheduling": "dynamic",
        },
        "problems": ["branin"],
        "seeds": [0],
        "study_id": "synthetic_demo_preset",
        "targets": {"branin": -1.0, "hartmann3": 2.5},
        "warmup": 4,
    }


def run_demo(out_dir: Path) -> Path:
    """Run the small preset, including the static/sync pair at the demo cap.

    The ablation block in the preset is smaller than the five-seed suite.
    Callers that want only the three primary policies can ignore the extra rows;
    they are still labeled and retained.
    """
    if out_dir.exists():
        raise FileExistsError(out_dir)
    config_path = out_dir.parent / f".{out_dir.name}-config.json"
    out_dir.parent.mkdir(parents=True, exist_ok=True)
    write_json(config_path, demo_config())
    try:
        return run_study(config_path, out_dir)
    finally:
        if config_path.is_file():
            config_path.unlink()


def as_object_dict(value: object) -> dict[str, object]:
    return cast(dict[str, object], value)
