"""Recompute synthetic tables and plots from a copied study directory.

Metrics come from the event journals and the frozen pools. A stored summary is
not required. Synthetic rows are refused if a physical campaign is mixed in.
"""

from __future__ import annotations

import csv
from collections import defaultdict
from pathlib import Path
from typing import Any, cast

from adaptive.domain import pool_from_dict
from adaptive.errors import CampaignError
from adaptive.metrics import Attempt, median_iqr, prefix_best, schedule_summary, time_to_target
from adaptive.serialize import (
    expect_dict,
    expect_finite,
    expect_int,
    expect_list,
    read_json,
    write_json,
)
from adaptive.state import journal_view, read_config, read_events
from adaptive.synthetic import finite_pool_maximum

COMPARISON_FIELDS = (
    "budget",
    "data_class",
    "duration_high",
    "duration_low",
    "duration_model",
    "duration_seed",
    "evaluator",
    "objective_definition",
    "pool_size",
    "problem",
    "table_digest",
    "threads_per_evaluation",
    "timeout_seconds",
    "timing_basis",
    "warmup",
)


def write_report(study_dir: Path, out_dir: Path | None = None) -> Path:
    destination = study_dir / "report" if out_dir is None else out_dir
    destination.mkdir(parents=True, exist_ok=True)
    manifest = expect_dict(read_json(study_dir / "manifest.json"), "manifest")
    if manifest.get("label") != "SYNTHETIC":
        raise CampaignError("refusing to write an unlabeled or non-synthetic chart")
    targets = expect_dict(manifest.get("targets"), "targets")
    expected, duration_defaults = _expected_study(study_dir)
    rows: list[dict[str, object]] = []
    series_rows: list[dict[str, object]] = []
    excluded: list[dict[str, object]] = []
    optima: dict[str, float] = {}
    present: set[str] = set()
    for entry in expect_list(manifest.get("campaigns"), "campaigns"):
        item = expect_dict(entry, "campaign")
        present.add(str(item["campaign_id"]))
        relative = str(item["relative_path"])
        campaign_dir = study_dir / relative
        config = read_config(campaign_dir)
        if config.get("data_class") != "SYNTHETIC" or config.get("label") != "SYNTHETIC":
            raise CampaignError("synthetic and physical campaigns cannot share this chart")
        pool = pool_from_dict(expect_dict(read_json(campaign_dir / "pool.json"), "pool"))
        digest = pool.table_digest
        if digest not in optima:
            optima[digest] = _finite_pool_maximum(
                str(item["problem"]),
                [candidate.parameters for candidate in pool.candidates],
            )
        attempts = _attempts(campaign_dir)
        viewed = journal_view(campaign_dir)
        row, prefix, completion, elapsed_time, elapsed_best = _row(
            item,
            config,
            attempts,
            optima[digest],
            targets,
            viewed,
            duration_defaults,
            digest,
        )
        factor = None if expected is None else expected.get(str(item["campaign_id"]))
        identity = _identity_errors(
            item,
            config,
            digest,
            factor if isinstance(factor, dict) else None,
        )
        if identity:
            row["exclusion_reason"] = "identity: " + ", ".join(identity)
            row["aggregate_eligible"] = False
        elif expected is not None and row["campaign_id"] not in expected:
            row["exclusion_reason"] = "unexpected_campaign"
            row["aggregate_eligible"] = False
        rows.append(row)
        if row["aggregate_eligible"] is not True:
            excluded.append(row)
        series_rows.append(
            {
                "actual_first_hit_time": row["actual_first_hit_time"],
                "campaign_id": item["campaign_id"],
                "comparison": item["comparison"],
                "completion_best": completion,
                "completion_order": list(range(1, len(completion) + 1)),
                "concurrency": row["concurrency"],
                "dispatched_prefix_ready_time": row["dispatched_prefix_ready_time"],
                "elapsed_best": elapsed_best,
                "elapsed_time": elapsed_time,
                "policy": item["policy"],
                "eligible": row["aggregate_eligible"] is True,
                "exclusion_reason": row["exclusion_reason"],
                "prefix_best": prefix,
                "problem": item["problem"],
                "seed": item["seed"],
            }
        )
    if expected is not None:
        for campaign_id, factor in sorted(expected.items()):
            if campaign_id in present:
                continue
            missing = {
                "aggregate_eligible": False,
                "campaign_id": campaign_id,
                "comparison": factor["comparison"],
                "concurrency": factor["concurrency"],
                "exclusion_reason": "missing_campaign",
                "issued": 0,
                "pending": None,
                "policy": factor["policy"],
                "problem": factor["problem"],
                "scheduling": factor["scheduling"],
                "seed": factor["seed"],
                "state": "missing",
                "terminal": 0,
            }
            excluded.append(missing)
    _exclude_cross_policy(rows, excluded)
    complete_rows = [row for row in rows if row.get("aggregate_eligible") is True]
    if expected is not None:
        complete_rows = _drop_incomplete_groups(complete_rows, expected, excluded)
    eligible_ids = {str(row["campaign_id"]) for row in complete_rows}
    for series in series_rows:
        series["eligible"] = str(series["campaign_id"]) in eligible_ids
    ordinary = [series for series in series_rows if series["eligible"] is True]
    censored = [series for series in series_rows if series["eligible"] is not True]
    _write_csv(destination / "per_seed.csv", rows)
    _write_csv(destination / "excluded.csv", excluded)
    aggregates = _aggregates(complete_rows)
    _write_csv(destination / "aggregate.csv", aggregates)
    _write_csv(destination / "overhead.csv", _overhead(complete_rows))
    write_json(destination / "prefix_best.json", {"label": "SYNTHETIC", "rows": ordinary})
    write_json(
        destination / "censored_prefix.json",
        {"label": "SYNTHETIC_CENSORED", "rows": censored},
    )
    _plots(destination, complete_rows, ordinary)
    summary = {
        "accepted": _tally(rows, "accepted"),
        "aggregate_campaigns": len(complete_rows),
        "campaigns": len(rows),
        "coverage": "complete" if expected is not None and not excluded else (
            "manifest_only" if expected is None else "incomplete"
        ),
        "excluded": len(excluded),
        "failed_or_ineligible": _tally(rows, "failed_or_ineligible"),
        "issued": _tally(rows, "issued"),
        "label": "SYNTHETIC",
        "optima_by_pool_digest": optima,
        "pending": _tally(rows, "pending"),
        "read_only": True,
        "terminal": _tally(rows, "terminal"),
        "timing_basis": "simulator_logical",
    }
    write_json(destination / "summary.json", summary)
    return destination


def _finite_pool_maximum(name: str, points: list[tuple[float, ...]]) -> float:
    """Score the frozen pool in float64 so the ambient default dtype cannot move regret."""
    import torch

    previous = torch.get_default_dtype()
    torch.set_default_dtype(torch.float64)
    try:
        return finite_pool_maximum(name, points)
    finally:
        torch.set_default_dtype(previous)


def assert_comparable(
    rows: list[dict[str, object]],
    vary: str,
    *,
    ignore: tuple[str, ...] = (),
) -> None:
    if vary not in {"policy", "scheduling", "concurrency", "seed"}:
        raise CampaignError(f"unsupported comparison factor {vary}")
    if len(rows) < 2:
        return
    baseline = rows[0]
    for row in rows[1:]:
        for field in COMPARISON_FIELDS:
            if field == vary or field in ignore:
                continue
            if row.get(field) != baseline.get(field):
                raise CampaignError(
                    f"incompatible comparison group: {field} is {row.get(field)!r} "
                    f"versus {baseline.get(field)!r} while varying {vary}"
                )


def _attempts(campaign_dir: Path) -> list[Attempt]:
    reserved: dict[str, dict[str, object]] = {}
    results: dict[str, dict[str, object]] = {}
    for event in read_events(campaign_dir):
        event_type = event.get("type")
        payload = expect_dict(event.get("payload"), "payload")
        if event_type == "reserved":
            request = expect_dict(payload.get("request"), "request")
            reserved[str(request["request_id"])] = request
        elif event_type == "result":
            results[str(payload["request_id"])] = payload
    attempts: list[Attempt] = []
    for request_id, request in reserved.items():
        result = results.get(request_id)
        if result is None:
            continue
        envelope_raw = result.get("envelope")
        started: object = None
        completed: object = None
        if isinstance(envelope_raw, dict):
            timestamps_raw = cast(dict[str, object], envelope_raw).get("timestamps")
            if isinstance(timestamps_raw, dict):
                timestamps = cast(dict[str, object], timestamps_raw)
                started = timestamps.get("started")
                completed = timestamps.get("completed")
        timing_known = started is not None and completed is not None
        accepted = result.get("kind") == "accept"
        raw_objective = result.get("objective_value")
        objective = None
        if (
            accepted
            and isinstance(raw_objective, (int, float))
            and not isinstance(raw_objective, bool)
        ):
            objective = float(raw_objective)
        attempts.append(
            Attempt(
                issued_index=expect_int(request["issued_index"], "issued_index"),
                start=expect_finite(started, "started") if timing_known else 0.0,
                end=expect_finite(completed, "completed") if timing_known else 0.0,
                objective=objective,
                accepted=accepted,
                timing_known=timing_known,
            )
        )
    return attempts


def _expected_study(
    study_dir: Path,
) -> tuple[dict[str, dict[str, object]] | None, dict[str, object]]:
    config_path = study_dir / "study_config.json"
    if not config_path.is_file():
        return None, {}
    from adaptive.study import expected_factors, load_study_config

    raw = load_study_config(config_path)
    factors = {str(factor["campaign_id"]): factor for factor in expected_factors(config_path)}
    primary = expect_dict(raw.get("primary"), "primary")
    duration = expect_dict(primary.get("duration"), "duration")
    return factors, duration


def _drop_incomplete_groups(
    rows: list[dict[str, object]],
    expected: dict[str, dict[str, object]],
    excluded: list[dict[str, object]],
) -> list[dict[str, object]]:
    expected_seeds: dict[tuple[object, ...], set[object]] = defaultdict(set)
    for factor in expected.values():
        if factor.get("comparison") != "primary":
            continue
        key = (factor["problem"], factor["policy"], factor["scheduling"], factor["concurrency"])
        expected_seeds[key].add(factor["seed"])
    grouped: dict[tuple[object, ...], list[dict[str, object]]] = defaultdict(list)
    for row in rows:
        if row.get("comparison") != "primary":
            grouped[("ablation", row["campaign_id"])].append(row)
            continue
        key = (row["problem"], row["policy"], row["scheduling"], row["concurrency"])
        grouped[key].append(row)
    kept: list[dict[str, object]] = []
    for key, members in grouped.items():
        if key in expected_seeds:
            observed = {member["seed"] for member in members}
            if observed != expected_seeds[key]:
                for member in members:
                    member["aggregate_eligible"] = False
                    member["exclusion_reason"] = "incomplete_study_coverage"
                    excluded.append(member)
                continue
        kept.extend(members)
    return kept


def _overhead(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    groups: dict[tuple[object, ...], list[dict[str, object]]] = defaultdict(list)
    for row in rows:
        groups[(row["problem"], row["policy"], row["concurrency"])].append(row)
    output: list[dict[str, object]] = []
    for key, members in sorted(groups.items()):
        for metric in ("fit_seconds", "acquisition_seconds"):
            values: list[float] = []
            for item in members:
                raw_metric = item.get(metric)
                if isinstance(raw_metric, float):
                    values.append(raw_metric)
            if len(values) != len(members) or not values:
                continue
            stats = median_iqr(values)
            output.append(
                {
                    "concurrency": key[2],
                    "median": stats["median"],
                    "metric": metric,
                    "n": len(values),
                    "policy": key[1],
                    "problem": key[0],
                    "q25": stats["q25"],
                    "q75": stats["q75"],
                }
            )
    return output


def _identity_errors(
    item: dict[str, object],
    config: dict[str, object],
    pool_digest: str,
    expected: dict[str, object] | None,
) -> list[str]:
    problems: list[str] = []
    if item.get("policy") != config.get("policy"):
        problems.append("policy")
    if item.get("seed") != config.get("seed"):
        problems.append("seed")
    if item.get("concurrency") != config.get("concurrency"):
        problems.append("concurrency")
    if item.get("table_digest") != pool_digest:
        problems.append("pool")
    resources = expect_dict(config.get("resources"), "resources")
    if (
        "threads_per_evaluation" in item
        and item.get("threads_per_evaluation") != resources.get("threads_per_evaluation")
    ):
        problems.append("threads")
    if expected is not None:
        for key in ("policy", "seed", "concurrency", "scheduling", "problem"):
            if expected.get(key) != item.get(key):
                problems.append(f"expected {key}")
        if expected.get("concurrency") != config.get("concurrency"):
            problems.append("expected concurrency")
        if expected.get("policy") != config.get("policy"):
            problems.append("expected policy")
    return problems


def _exclude_cross_policy(
    rows: list[dict[str, object]],
    excluded: list[dict[str, object]],
) -> None:
    grouped: dict[tuple[object, ...], list[dict[str, object]]] = defaultdict(list)
    for row in rows:
        if row.get("comparison") != "primary" or row.get("aggregate_eligible") is not True:
            continue
        key = (row["problem"], row["seed"], row["scheduling"], row["concurrency"])
        grouped[key].append(row)
    for members in grouped.values():
        try:
            assert_comparable(members, vary="policy")
        except CampaignError:
            for member in members:
                member["aggregate_eligible"] = False
                member["exclusion_reason"] = "cross_policy_identity"
                excluded.append(member)


def _row(
    item: dict[str, object],
    config: dict[str, object],
    attempts: list[Attempt],
    optimum: float,
    targets: dict[str, object],
    viewed: dict[str, object],
    duration_defaults: dict[str, object],
    pool_digest: str,
) -> tuple[
    dict[str, object],
    list[float | None],
    list[float | None],
    list[float],
    list[float | None],
]:
    from adaptive.metrics import completion_best, completion_curve

    best_series = prefix_best(attempts) if attempts else []
    completion = completion_best(attempts) if attempts else []
    elapsed_time, elapsed_best = completion_curve(attempts) if attempts else ([], [])
    numeric_prefix = [value for value in best_series if isinstance(value, float)]
    best = numeric_prefix[-1] if numeric_prefix else None
    target = expect_finite(targets[str(item["problem"])], "target")
    reached = time_to_target(attempts, target) if attempts else {
        "actual_first_hit_time": None,
        "dispatched_prefix_evaluations": None,
        "dispatched_prefix_ready_time": None,
        "evaluations_to_target": None,
        "status": "not_reached",
    }
    pending = viewed["pending"]
    complete = (
        viewed["integrity_error"] is None
        and viewed["state"] == "complete"
        and pending == 0
        and viewed["issued"] == config["budget"]
    )
    timing_computable = complete and bool(attempts) and all(item.timing_known for item in attempts)
    schedule = (
        schedule_summary(
            attempts,
            concurrency=expect_int(config["concurrency"], "concurrency"),
            submit_time=expect_finite(item["submit_time"], "submit_time"),
        )
        if timing_computable
        else {}
    )
    resources = expect_dict(config["resources"], "resources")
    regret = None if best is None or not complete else optimum - best
    reason = viewed["integrity_error"]
    if reason is None and not complete:
        reason = "pending reservations; objective and makespan are censored"
    row = {
        "accepted": viewed["accepted"],
        "acquisition_seconds": viewed["acquisition_seconds"],
        "actual_first_hit_time": reached["actual_first_hit_time"],
        "aggregate_eligible": complete and reason is None,
        "algorithm_source_digest": viewed["algorithm_source_digest"],
        "best_objective": best if complete else None,
        "budget": config["budget"],
        "busy_slot_seconds": schedule.get("busy_slot_seconds"),
        "campaign_id": item["campaign_id"],
        "comparison": item["comparison"],
        "concurrency": config["concurrency"],
        "data_class": "SYNTHETIC",
        "dispatched_prefix_ready_time": reached["dispatched_prefix_ready_time"],
        "duration_high": item.get("duration_high", duration_defaults.get("high")),
        "duration_low": item.get("duration_low", duration_defaults.get("low")),
        "duration_model": item["duration_model"],
        "duration_seed": item["duration_seed"],
        "evaluator": config["evaluator"],
        "evaluations_to_target": reached["evaluations_to_target"],
        "exclusion_reason": reason,
        "failed_or_ineligible": viewed["failed_or_ineligible"],
        "fallback_count": viewed["fallback_count"],
        "finite_pool_optimum": optimum,
        "finite_pool_regret": regret,
        "fit_seconds": viewed["fit_seconds"],
        "host_seconds": item["host_seconds"],
        "idle_slot_seconds": schedule.get("idle_slot_seconds"),
        "issued": viewed["issued"],
        "label": "SYNTHETIC",
        "makespan_first_start_to_last_end": (
            schedule.get("makespan_first_start_to_last_end") if timing_computable else None
        ),
        "objective_definition": config["objective_definition"],
        "occupancy": schedule.get("occupancy"),
        "pending": pending,
        "policy": item["policy"],
        "pool_size": config["pool_size"],
        "problem": item["problem"],
        "scheduling": item["scheduling"],
        "seed": item["seed"],
        "state": viewed["state"],
        "submission_to_end": schedule.get("submission_to_end"),
        "table_digest": pool_digest,
        "target": target,
        "target_status": reached["status"] if complete else "censored",
        "terminal": viewed["terminal"],
        "terminal_throughput": schedule.get("terminal_throughput"),
        "threads_per_evaluation": resources.get("threads_per_evaluation"),
        "timeout_seconds": resources.get("timeout_seconds"),
        "timing_basis": item["timing_basis"],
        "timing_computable": timing_computable,
        "warmup": config["warmup"],
    }
    if not timing_computable and complete and reason is None:
        row["timing_note"] = "quality is complete; elapsed time is unknown"
    return row, list(best_series), list(completion), list(elapsed_time), list(elapsed_best)


def _aggregates(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    groups: dict[tuple[object, ...], list[dict[str, object]]] = defaultdict(list)
    for row in rows:
        if row.get("comparison") != "primary":
            continue
        groups[(row["problem"], row["policy"], row["scheduling"], row["concurrency"])].append(row)
    aggregate_rows: list[dict[str, object]] = []
    for key, members in sorted(groups.items()):
        assert_comparable(members, vary="seed", ignore=("table_digest",))
        for metric in ("best_objective", "finite_pool_regret", "makespan_first_start_to_last_end"):
            values: list[float] = []
            for item in members:
                raw_metric = item[metric]
                if isinstance(raw_metric, bool) or not isinstance(raw_metric, (int, float)):
                    continue
                values.append(float(raw_metric))
            if len(values) != len(members):
                continue
            stats = median_iqr(values)
            aggregate_rows.append(
                {
                    "concurrency": key[3],
                    "metric": metric,
                    "n": len(values),
                    "policy": key[1],
                    "problem": key[0],
                    "q25": stats["q25"],
                    "q75": stats["q75"],
                    "median": stats["median"],
                    "scheduling": key[2],
                }
            )
    return aggregate_rows


def _plots(
    destination: Path,
    rows: list[dict[str, object]],
    series_rows: list[dict[str, object]],
) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    primary = [row for row in series_rows if row.get("comparison") == "primary"]
    problems = sorted({str(row["problem"]) for row in primary})
    caps = sorted({expect_int(row["concurrency"], "concurrency") for row in primary})
    for problem in problems:
        for cap in caps:
            figure_raw, axis_raw = plt.subplots(figsize=(7, 4))
            # Matplotlib's plot overloads are partially unknown under strict checking.
            figure = cast(Any, figure_raw)
            axis = cast(Any, axis_raw)
            plotted = False
            for policy in ("sobol_fixed", "random_fixed", "bo_async"):
                curves = [
                    _aligned_prefix(row["prefix_best"])
                    for row in primary
                    if row["problem"] == problem
                    and expect_int(row["concurrency"], "concurrency") == cap
                    and row["policy"] == policy
                ]
                curves = [item for item in curves if item]
                if not curves:
                    continue
                for curve in curves:
                    axis.plot(curve[0], curve[1], color="0.75", linewidth=0.8)
                length = max(max(item[0]) for item in curves)
                xs: list[int] = []
                medians: list[float] = []
                low: list[float] = []
                high: list[float] = []
                for index in range(1, length + 1):
                    values = [
                        value
                        for positions, numbers in curves
                        for position, value in zip(positions, numbers, strict=True)
                        if position == index
                    ]
                    if len(values) != len(curves):
                        continue
                    stats = median_iqr(values)
                    xs.append(index)
                    medians.append(stats["median"])
                    low.append(stats["q25"])
                    high.append(stats["q75"])
                if not xs:
                    continue
                axis.plot(xs, medians, label=policy)
                axis.fill_between(xs, low, high, alpha=0.15)
                plotted = True
            if not plotted:
                plt.close(figure)
                continue
            axis.set_title(f"SYNTHETIC {problem} prefix-best objective, cap {cap}")
            axis.set_xlabel("issued attempt prefix")
            axis.set_ylabel("synthetic objective, higher is better")
            axis.legend()
            figure.tight_layout()
            figure.savefig(destination / f"best_{problem}_c{cap}.png", dpi=120)
            plt.close(figure)
    _plot_logical_time(destination, primary)
    # The full-suite ablation plot is meaningful when cap-4 rows exist. A demo
    # preset may not include cap 4; skip the file instead of inventing a panel.
    cap4 = [
        row
        for row in rows
        if expect_int(row["concurrency"], "concurrency") == 4
        and isinstance(row.get("makespan_first_start_to_last_end"), (int, float))
        and not isinstance(row.get("makespan_first_start_to_last_end"), bool)
    ]
    problems_at_cap = sorted({str(row["problem"]) for row in cap4})
    if not problems_at_cap:
        return
    figure_raw, axes_raw = plt.subplots(
        len(problems_at_cap),
        1,
        figsize=(8, 3.2 * len(problems_at_cap)),
        squeeze=False,
    )
    figure = cast(Any, figure_raw)
    axes = cast(Any, axes_raw)
    for panel, problem in enumerate(problems_at_cap):
        axis = axes[panel][0]
        grouped: dict[str, list[float]] = defaultdict(list)
        for row in cap4:
            if row["problem"] != problem:
                continue
            grouped[f"{row['policy']} / {row['scheduling']}"].append(
                float(cast(float, row["makespan_first_start_to_last_end"]))
            )
        labels = sorted(grouped)
        positions = list(range(len(labels)))
        medians = [median_iqr(grouped[label])["median"] for label in labels]
        axis.barh(positions, medians, color="0.75")
        for position, label in enumerate(labels):
            axis.scatter(grouped[label], [position] * len(grouped[label]), color="black", s=18)
        axis.set_yticks(positions, labels)
        axis.set_xlabel("simulator logical seconds")
        axis.set_title(f"SYNTHETIC {problem} logical makespan at cap 4")
    figure.tight_layout()
    figure.savefig(destination / "ablation_makespan.png", dpi=120)
    plt.close(figure)


def _plot_logical_time(destination: Path, primary: list[dict[str, object]]) -> None:
    import matplotlib.pyplot as plt

    problems = sorted({str(row["problem"]) for row in primary})
    caps = sorted({expect_int(row["concurrency"], "concurrency") for row in primary})
    for problem in problems:
        for cap in caps:
            figure_raw, axis_raw = plt.subplots(figsize=(7, 4))
            figure = cast(Any, figure_raw)
            axis = cast(Any, axis_raw)
            plotted = False
            for policy in ("sobol_fixed", "random_fixed", "bo_async"):
                for row in primary:
                    if (
                        row["problem"] != problem
                        or expect_int(row["concurrency"], "concurrency") != cap
                        or row["policy"] != policy
                    ):
                        continue
                    times_raw = row.get("elapsed_time")
                    values_raw = row.get("elapsed_best")
                    if not isinstance(times_raw, list) or not isinstance(values_raw, list):
                        continue
                    times = cast(list[object], times_raw)
                    values = cast(list[object], values_raw)
                    if len(times) != len(values) or not times:
                        continue
                    axis.plot(times, values, label=policy, alpha=0.7)
                    plotted = True
            if not plotted:
                plt.close(figure)
                continue
            axis.set_title(f"SYNTHETIC {problem} best versus logical time, cap {cap}")
            axis.set_xlabel("simulator logical seconds")
            axis.set_ylabel("synthetic objective, higher is better")
            axis.legend()
            figure.tight_layout()
            figure.savefig(destination / f"best_time_{problem}_c{cap}.png", dpi=120)
            plt.close(figure)


def _tally(rows: list[dict[str, object]], key: str) -> int:
    total = 0
    for row in rows:
        value = row.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            total += value
    return total


def _aligned_prefix(value: object) -> tuple[list[int], list[float]] | None:
    if not isinstance(value, list) or not value:
        return None
    positions: list[int] = []
    numbers: list[float] = []
    for index, item in enumerate(cast(list[object], value), start=1):
        if item is None:
            continue
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            return None
        positions.append(index)
        numbers.append(float(item))
    if not numbers:
        return None
    return positions, numbers


def _write_csv(path: Path, rows: list[dict[str, object]]) -> None:
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    fieldnames: list[str] = []
    for row in rows:
        for key in row:
            if key not in fieldnames:
                fieldnames.append(key)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows({key: row.get(key, "") for key in fieldnames} for row in rows)
