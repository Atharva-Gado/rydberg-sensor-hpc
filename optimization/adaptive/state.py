"""Filesystem campaign state: ask reserves a candidate, tell records one result.

One process holds the campaign lock across read, decide, and atomic replace.
The journal is the source of truth. A snapshot that is ahead of the journal, or
that disagrees with it, is refused. Pending reservations survive a restart.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from adaptive.contract import classify_result
from adaptive.domain import (
    CandidatePool,
    Domain,
    domain_to_dict,
    generate_pool,
    parse_domain,
    pool_from_dict,
    pool_to_dict,
)
from adaptive.errors import (
    CampaignError,
    ModelFitError,
    PreflightError,
    ResultRejected,
    ResumeError,
)
from adaptive.policies import POLICIES, Decision, Observation, SelectionView, choose
from adaptive.serialize import (
    algorithm_source_digest,
    dumps,
    expect_bool,
    expect_dict,
    expect_finite,
    expect_int,
    expect_list,
    expect_str,
    read_json,
    runtime_versions,
    sha256_file,
    sha256_json,
    versions_compatible,
    write_json,
)
from adaptive.synthetic import problem_spec

CONFIG_NAME = "config.json"
POOL_NAME = "pool.json"
EVENT_NAME = "events.jsonl"
SNAPSHOT_NAME = "snapshot.json"
PROVENANCE_NAME = "provenance.json"
LOCK_NAME = "campaign.lock"


@dataclass
class Derived:
    requests: list[dict[str, object]]
    paused: bool
    exhausted: bool
    last_error: str | None
    event_count: int

    def state_name(self, budget: int) -> str:
        pending = sum(1 for item in self.requests if item.get("state") == "pending")
        if self.paused:
            return "paused"
        if self.exhausted:
            return "search_space_exhausted"
        if len(self.requests) >= budget and pending == 0:
            return "complete"
        return "running"


@dataclass(frozen=True)
class Campaign:
    root: Path

    def ask(self, max_new: int) -> list[dict[str, object]]:
        return ask(self, max_new)

    def tell(self, envelope: Mapping[str, object]) -> dict[str, object]:
        return tell(self, envelope)

    def status(self) -> dict[str, object]:
        return status(self)


def create_campaign(config: Mapping[str, object], out_dir: str | Path) -> Campaign:
    """Validate, freeze the pool, then create the campaign directory."""
    normalized = normalize_config(config)
    destination = Path(out_dir)
    if destination.exists():
        raise CampaignError(f"{destination} already exists; start a new campaign directory")
    domain = parse_domain(normalized["domain"])
    _check_evaluator_domain(normalized, domain)
    seed = expect_int(normalized["seed"], "seed")
    pool = generate_pool(
        domain,
        expect_int(normalized["pool_size"], "pool_size"),
        seed,
        expect_int(normalized["warmup"], "warmup"),
        random_order_seed=seed + 7919,
    )
    destination.mkdir(parents=False)
    try:
        write_json(destination / CONFIG_NAME, normalized)
        write_json(destination / POOL_NAME, pool_to_dict(pool))
        config_digest = sha256_json(normalized)
        provenance = {
            "algorithm_source_digest": algorithm_source_digest(),
            "config_digest": config_digest,
            "config_file_sha256": sha256_file(destination / CONFIG_NAME),
            "note": (
                "report.py is outside algorithm_source_digest; plot changes do not block resume"
            ),
            "pool_file_sha256": sha256_file(destination / POOL_NAME),
            "table_digest": pool.table_digest,
            "versions": runtime_versions(),
        }
        write_json(destination / PROVENANCE_NAME, provenance)
        (destination / EVENT_NAME).write_text("", encoding="utf-8")
        (destination / LOCK_NAME).write_text("", encoding="utf-8")
        _append(
            destination,
            "created",
            {"campaign_id": normalized["campaign_id"], "config_digest": config_digest},
        )
        derived = _replay(_read_events(destination, repair=False), budget=_budget(normalized))
        _write_snapshot(destination, derived, _budget(normalized))
    except Exception:
        # The directory is incomplete. Leave it for inspection but surface the error.
        raise
    return Campaign(destination)


def open_campaign(path: str | Path) -> Campaign:
    campaign = Campaign(Path(path))
    with _locked(campaign.root):
        _load(campaign.root)
    return campaign


def plan_campaign(config: Mapping[str, object]) -> dict[str, object]:
    """Validate and describe a campaign without creating directories or reservations."""
    normalized = normalize_config(config)
    domain = parse_domain(normalized["domain"])
    _check_evaluator_domain(normalized, domain)
    seed = expect_int(normalized["seed"], "seed")
    pool = generate_pool(
        domain,
        expect_int(normalized["pool_size"], "pool_size"),
        seed,
        expect_int(normalized["warmup"], "warmup"),
        random_order_seed=seed + 7919,
    )
    return {
        "budget": normalized["budget"],
        "campaign_id": normalized["campaign_id"],
        "concurrency": normalized["concurrency"],
        "config_digest": sha256_json(normalized),
        "data_class": normalized["data_class"],
        "objective_name": normalized["objective_name"],
        "policy": normalized["policy"],
        "pool_size": len(pool.candidates),
        "table_digest": pool.table_digest,
        "warmup_ids": list(pool.warmup_ids),
    }


def ask(campaign: Campaign, max_new: int) -> list[dict[str, object]]:
    if isinstance(max_new, bool) or max_new < 1:
        raise CampaignError("max_new must be a positive integer")
    with _locked(campaign.root):
        config, pool, derived = _load(campaign.root)
        budget = _budget(config)
        state_name = derived.state_name(budget)
        if state_name in {"paused", "complete", "search_space_exhausted"}:
            return []
        pending = [item for item in derived.requests if item.get("state") == "pending"]
        if config["policy"] == "bo_sync" and pending:
            return []
        slots = _concurrency(config) - len(pending)
        remaining = budget - len(derived.requests)
        limit = min(max_new, slots, remaining)
        if limit <= 0:
            return []
        issued = list(derived.requests)
        reserved = {str(item["candidate_id"]) for item in issued}
        pending_ids = [str(item["candidate_id"]) for item in pending]
        pending_parameters = [_parameter_tuple(item) for item in pending]
        observations = _observations(issued)
        new_requests: list[dict[str, object]] = []
        failed: ModelFitError | None = None
        domain = parse_domain(config["domain"])
        for _ in range(limit):
            view = _view(
                config,
                pool,
                domain,
                issued_count=len(issued),
                reserved=frozenset(reserved),
                pending_ids=tuple(pending_ids),
                pending_parameters=tuple(pending_parameters),
                observations=tuple(observations),
            )
            try:
                decision = choose(view)
            except ModelFitError as exc:
                failed = exc
                break
            if decision is None:
                derived.exhausted = True
                break
            request = _request_record(config, pool, decision, issued_index=len(issued))
            new_requests.append(request)
            issued.append(request)
            reserved.add(decision.candidate_id)
            pending_ids.append(decision.candidate_id)
            pending_parameters.append(decision.parameters)
        for request in new_requests:
            _append(campaign.root, "reserved", {"request": request})
        if failed is not None:
            _append(campaign.root, "paused", {"error": str(failed)})
        elif derived.exhausted:
            _append(campaign.root, "exhausted", {"reason": "search_space_exhausted"})
        refreshed = _replay(_read_events(campaign.root, repair=False), budget=budget)
        _write_snapshot(campaign.root, refreshed, budget)
        if failed is not None:
            raise failed
        return [_public_request(item) for item in new_requests]


def tell(campaign: Campaign, envelope: Mapping[str, object]) -> dict[str, object]:
    with _locked(campaign.root):
        config, _pool, derived = _load(campaign.root)
        budget = _budget(config)
        try:
            canonical = dumps(dict(envelope))
        except (TypeError, ValueError) as exc:
            _append(
                campaign.root,
                "rejected",
                {"reason": f"result is not finite JSON: {exc}"},
            )
            _persist_replay(campaign.root, budget)
            raise ResultRejected(
                "result is not finite JSON; the pending slot was not released"
            ) from exc
        request_id = envelope.get("request_id")
        match = _find(derived.requests, request_id)
        if match is None:
            _append(
                campaign.root,
                "rejected",
                {"envelope": dict(envelope), "reason": "unknown or missing request_id"},
            )
            _persist_replay(campaign.root, budget)
            raise ResultRejected("unknown or missing request_id; the pending slot was not released")
        if match.get("state") != "pending":
            if match.get("result_canonical") == canonical:
                return {
                    "campaign_id": config["campaign_id"],
                    "request_id": request_id,
                    "status": "noop",
                }
            _append(
                campaign.root,
                "rejected",
                {
                    "envelope": dict(envelope),
                    "reason": "conflicting duplicate result",
                    "request_id": request_id,
                },
            )
            _persist_replay(campaign.root, budget)
            raise ResultRejected("conflicting duplicate result; history was not rewritten")
        try:
            classification = classify_result(
                envelope,
                request=match,
                campaign_data_class=str(config["data_class"]),
            )
        except ResultRejected as exc:
            _append(
                campaign.root,
                "rejected",
                {"envelope": dict(envelope), "reason": str(exc), "request_id": request_id},
            )
            _persist_replay(campaign.root, budget)
            raise
        _append(
            campaign.root,
            "result",
            {
                "envelope": dict(envelope),
                "kind": classification.kind,
                "objective_value": classification.objective_value,
                "reason": classification.reason,
                "request_id": request_id,
                "result_canonical": canonical,
            },
        )
        _persist_replay(campaign.root, budget)
        return {
            "accepted_objective": classification.objective_value,
            "campaign_id": config["campaign_id"],
            "kind": classification.kind,
            "reason": classification.reason,
            "request_id": request_id,
            "status": "recorded",
        }


def reconcile(
    campaign: Campaign,
    request_id: str,
    action: str,
    reason: str,
) -> dict[str, object]:
    """Close an ambiguous reservation without submitting it again."""
    if action not in {"fail", "cancel"}:
        raise CampaignError("reconcile action must be fail or cancel")
    if not reason.strip():
        raise CampaignError("reconcile requires an explicit reason; it does not resubmit")
    with _locked(campaign.root):
        config, _pool, derived = _load(campaign.root)
        match = _find(derived.requests, request_id)
        if match is None or match.get("state") != "pending":
            raise CampaignError("reconcile applies only to a pending request")
        kind = "failure" if action == "fail" else "cancel"
        envelope = {
            "objective_value": None,
            "reason": f"reconciled: {reason}",
            "request_id": request_id,
            "status": "failed" if action == "fail" else "cancelled",
        }
        _append(
            campaign.root,
            "result",
            {
                "envelope": envelope,
                "kind": kind,
                "objective_value": None,
                "reason": f"reconciled: {reason}",
                "request_id": request_id,
                "result_canonical": dumps(envelope),
            },
        )
        _persist_replay(campaign.root, _budget(config))
        return {"action": action, "request_id": request_id, "status": "recorded"}


def status(campaign: Campaign) -> dict[str, object]:
    with _locked(campaign.root):
        config, pool, derived = _load(campaign.root)
        return _status_dict(config, pool.table_digest, derived)


def read_events(path: str | Path) -> list[dict[str, object]]:
    """Read a copied campaign journal without taking the lock or repairing it."""
    return _read_events(Path(path), repair=False)


def read_config(path: str | Path) -> dict[str, object]:
    return expect_dict(read_json(Path(path) / CONFIG_NAME), "config")


def journal_view(path: str | Path) -> dict[str, object]:
    """Replay a campaign for reporting without locking, repairing, or resuming it.

    The stored algorithm digest is returned as historical provenance. It is not
    compared with the current source, and ``snapshot.json`` is not rewritten.
    Config, pool, and schema checks still apply.
    """
    root = Path(path)
    config = expect_dict(read_json(root / CONFIG_NAME), "config")
    provenance = expect_dict(read_json(root / PROVENANCE_NAME), "provenance")
    problems: list[str] = []
    if sha256_json(config) != provenance.get("config_digest"):
        problems.append("config digest")
    if sha256_file(root / CONFIG_NAME) != provenance.get("config_file_sha256"):
        problems.append("config bytes")
    if sha256_file(root / POOL_NAME) != provenance.get("pool_file_sha256"):
        problems.append("pool bytes")
    events = _read_events(root, repair=False)
    if not events or events[0].get("type") != "created":
        problems.append("journal schema")
    issued = 0
    terminal = 0
    accepted = 0
    failed_or_ineligible = 0
    paused = False
    fit_seconds = 0.0
    acquisition_seconds = 0.0
    fallback_count = 0
    slots: dict[str, dict[str, object]] = {}
    open_slots = 0
    budget = expect_int(config.get("budget"), "budget")
    concurrency = expect_int(config.get("concurrency"), "concurrency")
    legal_kinds = {"accept", "ineligible", "failure", "cancel"}
    for event in events:
        event_type = event.get("type")
        try:
            payload = expect_dict(event.get("payload"), "payload")
        except CampaignError:
            problems.append("event payload")
            continue
        if event_type == "reserved":
            try:
                request = expect_dict(payload.get("request"), "request")
            except CampaignError:
                problems.append("reserved request")
                continue
            request_id = request.get("request_id")
            if not isinstance(request_id, str) or request_id in slots:
                problems.append("duplicate or missing reservation")
                continue
            if issued >= budget:
                problems.append("issued past budget")
            slots[request_id] = {"request": request, "state": "pending"}
            issued += 1
            open_slots += 1
            if open_slots > concurrency:
                problems.append("concurrency overflow")
            fit_seconds += _optional_seconds(request.get("fit_seconds"))
            acquisition_seconds += _optional_seconds(request.get("acquisition_seconds"))
            if request.get("fallback") is True:
                fallback_count += 1
        elif event_type == "result":
            request_id = payload.get("request_id")
            if not isinstance(request_id, str) or request_id not in slots:
                problems.append("unknown terminal request")
                continue
            slot = slots[request_id]
            if slot.get("state") != "pending":
                problems.append(f"duplicate terminal {request_id}")
                continue
            kind = payload.get("kind")
            if kind not in legal_kinds:
                problems.append("illegal result transition")
                continue
            request_raw = slot.get("request")
            request = (
                cast(dict[str, object], request_raw) if isinstance(request_raw, dict) else None
            )
            envelope_raw = payload.get("envelope")
            if isinstance(envelope_raw, dict) and request is not None:
                envelope = cast(dict[str, object], envelope_raw)
                if envelope.get("candidate_id") not in {None, request.get("candidate_id")}:
                    problems.append("candidate identity")
                if envelope.get("input_digest") not in {None, request.get("input_digest")}:
                    problems.append("input identity")
            if kind == "accept":
                value = payload.get("objective_value")
                if (
                    isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or value != value
                    or value == float("inf")
                    or value == float("-inf")
                ):
                    problems.append("non-finite accepted objective")
                else:
                    accepted += 1
            else:
                failed_or_ineligible += 1
            slot["state"] = "terminal"
            terminal += 1
            open_slots -= 1
        elif event_type == "paused":
            paused = True
        elif event_type not in {"created", "exhausted", "rejected"}:
            problems.append(f"unknown event {event_type}")
    pending = issued - terminal
    if problems:
        state = "invalid"
    elif paused:
        state = "paused"
    elif pending > 0 or issued < budget:
        state = "running"
    else:
        state = "complete"
    return {
        "accepted": accepted,
        "acquisition_seconds": acquisition_seconds,
        "algorithm_source_digest": provenance.get("algorithm_source_digest"),
        "failed_or_ineligible": failed_or_ineligible,
        "fallback_count": fallback_count,
        "fit_seconds": fit_seconds,
        "integrity_error": "; ".join(problems) if problems else None,
        "issued": issued,
        "pending": pending,
        "state": state,
        "terminal": terminal,
        "versions": provenance.get("versions"),
    }


def _optional_seconds(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    return float(value)


def normalize_config(config: Mapping[str, object]) -> dict[str, object]:
    unknown = sorted(set(config) - _CONFIG_KEYS)
    if unknown:
        raise PreflightError(f"unknown campaign config keys: {', '.join(unknown)}")
    if config.get("schema_version") != 1:
        raise PreflightError("campaign schema_version must be 1")
    campaign_id = expect_str(config.get("campaign_id"), "campaign_id")
    if not campaign_id.replace(".", "").replace("_", "").replace("-", "").isalnum():
        raise PreflightError(
            "campaign_id may contain only letters, numbers, dot, underscore, and dash"
        )
    policy = expect_str(config.get("policy"), "policy")
    if policy not in POLICIES:
        raise PreflightError(f"policy must be one of {sorted(POLICIES)}")
    seed = expect_int(config.get("seed"), "seed")
    budget = expect_int(config.get("budget"), "budget")
    concurrency = expect_int(config.get("concurrency"), "concurrency")
    warmup = expect_int(config.get("warmup"), "warmup")
    pool_size = expect_int(config.get("pool_size"), "pool_size")
    if min(seed, budget, concurrency, warmup, pool_size) < 0 or budget < 1:
        raise PreflightError(
            "seed, budget, concurrency, warmup, and pool_size must be non-negative"
        )
    if concurrency < 1:
        raise PreflightError("concurrency must be at least 1")
    if warmup < concurrency:
        raise PreflightError("warmup must be at least the concurrency cap")
    if warmup > budget:
        raise PreflightError("warmup cannot exceed the evaluation budget")
    if warmup > pool_size:
        raise PreflightError("warmup cannot exceed the candidate pool")
    evaluator = expect_str(config.get("evaluator"), "evaluator")
    if evaluator not in {"branin", "hartmann3", "openems", "manual"}:
        raise PreflightError("evaluator must be branin, hartmann3, openems, or manual")
    data_class = expect_str(config.get("data_class"), "data_class")
    if data_class not in {"SYNTHETIC", "OPENEMS_VALIDATED", "OPENEMS_PRELIMINARY"}:
        raise PreflightError(
            "campaign data_class must be SYNTHETIC, OPENEMS_VALIDATED, or OPENEMS_PRELIMINARY"
        )
    allow_preliminary = config.get("allow_preliminary_optimization", False)
    if allow_preliminary is not False:
        allow_preliminary = expect_bool(
            allow_preliminary, "allow_preliminary_optimization"
        )
    if allow_preliminary and data_class != "OPENEMS_PRELIMINARY":
        raise PreflightError(
            "allow_preliminary_optimization is only valid for an OPENEMS_PRELIMINARY campaign"
        )
    approved = expect_bool(config.get("approved"), "approved")
    objective_name = expect_str(config.get("objective_name"), "objective_name")
    objective_definition = expect_str(config.get("objective_definition"), "objective_definition")
    on_model_error = expect_str(config.get("on_model_error"), "on_model_error")
    if on_model_error not in {"pause", "sobol"}:
        raise PreflightError("on_model_error must be pause or sobol")
    domain = parse_domain(config.get("domain"))
    bo = _normalize_bo(config.get("bo"), policy)
    resources = _normalize_resources(config.get("resources"))
    notes = config.get("notes", "")
    if not isinstance(notes, str):
        raise PreflightError("notes must be a string")
    normalized: dict[str, object] = {
        "approved": approved,
        "bo": bo,
        "budget": budget,
        "campaign_id": campaign_id,
        "concurrency": concurrency,
        "data_class": data_class,
        "domain": domain_to_dict(domain),
        "evaluator": evaluator,
        "notes": notes,
        "objective_definition": objective_definition,
        "objective_name": objective_name,
        "on_model_error": on_model_error,
        "policy": policy,
        "pool_size": pool_size,
        "resources": resources,
        "schema_version": 1,
        "seed": seed,
        "warmup": warmup,
    }
    if evaluator in {"branin", "hartmann3"}:
        spec = problem_spec(evaluator)
        if data_class != "SYNTHETIC":
            raise PreflightError("analytic evaluators train only SYNTHETIC campaigns")
        if (
            objective_name != spec.objective_name
            or objective_definition != spec.objective_definition
        ):
            raise PreflightError(
                "analytic objective text does not match the installed benchmark definition"
            )
        normalized["label"] = "SYNTHETIC"
    elif evaluator == "manual" and data_class == "SYNTHETIC":
        normalized["label"] = "SYNTHETIC"
    elif evaluator in {"manual", "openems"} and data_class == "OPENEMS_VALIDATED":
        _require_physical_approval(approved, domain, objective_name, objective_definition)
        if evaluator == "openems":
            _preflight_openems(config, approved, domain, data_class, objective_name)
            baseline = expect_str(config.get("baseline_config"), "baseline_config")
            baseline_path = Path(baseline)
            if not baseline_path.is_file():
                raise PreflightError(f"baseline config does not exist: {baseline}")
            profile = expect_dict(config.get("environment_profile"), "environment_profile")
            if "real_execution_enabled" not in profile:
                raise PreflightError("environment_profile.real_execution_enabled is required")
            expect_bool(profile.get("real_execution_enabled"), "real_execution_enabled")
            normalized["baseline_config"] = baseline
            normalized["baseline_sha256"] = sha256_file(baseline_path)
            normalized["environment_profile"] = profile
        normalized["label"] = "OPENEMS_UNVALIDATED"
    elif data_class == "OPENEMS_PRELIMINARY":
        if allow_preliminary is not True:
            raise PreflightError(
                "OPENEMS_PRELIMINARY requires allow_preliminary_optimization true. "
                "Without that opt-in, preliminary results stay out of the model."
            )
        if evaluator not in {"manual", "openems"}:
            raise PreflightError("preliminary search uses the manual or openems evaluator")
        if not domain.approved or not domain.variables:
            raise PreflightError(
                "preliminary search still needs an explicit domain. "
                "allow_preliminary_optimization does not approve parameter names, units, or bounds."
            )
        if objective_name != "mean_field_enhancement":
            raise PreflightError(
                "the provisional preliminary objective name is mean_field_enhancement"
            )
        if not objective_definition.strip():
            raise PreflightError("preliminary objective_definition is empty")
        normalized["allow_preliminary_optimization"] = True
        normalized["label"] = "OPENEMS_PRELIMINARY"
        if evaluator == "openems":
            baseline = expect_str(config.get("baseline_config"), "baseline_config")
            baseline_path = Path(baseline)
            if not baseline_path.is_file():
                raise PreflightError(f"baseline config does not exist: {baseline}")
            profile = expect_dict(config.get("environment_profile"), "environment_profile")
            if "real_execution_enabled" not in profile:
                raise PreflightError("environment_profile.real_execution_enabled is required")
            expect_bool(profile.get("real_execution_enabled"), "real_execution_enabled")
            normalized["baseline_config"] = baseline
            normalized["baseline_sha256"] = sha256_file(baseline_path)
            normalized["environment_profile"] = profile
    else:
        raise PreflightError(
            "manual campaigns accept SYNTHETIC data only; a physical campaign must use "
            "OPENEMS_VALIDATED with approved domain, model, and objective metadata"
        )
    return normalized


_CONFIG_KEYS = frozenset(
    {
        "allow_preliminary_optimization",
        "approved",
        "baseline_config",
        "bo",
        "budget",
        "campaign_id",
        "concurrency",
        "data_class",
        "domain",
        "environment_profile",
        "evaluator",
        "notes",
        "objective_definition",
        "objective_name",
        "on_model_error",
        "policy",
        "pool_size",
        "resources",
        "schema_version",
        "seed",
        "warmup",
    }
)


def _require_physical_approval(
    approved: bool,
    domain: Domain,
    objective_name: str,
    objective_definition: str,
) -> None:
    """Physical campaigns cannot skip approval by choosing the manual evaluator."""
    if not approved or not domain.approved:
        raise PreflightError(
            "physical campaign is not approved. Domain, model, and objective metadata "
            "must be approved before a directory is created. The manual evaluator does not "
            "bypass this check, and no solver ran."
        )
    if not domain.variables:
        raise PreflightError("approved physical domain has no search variables")
    if objective_name != "mean_field_enhancement":
        raise PreflightError("the provisional physical objective name is mean_field_enhancement")
    if not objective_definition.strip():
        raise PreflightError("physical objective_definition is empty")


def _preflight_openems(
    config: Mapping[str, object],
    approved: bool,
    domain: Domain,
    data_class: str,
    objective_name: str,
) -> None:
    if not approved or not domain.approved:
        raise PreflightError(
            "openEMS campaign is not approved. Nick still needs to set search-variable "
            "names, units, and bounds. No campaign directory was created and no solver ran."
        )
    if not domain.variables:
        raise PreflightError("approved openEMS domain has no search variables")
    if data_class != "OPENEMS_VALIDATED":
        raise PreflightError("an approved physical campaign expects data_class OPENEMS_VALIDATED")
    if objective_name != "mean_field_enhancement":
        raise PreflightError("the provisional physical objective name is mean_field_enhancement")
    if "baseline_config" not in config or "environment_profile" not in config:
        raise PreflightError("openEMS adapter baseline_config or environment_profile is missing")


def _check_evaluator_domain(config: Mapping[str, object], domain: Domain) -> None:
    evaluator = str(config["evaluator"])
    if evaluator not in {"branin", "hartmann3"}:
        return
    spec = problem_spec(evaluator)
    actual = tuple((item.name, item.lower, item.upper, item.unit) for item in domain.variables)
    if actual != spec.variables:
        raise PreflightError(
            f"{evaluator} domain does not match the published bounds {spec.variables}"
        )


def _normalize_bo(value: object, policy: str) -> dict[str, object]:
    if value is None:
        if policy in {"bo_async", "bo_sync"}:
            raise PreflightError("bo settings are required for a Bayesian policy")
        value = {}
    raw = expect_dict(value, "bo")
    mc_samples = expect_int(raw.get("mc_samples", 128), "bo.mc_samples")
    chunk_size = expect_int(raw.get("chunk_size", 128), "bo.chunk_size")
    fit_maxiter = expect_int(raw.get("fit_maxiter", 50), "bo.fit_maxiter")
    torch_threads = expect_int(raw.get("torch_threads", 1), "bo.torch_threads")
    if min(mc_samples, chunk_size, fit_maxiter, torch_threads) < 1:
        raise PreflightError("bo numeric settings must be positive")
    return {
        "chunk_size": chunk_size,
        "fit_maxiter": fit_maxiter,
        "mc_samples": mc_samples,
        "torch_threads": torch_threads,
    }


def memory_bytes(value: str) -> int:
    """Parse a campaign memory size. The accepted form is ``512m`` or ``1g``."""
    match = re.fullmatch(r"([1-9]\d*)([kmg])?", value.lower())
    if match is None:
        raise PreflightError(f"{value} is not a positive memory size such as 512m")
    number = int(match.group(1))
    unit = match.group(2) or ""
    scale = {"": 1, "k": 1024, "m": 1024**2, "g": 1024**3}
    return number * scale[unit]


def _memory_text(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise PreflightError(f"{name} must be a positive size such as 512m")
    try:
        memory_bytes(value)
    except PreflightError as exc:
        raise PreflightError(f"{name} must be a positive size such as 512m") from exc
    return value.lower()


def _normalize_resources(value: object) -> dict[str, object]:
    if value is None:
        return {"threads_per_evaluation": 1, "timeout_seconds": None}
    raw = expect_dict(value, "resources")
    threads = expect_int(raw.get("threads_per_evaluation", 1), "resources.threads_per_evaluation")
    if threads < 1:
        raise PreflightError("threads_per_evaluation must be positive")
    timeout = raw.get("timeout_seconds", None)
    if timeout is not None:
        timeout = expect_int(timeout, "resources.timeout_seconds")
        if timeout < 1:
            raise PreflightError("timeout_seconds must be positive when set")
    normalized: dict[str, object] = {
        "threads_per_evaluation": threads,
        "timeout_seconds": timeout,
    }
    for name in (
        "reference_timeout_seconds",
        "silicon_timeout_seconds",
        "case_timeout_seconds",
        "cpu_budget",
        "workers",
    ):
        if name not in raw:
            continue
        stage_limit = expect_int(raw.get(name), f"resources.{name}")
        if stage_limit < 1:
            raise PreflightError(f"resources.{name} must be positive when set")
        normalized[name] = stage_limit
    for name in ("memory", "memory_budget"):
        if name not in raw:
            continue
        normalized[name] = _memory_text(raw.get(name), f"resources.{name}")
    workers = normalized.get("workers")
    cpu_budget = normalized.get("cpu_budget")
    if isinstance(workers, int) and isinstance(cpu_budget, int) and workers * threads > cpu_budget:
        raise PreflightError("workers times threads_per_evaluation must fit in cpu_budget")
    return normalized


def _budget(config: Mapping[str, object]) -> int:
    return expect_int(config["budget"], "budget")


def _concurrency(config: Mapping[str, object]) -> int:
    return expect_int(config["concurrency"], "concurrency")


def _load(root: Path) -> tuple[dict[str, object], CandidatePool, Derived]:
    if not (root / CONFIG_NAME).is_file() or not (root / EVENT_NAME).is_file():
        raise ResumeError(f"{root} is not a complete campaign directory")
    config = expect_dict(read_json(root / CONFIG_NAME), "config")
    provenance = expect_dict(read_json(root / PROVENANCE_NAME), "provenance")
    if sha256_json(config) != provenance.get("config_digest"):
        raise ResumeError(
            "config.json does not match the stored config digest; start a new campaign"
        )
    if sha256_file(root / CONFIG_NAME) != provenance.get("config_file_sha256"):
        raise ResumeError("config.json bytes changed; start a new campaign")
    if sha256_file(root / POOL_NAME) != provenance.get("pool_file_sha256"):
        raise ResumeError("pool.json bytes changed; start a new campaign")
    if provenance.get("algorithm_source_digest") != algorithm_source_digest():
        raise ResumeError(
            "source-version mismatch: algorithm source changed since this campaign was created. "
            "Plot-only edits do not cause this. Resume it with the recorded source version. "
            "Start a new campaign; this one was not modified."
        )
    try:
        stored_versions = expect_dict(provenance.get("versions"), "versions")
    except CampaignError as exc:
        raise ResumeError("provenance versions are missing") from exc
    mismatch = versions_compatible(stored_versions)
    if mismatch is not None:
        raise ResumeError(f"{mismatch}. Start a new campaign.")
    pool = pool_from_dict(expect_dict(read_json(root / POOL_NAME), "pool"))
    if pool.table_digest != provenance.get("table_digest"):
        raise ResumeError("pool table digest does not match provenance")
    events = _read_events(root, repair=True)
    derived = _replay(events, budget=_budget(config))
    _check_snapshot(root, derived, _budget(config))
    return config, pool, derived


def _check_snapshot(root: Path, derived: Derived, budget: int) -> None:
    path = root / SNAPSHOT_NAME
    if not path.is_file():
        _write_snapshot(root, derived, budget)
        return
    try:
        snapshot = expect_dict(read_json(path), "snapshot")
    except (OSError, CampaignError, ValueError):
        _write_snapshot(root, derived, budget)
        return
    recorded = snapshot.get("event_count")
    if isinstance(recorded, bool) or not isinstance(recorded, int):
        _write_snapshot(root, derived, budget)
        return
    if recorded > derived.event_count:
        raise ResumeError(
            "snapshot is ahead of the journal. Refusing to invent the missing events. "
            "Start a new campaign if this directory is corrupt."
        )
    digest = _state_digest(derived, budget)
    if recorded == derived.event_count and snapshot.get("state_digest") != digest:
        raise ResumeError(
            "snapshot disagrees with the journal at the same event count. "
            "Refusing to pick a half-consistent state."
        )
    if recorded != derived.event_count or snapshot.get("state_digest") != digest:
        _write_snapshot(root, derived, budget)


def _state_digest(derived: Derived, budget: int) -> str:
    return sha256_json(
        {
            "exhausted": derived.exhausted,
            "last_error": derived.last_error,
            "paused": derived.paused,
            "requests": derived.requests,
            "state": derived.state_name(budget),
        }
    )


def _write_snapshot(root: Path, derived: Derived, budget: int) -> None:
    write_json(
        root / SNAPSHOT_NAME,
        {
            "event_count": derived.event_count,
            "exhausted": derived.exhausted,
            "last_error": derived.last_error,
            "paused": derived.paused,
            "requests": derived.requests,
            "state": derived.state_name(budget),
            "state_digest": _state_digest(derived, budget),
        },
    )


def _persist_replay(root: Path, budget: int) -> Derived:
    derived = _replay(_read_events(root, repair=False), budget=budget)
    _write_snapshot(root, derived, budget)
    return derived


def _append(root: Path, event_type: str, payload: dict[str, object]) -> None:
    existing = _read_events(root, repair=False)
    event = {"payload": payload, "seq": len(existing) + 1, "type": event_type}
    with (root / EVENT_NAME).open("a", encoding="utf-8") as handle:
        handle.write(dumps(event) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def _read_events(root: Path, *, repair: bool) -> list[dict[str, object]]:
    path = root / EVENT_NAME
    text = path.read_text(encoding="utf-8")
    repaired = False
    if text and not text.endswith("\n"):
        repaired = True
        newline = text.rfind("\n")
        text = "" if newline < 0 else text[: newline + 1]
        if repair:
            temporary = path.with_name(path.name + ".tmp")
            temporary.write_text(text, encoding="utf-8")
            temporary.replace(path)
    events: list[dict[str, object]] = []
    if not text:
        return events
    for line_number, line in enumerate(text.splitlines(), start=1):
        try:
            payload = expect_dict(json.loads(line), "event")
        except (CampaignError, ValueError) as exc:
            raise ResumeError(f"event line {line_number} is corrupt: {exc}") from exc
        seq = payload.get("seq")
        if seq != line_number:
            raise ResumeError(f"event sequence broke at line {line_number}")
        events.append(payload)
    if repaired and not repair:
        return events
    return events


def _replay(events: list[dict[str, object]], *, budget: int) -> Derived:
    del budget
    requests: list[dict[str, object]] = []
    paused = False
    exhausted = False
    last_error: str | None = None
    if not events or events[0].get("type") != "created":
        raise ResumeError("journal is missing the campaign_created event")
    for event in events:
        event_type = event.get("type")
        payload = expect_dict(event.get("payload"), "event payload")
        if event_type == "created":
            continue
        if event_type == "reserved":
            request = expect_dict(payload.get("request"), "reserved request")
            requests.append(request)
            continue
        if event_type == "paused":
            paused = True
            error = payload.get("error")
            last_error = error if isinstance(error, str) else "model error"
            continue
        if event_type == "exhausted":
            exhausted = True
            continue
        if event_type == "rejected":
            continue
        if event_type == "result":
            request_id = payload.get("request_id")
            updated: list[dict[str, object]] = []
            found = False
            for request in requests:
                if request.get("request_id") != request_id:
                    updated.append(request)
                    continue
                found = True
                kind = payload.get("kind")
                state = {
                    "accept": "accepted",
                    "ineligible": "ineligible",
                    "failure": "failed",
                    "cancel": "cancelled",
                }.get(str(kind))
                if state is None:
                    raise ResumeError(f"unknown result kind {kind}")
                replacement = dict(request)
                replacement["state"] = state
                replacement["objective_value"] = payload.get("objective_value")
                replacement["result_reason"] = payload.get("reason")
                replacement["result_canonical"] = payload.get("result_canonical")
                updated.append(replacement)
            if not found:
                raise ResumeError(f"result for unknown request {request_id}")
            requests = updated
            continue
        raise ResumeError(f"unknown event type {event_type}")
    return Derived(
        requests=requests,
        paused=paused,
        exhausted=exhausted,
        last_error=last_error,
        event_count=len(events),
    )


def _request_record(
    config: Mapping[str, object],
    pool: CandidatePool,
    decision: Decision,
    issued_index: int,
) -> dict[str, object]:
    names = list(pool.names)
    units = {name: unit for name, unit in zip(names, pool.units, strict=True)}
    parameters = {
        name: float(value) for name, value in zip(names, decision.parameters, strict=True)
    }
    from adaptive.serialize import digest_parameters

    config_digest = sha256_json(dict(config))
    resources = expect_dict(config["resources"], "resources")
    return {
        "acquisition": decision.acquisition,
        "acquisition_seconds": decision.acquisition_seconds,
        "campaign_id": config["campaign_id"],
        "candidate_id": decision.candidate_id,
        "candidate_index": decision.candidate_index,
        "config_digest": config_digest,
        "config_snapshot": CONFIG_NAME,
        "evaluation_id": f"req-{issued_index:04d}",
        "expected_data_class": config["data_class"],
        "fallback": decision.fallback,
        "fit_seconds": decision.fit_seconds,
        "input_digest": digest_parameters(names, list(pool.units), decision.parameters),
        "issued_index": issued_index,
        "objective_definition": config["objective_definition"],
        "objective_name": config["objective_name"],
        "objective_value": None,
        "parameter_values": [float(value) for value in decision.parameters],
        "parameters": parameters,
        "pool_digest": pool.table_digest,
        "request_id": f"req-{issued_index:04d}",
        "resources": resources,
        "result_canonical": None,
        "schema_version": 1,
        "selection_metadata": decision.metadata,
        "selection_reason": decision.reason,
        "state": "pending",
        "units": units,
    }


def _public_request(request: Mapping[str, object]) -> dict[str, object]:
    keys = (
        "campaign_id",
        "candidate_id",
        "candidate_index",
        "config_digest",
        "config_snapshot",
        "evaluation_id",
        "expected_data_class",
        "input_digest",
        "issued_index",
        "objective_definition",
        "objective_name",
        "parameter_values",
        "parameters",
        "pool_digest",
        "request_id",
        "resources",
        "schema_version",
        "selection_reason",
        "units",
    )
    return {key: request[key] for key in keys}


def _view(
    config: Mapping[str, object],
    pool: CandidatePool,
    domain: Domain,
    *,
    issued_count: int,
    reserved: frozenset[str],
    pending_ids: tuple[str, ...],
    pending_parameters: tuple[tuple[float, ...], ...],
    observations: tuple[Observation, ...],
) -> SelectionView:
    bo = expect_dict(config["bo"], "bo")
    return SelectionView(
        policy=str(config["policy"]),
        pool=pool,
        bounds=tuple((item.lower, item.upper) for item in domain.variables),
        warmup=expect_int(config["warmup"], "warmup"),
        issued_count=issued_count,
        reserved_ids=reserved,
        pending_parameters=pending_parameters,
        pending_ids=pending_ids,
        observations=observations,
        on_model_error=str(config["on_model_error"]),
        seed=expect_int(config["seed"], "seed"),
        mc_samples=expect_int(bo["mc_samples"], "mc_samples"),
        chunk_size=expect_int(bo["chunk_size"], "chunk_size"),
        fit_maxiter=expect_int(bo["fit_maxiter"], "fit_maxiter"),
        torch_threads=expect_int(bo["torch_threads"], "torch_threads"),
    )


def _observations(requests: list[dict[str, object]]) -> list[Observation]:
    found: list[Observation] = []
    for request in requests:
        if request.get("state") != "accepted":
            continue
        value = request.get("objective_value")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        score = expect_finite(value, "objective_value")
        found.append(Observation(_parameter_tuple(request), score))
    return found


def _parameter_tuple(request: Mapping[str, object]) -> tuple[float, ...]:
    try:
        values = expect_list(request.get("parameter_values"), "parameter_values")
    except CampaignError as exc:
        raise CampaignError("request is missing ordered parameter_values") from exc
    if not values:
        raise CampaignError("request is missing ordered parameter_values")
    return tuple(expect_finite(value, "parameter_values") for value in values)


def _find(requests: list[dict[str, object]], request_id: object) -> dict[str, object] | None:
    if not isinstance(request_id, str):
        return None
    for request in requests:
        if request.get("request_id") == request_id:
            return request
    return None


def _status_dict(
    config: Mapping[str, object], table_digest: str, derived: Derived
) -> dict[str, object]:
    budget = _budget(config)
    accepted = [item for item in derived.requests if item.get("state") == "accepted"]
    best: float | None = None
    best_id: str | None = None
    for item in accepted:
        value = item.get("objective_value")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        if best is None or float(value) > best:
            best = float(value)
            candidate = item.get("candidate_id")
            best_id = candidate if isinstance(candidate, str) else None
    fallback = sum(1 for item in derived.requests if item.get("fallback") is True)
    return {
        "accepted": len(accepted),
        "best_candidate_id": best_id,
        "best_objective": best,
        "budget": budget,
        "campaign_id": config["campaign_id"],
        "data_class": config["data_class"],
        "failed": sum(
            1 for item in derived.requests if item.get("state") in {"failed", "cancelled"}
        ),
        "fallback_count": fallback,
        "ineligible": sum(1 for item in derived.requests if item.get("state") == "ineligible"),
        "issued": len(derived.requests),
        "label": config.get("label"),
        "last_error": derived.last_error,
        "pending": sum(1 for item in derived.requests if item.get("state") == "pending"),
        "policy": config["policy"],
        "pool_digest": table_digest,
        "schema_version": 1,
        "state": derived.state_name(budget),
    }


@contextmanager
def _locked(root: Path) -> Generator[None, None, None]:
    lock_path = root / LOCK_NAME
    if not lock_path.is_file():
        raise ResumeError(f"{root} has no campaign lock")
    handle = lock_path.open("a+")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()
