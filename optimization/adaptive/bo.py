"""Gaussian-process selection with qLogNoisyExpectedImprovement.

The selector sees completed observations and pending coordinates only. It does
not read analytic optima, unevaluated true scores, or future durations.
Pending points are passed as ``X_pending`` and are never used as training labels.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import cast

from adaptive.errors import INSTALL_HINT, MissingSearchDependencyError, ModelFitError

NOISE_FLOOR = 1e-6
KERNEL_NAME = "ScaleKernel(MaternKernel(nu=2.5, ard_num_dims=dimension))"


@dataclass(frozen=True)
class BoSelection:
    candidate_index: int
    acquisition: float
    scores: tuple[float, ...]
    candidate_indices: tuple[int, ...]
    fit_seconds: float
    acquisition_seconds: float
    metadata: dict[str, object]


def limit_numeric_threads(threads: int = 1) -> int:
    """Cap PyTorch threads so the optimizer does not occupy solver CPUs."""
    import torch

    torch.set_num_threads(threads)
    try:
        torch.set_num_interop_threads(threads)
    except RuntimeError:
        # Interop threads can only be set once per process.
        pass
    return int(torch.get_num_threads())


def select_qlognei(
    *,
    train_x: list[list[float]],
    train_y: list[float],
    pending_x: list[list[float]],
    candidate_x: list[list[float]],
    candidate_indices: list[int],
    bounds: list[tuple[float, float]],
    seed: int,
    mc_samples: int,
    chunk_size: int,
    fit_maxiter: int,
    torch_threads: int = 1,
) -> BoSelection:
    """Fit one GP and maximize qLogNEI over the finite candidate list.

    Chunks share one model, one pending set, and one Sobol sampler seed.
    Exact acquisition ties break toward the smaller candidate index.
    """
    if len(train_x) != len(train_y) or not train_x:
        raise ModelFitError("GP training data is empty or misaligned")
    if len(candidate_x) != len(candidate_indices) or not candidate_x:
        raise ModelFitError("candidate list is empty or misaligned")
    if chunk_size < 1 or mc_samples < 1:
        raise ModelFitError("mc_samples and chunk_size must be positive")
    try:
        import torch
        from botorch.acquisition.logei import qLogNoisyExpectedImprovement
        from botorch.fit import fit_gpytorch_mll  # pyright: ignore[reportUnknownVariableType]
        from botorch.models import SingleTaskGP
        from botorch.models.transforms.input import Normalize
        from botorch.models.transforms.outcome import Standardize
        from botorch.sampling.normal import SobolQMCNormalSampler
        from gpytorch.constraints import GreaterThan  # pyright: ignore[reportMissingTypeStubs]
        from gpytorch.kernels import MaternKernel, ScaleKernel  # pyright: ignore[reportMissingTypeStubs]
        from gpytorch.likelihoods import GaussianLikelihood  # pyright: ignore[reportMissingTypeStubs]
        from gpytorch.mlls import ExactMarginalLogLikelihood  # pyright: ignore[reportMissingTypeStubs]
    except ImportError as exc:
        raise MissingSearchDependencyError(INSTALL_HINT) from exc

    actual_threads = limit_numeric_threads(torch_threads)
    previous_dtype = torch.get_default_dtype()
    previous_rng = torch.get_rng_state()
    try:
        with torch.random.fork_rng():  # pyright: ignore[reportUnknownMemberType]
            # One recorded seed covers fitting, retries, and baseline pruning.
            # qLogNEI prune_baseline builds a sampler with torch.randint when no
            # sampler is passed, so the main MC sampler seed is not sufficient.
            torch.manual_seed(seed)  # pyright: ignore[reportUnknownMemberType]
            torch.set_default_dtype(torch.float64)
            try:
                dimension = len(bounds)
                lower = [item[0] for item in bounds]
                upper = [item[1] for item in bounds]
                bound_tensor = torch.tensor([lower, upper], dtype=torch.float64)
                train_x_tensor = torch.tensor(train_x, dtype=torch.float64)
                train_y_tensor = torch.tensor(train_y, dtype=torch.float64).unsqueeze(-1)
                likelihood = GaussianLikelihood(noise_constraint=GreaterThan(NOISE_FLOOR))
                model = SingleTaskGP(
                    train_X=train_x_tensor,
                    train_Y=train_y_tensor,
                    likelihood=likelihood,
                    covar_module=ScaleKernel(MaternKernel(nu=2.5, ard_num_dims=dimension)),
                    input_transform=Normalize(d=dimension, bounds=bound_tensor),
                    outcome_transform=Standardize(m=1),
                )
                marginal = ExactMarginalLogLikelihood(model.likelihood, model)
                fit_started = time.perf_counter()
                try:
                    fit_gpytorch_mll(
                        marginal,
                        optimizer_kwargs={"options": {"maxiter": fit_maxiter}},
                    )
                except Exception as exc:
                    raise ModelFitError(f"GP fit failed: {exc}") from exc
                fit_seconds = time.perf_counter() - fit_started
                model.eval()
                pending_tensor = None
                if pending_x:
                    pending_tensor = torch.tensor(pending_x, dtype=torch.float64)
                sampler = SobolQMCNormalSampler(sample_shape=torch.Size([mc_samples]), seed=seed)
                try:
                    acquisition = qLogNoisyExpectedImprovement(
                        model=model,
                        X_baseline=train_x_tensor,
                        sampler=sampler,
                        X_pending=pending_tensor,
                        prune_baseline=True,
                        incremental=True,
                    )
                except Exception as exc:
                    raise ModelFitError(f"qLogNEI construction failed: {exc}") from exc
                full_baseline = getattr(acquisition, "X_baseline", None)
                baseline_rows = (
                    int(full_baseline.shape[-2]) if full_baseline is not None else len(train_x)
                )
                score_started = time.perf_counter()
                try:
                    scores = _score_chunks(
                        acquisition=acquisition,
                        candidate_x=candidate_x,
                        chunk_size=chunk_size,
                    )
                except Exception as exc:
                    raise ModelFitError(f"qLogNEI scoring failed: {exc}") from exc
                acquisition_seconds = time.perf_counter() - score_started
                winner = tie_safe_index(candidate_indices, scores)
                import botorch
                import gpytorch  # pyright: ignore[reportMissingTypeStubs]

                metadata: dict[str, object] = {
                    "acquisition_class": "qLogNoisyExpectedImprovement",
                    "acquisition_meaning": "utility, not a physical score",
                    "kernel": KERNEL_NAME,
                    "nu": 2.5,
                    "noise_floor": NOISE_FLOOR,
                    "noise_floor_meaning": (
                        "numerical likelihood floor, not an empirical mesh-error estimate"
                    ),
                    "input_transform": "Normalize",
                    "outcome_transform": "Standardize",
                    "mc_samples": mc_samples,
                    "sampler": "SobolQMCNormalSampler",
                    "decision_seed": seed,
                    "rng_policy": "scoped_fork_rng",
                    "sampler_seed": seed,
                    "chunk_size": chunk_size,
                    "incremental": True,
                    "prune_baseline": True,
                    "pending_rows": len(pending_x),
                    "training_rows": len(train_x),
                    "full_baseline_rows": baseline_rows,
                    "dtype": "float64",
                    "device": "cpu",
                    "torch_threads": actual_threads,
                    "fit": "fit_gpytorch_mll",
                    "fit_maxiter": fit_maxiter,
                    "torch_version": torch.__version__,
                    "botorch_version": botorch.__version__,
                    "gpytorch_version": gpytorch.__version__,
                }
                return BoSelection(
                    candidate_index=candidate_indices[winner],
                    acquisition=scores[winner],
                    scores=tuple(scores),
                    candidate_indices=tuple(candidate_indices),
                    fit_seconds=fit_seconds,
                    acquisition_seconds=acquisition_seconds,
                    metadata=metadata,
                )
            finally:
                torch.set_default_dtype(previous_dtype)
    finally:
        torch.set_default_dtype(previous_dtype)
        torch.set_rng_state(previous_rng)


def score_candidates_for_test(
    *,
    train_x: list[list[float]],
    train_y: list[float],
    pending_x: list[list[float]],
    candidate_x: list[list[float]],
    bounds: list[tuple[float, float]],
    seed: int,
    mc_samples: int,
    chunk_size: int,
    fit_maxiter: int,
) -> list[float]:
    """Score every candidate. Tests compare chunk sizes on one fitted decision."""
    indices = list(range(len(candidate_x)))
    selection = select_qlognei(
        train_x=train_x,
        train_y=train_y,
        pending_x=pending_x,
        candidate_x=candidate_x,
        candidate_indices=indices,
        bounds=bounds,
        seed=seed,
        mc_samples=mc_samples,
        chunk_size=chunk_size,
        fit_maxiter=fit_maxiter,
    )
    return list(selection.scores)


def _score_chunks(
    *,
    acquisition: object,
    candidate_x: list[list[float]],
    chunk_size: int,
) -> list[float]:
    import torch
    from torch import Tensor

    scorer = cast(Callable[[Tensor], Tensor], acquisition)
    scores: list[float] = []
    with torch.inference_mode():
        for start in range(0, len(candidate_x), chunk_size):
            chunk = candidate_x[start : start + chunk_size]
            tensor = torch.tensor(chunk, dtype=torch.float64).unsqueeze(-2)
            flat = scorer(tensor).detach().reshape(-1).to(dtype=torch.float64)
            listed = cast(list[float], flat.detach().reshape(-1).tolist())  # pyright: ignore[reportUnknownMemberType]
            scores.extend(listed)
    if len(scores) != len(candidate_x):
        raise ModelFitError(
            f"acquisition returned {len(scores)} scores for {len(candidate_x)} candidates"
        )
    return scores


def tie_safe_index(indices: list[int], scores: list[float]) -> int:
    """Pick the higher utility. Exact ties keep the smaller candidate index.

    NaN and +infinity are invalid numerical output and raise ``ModelFitError``.
    Negative infinity is a valid log-utility meaning zero improvement: it loses
    to every finite score and ties with other negative infinities by index.
    """
    if len(indices) != len(scores) or not indices:
        raise ModelFitError("acquisition scores are empty or misaligned")
    for score in scores:
        if score != score or score == float("inf"):
            raise ModelFitError("acquisition returned NaN or +infinity")
    order = sorted(range(len(indices)), key=lambda position: indices[position])
    best_position = order[0]
    best_score = scores[best_position]
    for position in order[1:]:
        if scores[position] > best_score:
            best_position = position
            best_score = scores[position]
    return best_position
