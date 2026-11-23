"""Ordered numeric search domains and frozen finite candidate pools.

Synthetic variable names are mathematical coordinates. They are not approved
cell dimensions. A physical campaign must supply its own approved variables.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from adaptive.errors import INSTALL_HINT, CampaignError, MissingSearchDependencyError, PoolError
from adaptive.serialize import (
    expect_bool,
    expect_dict,
    expect_finite,
    expect_list,
    expect_str,
    sha256_json,
)

MAX_POOL_DRAW_FACTOR = 100


@dataclass(frozen=True)
class Variable:
    name: str
    lower: float
    upper: float
    unit: str
    step: float | None = None
    allowed: tuple[float, ...] | None = None

    def canonical(self, value: float) -> float:
        if value != value or value in (float("inf"), float("-inf")):
            raise CampaignError(f"{self.name} is not finite")
        if value < self.lower or value > self.upper:
            raise CampaignError(
                f"{self.name}={value} is outside [{self.lower}, {self.upper}] {self.unit}"
            )
        if self.allowed is not None:
            best_index = 0
            best_distance = abs(self.allowed[0] - value)
            for index, choice in enumerate(self.allowed):
                distance = abs(choice - value)
                if distance < best_distance:
                    best_index = index
                    best_distance = distance
            return self.allowed[best_index]
        if self.step is None:
            return float(value)
        index = int(round((value - self.lower) / self.step))
        snapped = self.lower + index * self.step
        if snapped < self.lower:
            snapped = self.lower
        if snapped > self.upper:
            snapped = self.upper
        return float(snapped)

    def grid_size(self) -> int | None:
        if self.allowed is not None:
            return len(self.allowed)
        if self.step is not None:
            return int(round((self.upper - self.lower) / self.step)) + 1
        return None


@dataclass(frozen=True)
class Domain:
    variables: tuple[Variable, ...]
    approved: bool

    @property
    def dimension(self) -> int:
        return len(self.variables)

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(item.name for item in self.variables)

    @property
    def units(self) -> tuple[str, ...]:
        return tuple(item.unit for item in self.variables)

    def canonical_point(self, values: Sequence[float]) -> tuple[float, ...]:
        if len(values) != self.dimension:
            raise CampaignError(
                f"expected {self.dimension} values in domain order {list(self.names)}"
            )
        return tuple(
            variable.canonical(float(value))
            for variable, value in zip(self.variables, values, strict=True)
        )

    def cardinality(self) -> int | None:
        total = 1
        for variable in self.variables:
            size = variable.grid_size()
            if size is None:
                return None
            total *= size
        return total


def parse_domain(payload: object) -> Domain:
    raw = expect_dict(payload, "domain")
    approved = expect_bool(raw.get("approved"), "domain.approved")
    variables_raw = expect_list(raw.get("variables"), "domain.variables")
    if not variables_raw and approved:
        raise CampaignError("an approved domain needs at least one search variable")
    variables: list[Variable] = []
    seen: set[str] = set()
    for entry in variables_raw:
        item = expect_dict(entry, "domain variable")
        name = expect_str(item.get("name"), "variable name")
        if name in seen:
            raise CampaignError(f"duplicate variable name {name}")
        seen.add(name)
        lower = expect_finite(item.get("lower"), f"{name}.lower")
        upper = expect_finite(item.get("upper"), f"{name}.upper")
        if lower > upper:
            raise CampaignError(f"{name} has lower bound above its upper bound")
        unit = expect_str(item.get("unit"), f"{name}.unit")
        step = None
        if "step" in item and item["step"] is not None:
            step = expect_finite(item["step"], f"{name}.step")
            if step <= 0:
                raise CampaignError(f"{name}.step must be positive")
        allowed: tuple[float, ...] | None = None
        if "allowed" in item and item["allowed"] is not None:
            allowed_list = expect_list(item["allowed"], f"{name}.allowed")
            if not allowed_list:
                raise CampaignError(f"{name}.allowed is empty")
            parsed = tuple(expect_finite(value, f"{name}.allowed") for value in allowed_list)
            if len(set(parsed)) != len(parsed):
                raise CampaignError(f"{name}.allowed contains duplicates")
            for value in parsed:
                if value < lower or value > upper:
                    raise CampaignError(f"{name}.allowed contains {value} outside bounds")
            allowed = parsed
        if step is not None and allowed is not None:
            raise CampaignError(f"{name} cannot set both step and allowed")
        variables.append(
            Variable(name=name, lower=lower, upper=upper, unit=unit, step=step, allowed=allowed)
        )
    return Domain(variables=tuple(variables), approved=approved)


@dataclass(frozen=True)
class Candidate:
    index: int
    candidate_id: str
    parameters: tuple[float, ...]

    def as_dict(self) -> dict[str, object]:
        return {
            "candidate_id": self.candidate_id,
            "index": self.index,
            "parameters": [float(value) for value in self.parameters],
        }


@dataclass(frozen=True)
class CandidatePool:
    candidates: tuple[Candidate, ...]
    names: tuple[str, ...]
    units: tuple[str, ...]
    generation: dict[str, object]
    warmup_ids: tuple[str, ...]
    random_order_ids: tuple[str, ...]
    table_digest: str

    def by_id(self) -> dict[str, Candidate]:
        return {item.candidate_id: item for item in self.candidates}


def _deterministic_permutation(indices: Sequence[int], seed: int) -> tuple[int, ...]:
    items = list(indices)
    for cursor in range(len(items) - 1, 0, -1):
        digest = hashlib.sha256(f"{seed}:{cursor}".encode()).digest()
        swap = int.from_bytes(digest[:8], "big") % (cursor + 1)
        items[cursor], items[swap] = items[swap], items[cursor]
    return tuple(items)


def generate_pool(
    domain: Domain,
    pool_size: int,
    seed: int,
    warmup: int,
    *,
    random_order_seed: int,
) -> CandidatePool:
    if pool_size < 1:
        raise PoolError("pool_size must be positive")
    if warmup < 1 or warmup > pool_size:
        raise PoolError("warmup must be at least 1 and no greater than the pool")
    cardinality = domain.cardinality()
    if cardinality is not None and cardinality < pool_size:
        raise PoolError(
            "declared domain cannot supply the requested unique pool: "
            f"cardinality {cardinality} < pool_size {pool_size}. "
            "No duplicate candidates will be added."
        )
    try:
        import torch
    except ImportError as exc:
        raise MissingSearchDependencyError(INSTALL_HINT) from exc
    # Pin the dtype so a previous GP fit cannot change the frozen candidate table.
    previous_dtype = torch.get_default_dtype()
    torch.set_default_dtype(torch.float64)
    try:
        engine = torch.quasirandom.SobolEngine(domain.dimension, scramble=True, seed=seed)
        lowers = [variable.lower for variable in domain.variables]
        spans = [variable.upper - variable.lower for variable in domain.variables]
        unique: dict[tuple[float, ...], tuple[float, ...]] = {}
        draws = 0
        limit = pool_size * MAX_POOL_DRAW_FACTOR
        while len(unique) < pool_size:
            if draws >= limit:
                raise PoolError(
                    "stopped after "
                    f"{draws} scrambled Sobol draws with {len(unique)} unique candidates; "
                    f"requested {pool_size}. Cardinality estimate: {cardinality}. "
                    "The search will not loop forever and will not repeat a candidate."
                )
            batch = min(pool_size, limit - draws)
            unit = engine.draw(batch).to(dtype=torch.float64)
            draws += batch
            for row_index in range(int(unit.shape[0])):
                raw: list[float] = []
                for axis in range(domain.dimension):
                    coordinate = float(unit[row_index, axis])
                    raw.append(lowers[axis] + coordinate * spans[axis])
                try:
                    canonical = domain.canonical_point(raw)
                except CampaignError:
                    continue
                unique.setdefault(canonical, canonical)
                if len(unique) == pool_size:
                    break
    finally:
        torch.set_default_dtype(previous_dtype)
    ordered = list(unique.values())
    candidates = tuple(
        Candidate(index=index, candidate_id=f"c{index:04d}", parameters=parameters)
        for index, parameters in enumerate(ordered)
    )
    generation: dict[str, object] = {
        "method": "scrambled_sobol",
        "seed": seed,
        "scramble": True,
        "pool_size": pool_size,
        "draws": draws,
        "cardinality": cardinality,
        "random_order_seed": random_order_seed,
        "names": list(domain.names),
        "units": list(domain.units),
        "bounds": [[variable.lower, variable.upper] for variable in domain.variables],
    }
    table = {
        "bounds": generation["bounds"],
        "candidates": [item.as_dict() for item in candidates],
        "generation": {
            "method": "scrambled_sobol",
            "pool_size": pool_size,
            "scramble": True,
            "seed": seed,
        },
        "names": list(domain.names),
        "units": list(domain.units),
    }
    digest = sha256_json(table)
    warmup_ids = tuple(item.candidate_id for item in candidates[:warmup])
    remaining = [item.index for item in candidates[warmup:]]
    permutation = _deterministic_permutation(remaining, random_order_seed)
    random_ids = tuple(candidates[index].candidate_id for index in permutation)
    return CandidatePool(
        candidates=candidates,
        names=domain.names,
        units=domain.units,
        generation=generation,
        warmup_ids=warmup_ids,
        random_order_ids=random_ids,
        table_digest=digest,
    )


def domain_to_dict(domain: Domain) -> dict[str, object]:
    variables: list[dict[str, object]] = []
    for variable in domain.variables:
        payload: dict[str, object] = {
            "lower": variable.lower,
            "name": variable.name,
            "unit": variable.unit,
            "upper": variable.upper,
        }
        if variable.step is not None:
            payload["step"] = variable.step
        if variable.allowed is not None:
            payload["allowed"] = [float(value) for value in variable.allowed]
        variables.append(payload)
    return {"approved": domain.approved, "variables": variables}


def pool_from_dict(payload: Mapping[str, object]) -> CandidatePool:
    names = tuple(
        expect_str(item, "pool name") for item in expect_list(payload.get("names"), "names")
    )
    units = tuple(
        expect_str(item, "pool unit") for item in expect_list(payload.get("units"), "units")
    )
    candidates: list[Candidate] = []
    for entry in expect_list(payload.get("candidates"), "candidates"):
        item = expect_dict(entry, "candidate")
        index = item.get("index")
        if isinstance(index, bool) or not isinstance(index, int):
            raise CampaignError("candidate index must be an integer")
        parameters = tuple(
            expect_finite(value, "parameter")
            for value in expect_list(item.get("parameters"), "parameters")
        )
        candidate_id = expect_str(item.get("candidate_id"), "candidate_id")
        candidates.append(Candidate(index=index, candidate_id=candidate_id, parameters=parameters))
    generation = expect_dict(payload.get("generation"), "generation")
    warmup_ids = tuple(
        expect_str(item, "warmup id")
        for item in expect_list(payload.get("warmup_ids"), "warmup_ids")
    )
    random_ids = tuple(
        expect_str(item, "random id")
        for item in expect_list(payload.get("random_order_ids"), "random_order_ids")
    )
    digest = expect_str(payload.get("table_digest"), "table_digest")
    return CandidatePool(
        candidates=tuple(candidates),
        names=names,
        units=units,
        generation=generation,
        warmup_ids=warmup_ids,
        random_order_ids=random_ids,
        table_digest=digest,
    )


def pool_to_dict(pool: CandidatePool) -> dict[str, object]:
    return {
        "candidates": [item.as_dict() for item in pool.candidates],
        "generation": pool.generation,
        "names": list(pool.names),
        "random_order_ids": list(pool.random_order_ids),
        "table_digest": pool.table_digest,
        "units": list(pool.units),
        "warmup_ids": list(pool.warmup_ids),
    }
