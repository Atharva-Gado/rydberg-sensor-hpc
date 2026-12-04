"""Analytic benchmarks and deterministic simulated durations.

Objectives are negated minimization benchmarks, so the controller maximizes.
None of these values are field-enhancement ratios.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass

from adaptive.errors import INSTALL_HINT, CampaignError, MissingSearchDependencyError
from adaptive.serialize import dumps

BRANIN_DEFINITION = (
    "Maximize the negation of the Branin function on [-5, 10] x [0, 15]. "
    "SYNTHETIC analytic benchmark; not a field-enhancement ratio."
)
HARTMANN_DEFINITION = (
    "Maximize the negation of the Hartmann-3 function on the unit cube. "
    "SYNTHETIC analytic benchmark; not a field-enhancement ratio."
)
BRANIN_CONTINUOUS_MAXIMUM = -0.397887
HARTMANN3_CONTINUOUS_MAXIMUM = 3.86278


@dataclass(frozen=True)
class ProblemSpec:
    name: str
    evaluator: str
    objective_name: str
    objective_definition: str
    variables: tuple[tuple[str, float, float, str], ...]
    continuous_maximum: float


PROBLEMS: dict[str, ProblemSpec] = {
    "branin": ProblemSpec(
        name="branin",
        evaluator="branin",
        objective_name="negated_branin",
        objective_definition=BRANIN_DEFINITION,
        variables=(("x1", -5.0, 10.0, "dimensionless"), ("x2", 0.0, 15.0, "dimensionless")),
        continuous_maximum=BRANIN_CONTINUOUS_MAXIMUM,
    ),
    "hartmann3": ProblemSpec(
        name="hartmann3",
        evaluator="hartmann3",
        objective_name="negated_hartmann3",
        objective_definition=HARTMANN_DEFINITION,
        variables=(
            ("x1", 0.0, 1.0, "dimensionless"),
            ("x2", 0.0, 1.0, "dimensionless"),
            ("x3", 0.0, 1.0, "dimensionless"),
        ),
        continuous_maximum=HARTMANN3_CONTINUOUS_MAXIMUM,
    ),
}


def problem_spec(name: str) -> ProblemSpec:
    try:
        return PROBLEMS[name]
    except KeyError as exc:
        raise CampaignError(f"unknown synthetic problem {name}") from exc


def evaluate_problem(name: str, parameters: Sequence[float]) -> float:
    """Evaluate a negated BoTorch test function. The sign is part of the contract.

    Hartmann constants follow the ambient default dtype at construction. This
    function pins float64 for that construction and restores the previous dtype,
    so campaign order and the caller's default cannot change the score.
    """
    try:
        import torch
        from botorch.test_functions import Branin, Hartmann
    except ImportError as exc:
        raise MissingSearchDependencyError(INSTALL_HINT) from exc
    if name not in {"branin", "hartmann3"}:
        raise CampaignError(f"unknown synthetic problem {name}")
    previous = torch.get_default_dtype()
    torch.set_default_dtype(torch.float64)
    try:
        point = torch.tensor(list(parameters), dtype=torch.float64)
        if name == "branin":
            value = Branin(negate=True, dtype=torch.float64)(point)
        else:
            value = Hartmann(dim=3, negate=True, dtype=torch.float64)(point)
        return float(value)
    finally:
        torch.set_default_dtype(previous)


def finite_pool_maximum(name: str, points: Sequence[Sequence[float]]) -> float:
    """Offline finite-pool optimum for regret. Selection code must not call this."""
    if not points:
        raise CampaignError("cannot score an empty pool")
    best = evaluate_problem(name, points[0])
    for point in points[1:]:
        value = evaluate_problem(name, point)
        if value > best:
            best = value
    return best


def heterogeneous_duration(
    parameters: Sequence[float],
    *,
    seed: int,
    low: float,
    high: float,
) -> float:
    """Positive bounded duration from coordinates and a seed, independent of policy."""
    if low <= 0 or high < low:
        raise CampaignError("duration bounds must be positive and ordered")
    payload = dumps({"seed": seed, "values": [float(value) for value in parameters]})
    digest = hashlib.sha256(payload.encode("utf-8")).digest()
    unit = int.from_bytes(digest[:8], "big") / float(2**64)
    return low + (high - low) * unit
