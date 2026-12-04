"""Pure search-quality and simulated-schedule metrics.

Attempt-index curves use the dispatched prefix. A later request that finishes
first does not stand in for an earlier issued attempt. Completion order is a
separate series. Virtual slot time is not host time and is not cluster time.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class Attempt:
    issued_index: int
    start: float
    end: float
    objective: float | None
    accepted: bool
    timing_known: bool = True


def prefix_best(attempts: Sequence[Attempt]) -> list[float | None]:
    """Best objective on the contiguous dispatched prefix.

    The series stops at the first missing issued index. A later completed
    request does not fill that hole, and an initial failure stays null until
    the first accepted observation.
    """
    by_index = {item.issued_index: item for item in attempts}
    best: float | None = None
    series: list[float | None] = []
    index = 0
    while index in by_index:
        item = by_index[index]
        if item.accepted and item.objective is not None and (best is None or item.objective > best):
            best = item.objective
        series.append(best)
        index += 1
    return series


def completion_best(attempts: Sequence[Attempt]) -> list[float | None]:
    """Best objective in completion order.

    Attempts with an unknown clock are listed after the timed ones, in issued
    order. Their placeholder endpoint is not used, so an unknown observation
    is not treated as time zero.
    """
    known = sorted(
        (item for item in attempts if item.timing_known),
        key=lambda item: (item.end, item.issued_index),
    )
    unknown = sorted(
        (item for item in attempts if not item.timing_known),
        key=lambda item: item.issued_index,
    )
    ordered = [*known, *unknown]
    best: float | None = None
    series: list[float | None] = []
    for item in ordered:
        if item.accepted and item.objective is not None and (best is None or item.objective > best):
            best = item.objective
        series.append(best)
    return series


def time_to_target(
    attempts: Sequence[Attempt],
    target: float,
) -> dict[str, object]:
    """Separate the first real attainment from dispatched-prefix readiness.

    ``actual_first_hit_time`` is the completion time of the earliest accepted
    result that meets the target. ``dispatched_prefix_ready_time`` waits until
    every earlier issued attempt has also finished, which can be much later
    when completion order differs from dispatch order.
    """
    by_index = {item.issued_index: item for item in attempts}
    prefix_best_value: float | None = None
    prefix_ready: dict[str, object] = {
        "dispatched_prefix_evaluations": None,
        "dispatched_prefix_ready_time": None,
    }
    index = 0
    while index in by_index:
        item = by_index[index]
        if (
            item.accepted
            and item.objective is not None
            and (prefix_best_value is None or item.objective > prefix_best_value)
        ):
            prefix_best_value = item.objective
        if prefix_best_value is not None and prefix_best_value >= target:
            window = [by_index[position] for position in range(index + 1)]
            if all(candidate.timing_known for candidate in window):
                prefix_ready = {
                    "dispatched_prefix_evaluations": index + 1,
                    "dispatched_prefix_ready_time": max(candidate.end for candidate in window),
                }
            break
        index += 1
    qualifying = [
        item
        for item in attempts
        if item.timing_known
        and item.accepted
        and item.objective is not None
        and item.objective >= target
    ]
    meaning = {
        "actual_first_hit_meaning": (
            "earliest known completion time of an accepted result at the target"
        ),
        "dispatched_prefix_meaning": (
            "contiguous issued prefix 0..k-1, unknown until that prefix exists"
        ),
        "evaluations_to_target_meaning": (
            "completed observations with known times at or before the actual first hit"
        ),
    }
    if not qualifying:
        return {
            "actual_first_hit_time": None,
            "evaluations_to_target": None,
            "status": "not_reached",
            **prefix_ready,
            **meaning,
        }
    first = min(qualifying, key=lambda item: (item.end, item.issued_index))
    completed_by_hit = sum(
        1 for item in attempts if item.timing_known and item.end <= first.end
    )
    return {
        "actual_first_hit_time": first.end,
        "evaluations_to_target": completed_by_hit,
        "status": "reached",
        **prefix_ready,
        **meaning,
    }


def completion_curve(attempts: Sequence[Attempt]) -> tuple[list[float], list[float | None]]:
    """Best objective against elapsed time.

    The two lists have the same length. Only observations with a known clock
    are included. An unknown-time result is omitted rather than drawn at zero,
    a later score is not drawn at an earlier time, and a known-time failure
    stays null until the next accepted observation.
    """
    ordered = sorted(
        (item for item in attempts if item.timing_known),
        key=lambda item: (item.end, item.issued_index),
    )
    best: float | None = None
    times: list[float] = []
    values: list[float | None] = []
    for item in ordered:
        if item.accepted and item.objective is not None and (best is None or item.objective > best):
            best = item.objective
        times.append(item.end)
        values.append(best)
    return times, values


def schedule_summary(
    attempts: Sequence[Attempt],
    *,
    concurrency: int,
    submit_time: float,
) -> dict[str, float]:
    if not attempts:
        raise ValueError("schedule summary needs at least one attempt")
    first_start = min(item.start for item in attempts)
    last_end = max(item.end for item in attempts)
    makespan = last_end - first_start
    busy = sum(item.end - item.start for item in attempts)
    capacity = concurrency * makespan
    idle = capacity - busy
    return {
        "busy_slot_seconds": busy,
        "capacity_slot_seconds": capacity,
        "first_start": first_start,
        "idle_slot_seconds": idle,
        "last_end": last_end,
        "makespan_first_start_to_last_end": makespan,
        "occupancy": busy / capacity if capacity else 0.0,
        "submission_to_end": last_end - submit_time,
        "terminal_throughput": len(attempts) / makespan if makespan else 0.0,
    }


def median_iqr(values: Sequence[float]) -> dict[str, float]:
    """Median and quartiles using NumPy's linear percentile index."""
    ordered = sorted(float(item) for item in values)
    if not ordered:
        raise ValueError("median_iqr requires at least one value")
    return {
        "median": _linear_quantile(ordered, 0.50),
        "q25": _linear_quantile(ordered, 0.25),
        "q75": _linear_quantile(ordered, 0.75),
    }


def _linear_quantile(ordered: list[float], probability: float) -> float:
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * probability
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    weight = position - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight
