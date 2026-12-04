"""Discrete-event and tiny local ask/tell drivers.

Logical time advances only when a simulated evaluation finishes. Gaussian-process
fit time is recorded on the decision and is not added to the logical clock.
A static batch waits until the whole batch finishes. Dynamic refill asks again
as soon as a slot is free. ``bo_sync`` still refuses that ask until its batch ends.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from adaptive.errors import CampaignError, ModelFitError
from adaptive.metrics import Attempt
from adaptive.serialize import expect_finite, expect_int, expect_list
from adaptive.state import Campaign, ask, create_campaign, read_config, status, tell


@dataclass(frozen=True)
class SimulatedJob:
    request_id: str
    candidate_id: str
    issued_index: int
    parameters: tuple[float, ...]
    start: float
    end: float
    objective: float | None
    accepted: bool
    status: str


@dataclass(frozen=True)
class SimulationResult:
    jobs: tuple[SimulatedJob, ...]
    attempts: tuple[Attempt, ...]
    host_seconds: float
    submit_time: float
    initial_wait: float
    timing_basis: str = "simulator_logical"


def run_simulation(
    campaign: Campaign,
    *,
    durations: Mapping[str, float],
    scheduling: str,
    evaluate: Callable[[tuple[float, ...]], float] | None = None,
    failed_candidates: frozenset[str] = frozenset(),
    initial_wait: float = 0.0,
    submit_time: float = 0.0,
) -> SimulationResult:
    if scheduling not in {"dynamic", "static_batch"}:
        raise ValueError("scheduling must be dynamic or static_batch")
    config = read_config(campaign.root)
    concurrency = expect_int(config["concurrency"], "concurrency")
    now = initial_wait
    free_at = [initial_wait for _ in range(concurrency)]
    inflight: list[tuple[float, float, dict[str, object]]] = []
    jobs: list[SimulatedJob] = []
    host_started = time.perf_counter()
    while True:
        current = status(campaign)
        pending = expect_int(current["pending"], "pending")
        if current["state"] in {"paused", "complete", "search_space_exhausted"} and pending == 0:
            break
        launched = False
        if current["state"] == "running":
            if not (scheduling == "static_batch" and inflight):
                free = sum(1 for moment in free_at if moment <= now + 1e-12)
                slots = min(free, concurrency - len(inflight))
                issued_now = expect_int(current["issued"], "issued")
                budget = expect_int(current["budget"], "budget")
                if slots > 0 and issued_now < budget:
                    try:
                        requests = ask(campaign, slots)
                    except ModelFitError:
                        break
                    for request in requests:
                        candidate_id = str(request["candidate_id"])
                        if candidate_id not in durations:
                            raise KeyError(f"no predeclared duration for {candidate_id}")
                        worker = min(range(concurrency), key=lambda index: free_at[index])
                        start = max(now, free_at[worker])
                        end = start + float(durations[candidate_id])
                        free_at[worker] = end
                        inflight.append((end, start, request))
                        launched = True
        if launched:
            continue
        if not inflight:
            break
        inflight.sort(key=lambda item: (item[0], str(item[2]["request_id"])))
        end, start, request = inflight.pop(0)
        now = end
        job = _finish(
            request,
            start=start,
            end=end,
            evaluate=evaluate,
            failed_candidates=failed_candidates,
        )
        tell(campaign, _envelope(request, job))
        jobs.append(job)
    attempts = tuple(
        Attempt(
            issued_index=job.issued_index,
            start=job.start,
            end=job.end,
            objective=job.objective if job.accepted else None,
            accepted=job.accepted,
        )
        for job in jobs
    )
    return SimulationResult(
        jobs=tuple(jobs),
        attempts=attempts,
        host_seconds=time.perf_counter() - host_started,
        submit_time=submit_time,
        initial_wait=initial_wait,
    )


def _finish(
    request: Mapping[str, object],
    *,
    start: float,
    end: float,
    evaluate: Callable[[tuple[float, ...]], float] | None,
    failed_candidates: frozenset[str],
) -> SimulatedJob:
    candidate_id = str(request["candidate_id"])
    values = tuple(_values(request))
    issued = expect_int(request["issued_index"], "issued_index")
    if candidate_id in failed_candidates:
        return SimulatedJob(
            request_id=str(request["request_id"]),
            candidate_id=candidate_id,
            issued_index=issued,
            parameters=values,
            start=start,
            end=end,
            objective=None,
            accepted=False,
            status="failed",
        )
    if evaluate is None:
        raise ValueError("evaluate is required for a successful synthetic job")
    value = float(evaluate(values))
    return SimulatedJob(
        request_id=str(request["request_id"]),
        candidate_id=candidate_id,
        issued_index=issued,
        parameters=values,
        start=start,
        end=end,
        objective=value,
        accepted=True,
        status="completed",
    )


def _values(request: Mapping[str, object]) -> list[float]:
    try:
        raw = expect_list(request.get("parameter_values"), "parameter_values")
    except CampaignError as exc:
        raise ValueError("request is missing parameter_values") from exc
    return [expect_finite(value, "parameter_values") for value in raw]


def _envelope(request: Mapping[str, object], job: SimulatedJob) -> dict[str, object]:
    return {
        "auxiliary": {},
        "campaign_id": request["campaign_id"],
        "candidate_id": job.candidate_id,
        "config_digest": request["config_digest"],
        "convergence_checked": False,
        "data_class": "SYNTHETIC",
        "input_digest": request["input_digest"],
        "objective_definition": request["objective_definition"],
        "objective_name": request["objective_name"],
        "objective_value": job.objective if job.accepted else None,
        "optimization_ready": False,
        "parameters": request["parameters"],
        "provenance": {
            "clock": "simulator_logical",
            "evaluator": request["objective_name"],
            "timing_basis": "simulator_logical",
        },
        "raw_result": {} if job.objective is None else {"synthetic_value": job.objective},
        "reason": "" if job.accepted else "simulated failure",
        "reference_exit_code": None,
        "request_id": job.request_id,
        "runtimes": {
            "reference_seconds": None,
            "silicon_seconds": None,
            "total_seconds": job.end - job.start,
        },
        "schema_version": 1,
        "silicon_exit_code": None,
        "status": "completed" if job.accepted else "failed",
        "timestamps": {
            "clock": "simulator_logical",
            "completed": job.end,
            "started": job.start,
        },
        "validation_state": "synthetic_exact" if job.accepted else "simulated_failure",
    }


def run_local_executor_demo(out_dir: Path) -> dict[str, object]:
    """Show out-of-order tells with a bounded thread pool.

    Sleeps are only a sequencing demonstration. They are not an HPC timing result.
    """
    from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait

    from adaptive.synthetic import BRANIN_DEFINITION, evaluate_problem

    destination = create_campaign(
        {
            "approved": True,
            "bo": {"chunk_size": 16, "fit_maxiter": 10, "mc_samples": 8, "torch_threads": 1},
            "budget": 4,
            "campaign_id": "local-executor-demo",
            "concurrency": 2,
            "data_class": "SYNTHETIC",
            "domain": {
                "approved": True,
                "variables": [
                    {"lower": -5.0, "name": "x1", "unit": "dimensionless", "upper": 10.0},
                    {"lower": 0.0, "name": "x2", "unit": "dimensionless", "upper": 15.0},
                ],
            },
            "evaluator": "branin",
            "notes": "SYNTHETIC local executor demonstration",
            "objective_definition": BRANIN_DEFINITION,
            "objective_name": "negated_branin",
            "on_model_error": "pause",
            "policy": "sobol_fixed",
            "pool_size": 16,
            "resources": {"threads_per_evaluation": 1, "timeout_seconds": None},
            "schema_version": 1,
            "seed": 0,
            "warmup": 2,
        },
        out_dir,
    )
    origin = time.perf_counter()
    inflight: dict[Future[tuple[dict[str, object], int]], dict[str, object]] = {}
    order: list[int] = []
    with ThreadPoolExecutor(max_workers=2) as pool:
        while True:
            current = status(destination)
            pending = expect_int(current["pending"], "pending")
            if (
                current["state"] in {"complete", "paused", "search_space_exhausted"}
                and pending == 0
            ):
                break
            slots = 2 - len(inflight)
            launched = False
            issued_now = expect_int(current["issued"], "issued")
            budget = expect_int(current["budget"], "budget")
            if current["state"] == "running" and slots > 0 and issued_now < budget:
                for request in ask(destination, slots):
                    issued = expect_int(request["issued_index"], "issued_index")
                    delay = 0.25 if issued == 0 else 0.04
                    start = time.perf_counter() - origin
                    future = pool.submit(
                        _local_job,
                        request,
                        delay,
                        start,
                        origin,
                        evaluate_problem,
                    )
                    inflight[future] = request
                    launched = True
            if launched:
                continue
            if not inflight:
                break
            done, _pending = wait(set(inflight), return_when=FIRST_COMPLETED)
            for future in done:
                envelope, issued_index = future.result()
                inflight.pop(future)
                tell(destination, envelope)
                order.append(issued_index)
    return {
        "completion_issued_order": order,
        "out_of_order": order != sorted(order),
        "timing_basis": "local_sleep_demo",
    }


def _local_job(
    request: dict[str, object],
    delay: float,
    start: float,
    origin: float,
    evaluate: Callable[[str, tuple[float, ...]], float],
) -> tuple[dict[str, object], int]:
    time.sleep(delay)
    values = tuple(_values(request))
    score = evaluate("branin", values)
    end = time.perf_counter() - origin
    job = SimulatedJob(
        request_id=str(request["request_id"]),
        candidate_id=str(request["candidate_id"]),
        issued_index=expect_int(request["issued_index"], "issued_index"),
        parameters=values,
        start=start,
        end=end,
        objective=score,
        accepted=True,
        status="completed",
    )
    envelope = _envelope(request, job)
    timestamps = envelope["timestamps"]
    if isinstance(timestamps, dict):
        timestamps["clock"] = "host_monotonic"
    envelope["provenance"] = {
        "clock": "host_monotonic",
        "evaluator": "negated_branin",
        "timing_basis": "local_sleep_demo",
    }
    return envelope, job.issued_index
