"""Policy rules shared by asynchronous BO, synchronous BO, Sobol, and random search.

Warmup points are the leading Sobol candidates and are issued by every policy
before that policy's own rule. Asynchronous BO does not wait for every warmup
result before a later GP selection; pending warmup points stay in ``X_pending``.
"""

from __future__ import annotations

from dataclasses import dataclass

from adaptive.domain import CandidatePool
from adaptive.errors import CampaignError, ModelFitError

POLICIES: frozenset[str] = frozenset({"bo_async", "bo_sync", "sobol_fixed", "random_fixed"})


@dataclass(frozen=True)
class Observation:
    parameters: tuple[float, ...]
    value: float


@dataclass(frozen=True)
class Decision:
    candidate_index: int
    candidate_id: str
    parameters: tuple[float, ...]
    reason: str
    acquisition: float | None
    metadata: dict[str, object]
    fit_seconds: float
    acquisition_seconds: float
    fallback: bool
    error: str | None = None


@dataclass(frozen=True)
class SelectionView:
    policy: str
    pool: CandidatePool
    bounds: tuple[tuple[float, float], ...]
    warmup: int
    issued_count: int
    reserved_ids: frozenset[str]
    pending_parameters: tuple[tuple[float, ...], ...]
    pending_ids: tuple[str, ...]
    observations: tuple[Observation, ...]
    on_model_error: str
    seed: int
    mc_samples: int
    chunk_size: int
    fit_maxiter: int
    torch_threads: int

    @property
    def dimension(self) -> int:
        return len(self.bounds)

    @property
    def minimum_observations(self) -> int:
        return max(4, self.dimension + 1)


def choose(view: SelectionView) -> Decision | None:
    if view.policy not in POLICIES:
        raise CampaignError(f"unknown policy {view.policy}")
    if view.issued_count < view.warmup:
        return _from_pool(view, _next_unused(view), "shared_warmup")
    if view.policy == "sobol_fixed":
        return _from_pool(view, _next_unused(view), "sobol_sequence")
    if view.policy == "random_fixed":
        return _from_pool(view, _next_random(view), "random_permutation")
    if _next_unused(view) is None:
        return None
    if len(view.observations) < view.minimum_observations:
        return _from_pool(view, _next_unused(view), "insufficient_observations")
    try:
        return _bayes(view)
    except ModelFitError as exc:
        if view.on_model_error == "sobol":
            decision = _from_pool(view, _next_unused(view), "model_error_sobol_fallback")
            if decision is None:
                return None
            metadata = dict(decision.metadata)
            metadata["model_error"] = str(exc)
            return Decision(
                candidate_index=decision.candidate_index,
                candidate_id=decision.candidate_id,
                parameters=decision.parameters,
                reason=decision.reason,
                acquisition=None,
                metadata=metadata,
                fit_seconds=0.0,
                acquisition_seconds=0.0,
                fallback=True,
                error=str(exc),
            )
        raise


def _next_unused(view: SelectionView) -> int | None:
    for candidate in view.pool.candidates:
        if candidate.candidate_id not in view.reserved_ids:
            return candidate.index
    return None


def _next_random(view: SelectionView) -> int | None:
    lookup = view.pool.by_id()
    for candidate_id in view.pool.random_order_ids:
        if candidate_id not in view.reserved_ids:
            return lookup[candidate_id].index
    return _next_unused(view)


def _from_pool(view: SelectionView, index: int | None, reason: str) -> Decision | None:
    if index is None:
        return None
    candidate = view.pool.candidates[index]
    return Decision(
        candidate_index=candidate.index,
        candidate_id=candidate.candidate_id,
        parameters=candidate.parameters,
        reason=reason,
        acquisition=None,
        metadata={"pending_ids": list(view.pending_ids), "observations": len(view.observations)},
        fit_seconds=0.0,
        acquisition_seconds=0.0,
        fallback=reason == "model_error_sobol_fallback",
    )


def _bayes(view: SelectionView) -> Decision:
    from adaptive.bo import select_qlognei

    eligible = [item for item in view.pool.candidates if item.candidate_id not in view.reserved_ids]
    if not eligible:
        raise ModelFitError("no eligible candidates remain")
    selection = select_qlognei(
        train_x=[list(item.parameters) for item in view.observations],
        train_y=[item.value for item in view.observations],
        pending_x=[list(item) for item in view.pending_parameters],
        candidate_x=[list(item.parameters) for item in eligible],
        candidate_indices=[item.index for item in eligible],
        bounds=[(lower, upper) for lower, upper in view.bounds],
        seed=view.seed + 10_000 + view.issued_count,
        mc_samples=view.mc_samples,
        chunk_size=view.chunk_size,
        fit_maxiter=view.fit_maxiter,
        torch_threads=view.torch_threads,
    )
    candidate = view.pool.candidates[selection.candidate_index]
    metadata = dict(selection.metadata)
    metadata["pending_ids"] = list(view.pending_ids)
    metadata["observations"] = len(view.observations)
    return Decision(
        candidate_index=candidate.index,
        candidate_id=candidate.candidate_id,
        parameters=candidate.parameters,
        reason="qlognei",
        acquisition=selection.acquisition,
        metadata=metadata,
        fit_seconds=selection.fit_seconds,
        acquisition_seconds=selection.acquisition_seconds,
        fallback=False,
    )
