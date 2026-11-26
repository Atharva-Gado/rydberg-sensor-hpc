"""Read-only report for one preliminary openEMS adaptive trial.

This module does not call ask or tell, refit a model, or rewrite a journal.
"""

from __future__ import annotations

import csv
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

from adaptive.domain import generate_pool, parse_domain
from adaptive.evaluator_bridge import freeze_input
from adaptive.state import journal_view, normalize_config, read_events


def preview_trial(document: Mapping[str, object]) -> dict[str, object]:
    """Describe the pool and frozen input. This writes no campaign and starts nothing."""
    normalized = normalize_config(document)
    domain = parse_domain(normalized["domain"])
    seed = _as_int(normalized.get("seed"))
    pool = generate_pool(
        domain,
        _as_int(normalized.get("pool_size")),
        seed,
        _as_int(normalized.get("warmup")),
        random_order_seed=seed + 7919,
    )
    by_id = pool.by_id()
    resources = cast(dict[str, object], normalized["resources"])
    threads = _as_int(resources.get("threads_per_evaluation"))
    baseline_path = Path(str(normalized["baseline_config"]))
    raw_baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    baseline = cast(dict[str, object], raw_baseline) if isinstance(raw_baseline, dict) else {}
    frozen = freeze_input(baseline, {}, threads)
    names = pool.names
    candidates: list[dict[str, object]] = []
    warmup: list[float] = []
    warmup_parameters: list[dict[str, float]] = []
    for candidate_id in pool.warmup_ids:
        values = by_id[candidate_id].parameters
        if values:
            warmup.append(float(values[0]))
    for candidate in pool.candidates:
        parameters = {
            name: float(value) for name, value in zip(names, candidate.parameters, strict=True)
        }
        frozen_candidate = freeze_input(baseline, parameters, threads)
        geometry = cast(dict[str, object], frozen_candidate["geometry"])
        frozen_geometry = {name: geometry[name] for name in names}
        candidates.append(
            {
                "candidate_id": candidate.candidate_id,
                "frozen_geometry": frozen_geometry,
                "parameters": parameters,
            }
        )
        if candidate.candidate_id in pool.warmup_ids:
            warmup_parameters.append(parameters)
    variables = [
        {
            "lower": variable.lower,
            "name": variable.name,
            "step": variable.step,
            "unit": variable.unit,
            "upper": variable.upper,
        }
        for variable in domain.variables
    ]
    from adaptive.scheduler_loop import resolve_docker_image

    return {
        "baseline_config": str(normalized["baseline_config"]),
        "budget": normalized.get("budget"),
        "candidates": candidates,
        "data_class": normalized.get("data_class"),
        "frozen_input": frozen,
        "image_id": resolve_docker_image(document),
        "physically_validated": False,
        "resources": resources,
        "variables": variables,
        "warmup_count": normalized.get("warmup"),
        "warmup_parameters": warmup_parameters,
        "warmup_widths_mm": warmup,
    }


def write_trial_report(campaign: Path, execution: Path, out_dir: Path) -> None:
    """Write the trial report beside the raw run. The source records stay untouched."""
    if out_dir.exists() and any(out_dir.iterdir()):
        raise FileExistsError(f"{out_dir} already contains a report")
    out_dir.mkdir(parents=True, exist_ok=True)
    rows = _evaluation_rows(campaign, execution)
    summary = _summary(campaign, execution, rows)
    _write_json(out_dir / "summary.json", summary)
    _write_csv(out_dir / "evaluations.csv", rows)
    _write_plot(out_dir / "progress.png", rows)
    (out_dir / "report.md").write_text(_markdown(summary, rows), encoding="utf-8")


def _summary(
    campaign: Path,
    execution: Path,
    rows: list[dict[str, object]],
) -> dict[str, object]:
    viewed = journal_view(campaign)
    identity = _read_object(execution / "identity.json")
    state = _read_object(execution / "state.json")
    stop = _read_object(execution / "stop.json")
    started = state.get("started_at")
    finished = state.get("finished_at")
    elapsed = _elapsed(started, finished)
    accepted = [
        row for row in rows
        if row.get("status") == "accepted" and isinstance(row.get("objective"), (int, float))
    ]
    best_row: dict[str, object] | None = None
    best: float | None = None
    for row in accepted:
        score = float(cast(float, row["objective"]))
        if best is None or score > best:
            best = score
            best_row = row
    best_parameters: dict[str, float] = {}
    best_reason: object = None
    if best_row is not None:
        best_reason = best_row.get("selection_reason")
        for name in ("rail_width_mm", "slot_gap_mm"):
            value = best_row.get(name)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                best_parameters[name] = float(value)
    qlognei_done = any(
        row.get("selection_reason") == "qlognei"
        and row.get("status") in {"accepted", "failure"}
        for row in rows
    )
    qlognei_accepted = any(
        row.get("selection_reason") == "qlognei" and row.get("status") == "accepted"
        for row in rows
    )
    attempts = sum(1 for path in execution.glob("cases/*/attempt-*/attempt.json") if path.is_file())
    return {
        "accepted": viewed.get("accepted"),
        "attempts": attempts,
        "best_is_warmup": best_reason in {"shared_warmup", "warmup"},
        "best_observed": best,
        "best_parameters": best_parameters,
        "best_selection_reason": best_reason,
        "config_digest": identity.get("config_digest"),
        "data_class": "OPENEMS_PRELIMINARY",
        "data_origin": identity.get("data_origin"),
        "elapsed_seconds": elapsed,
        "failed": sum(1 for row in rows if row.get("status") in {"failure", "ineligible"}),
        "image_id": identity.get("image_id"),
        "issued": viewed.get("issued"),
        "label": "PRELIMINARY",
        "model_based_selection_executed": qlognei_done,
        "pending": viewed.get("pending"),
        "qlognei_evaluation_accepted": qlognei_accepted,
        "physically_validated": False,
        "source_sha256": identity.get("source_sha256"),
        "started_at": started if isinstance(started, (int, float)) else None,
        "stop_reason": stop.get("reason"),
        "terminal": viewed.get("terminal"),
    }


def _evaluation_rows(campaign: Path, execution: Path) -> list[dict[str, object]]:
    requests: list[dict[str, object]] = []
    results: dict[str, dict[str, object]] = {}
    for event in read_events(campaign):
        payload = event.get("payload")
        if not isinstance(payload, dict):
            continue
        body = cast(dict[str, object], payload)
        if event.get("type") == "reserved":
            request = body.get("request")
            if isinstance(request, dict):
                requests.append(cast(dict[str, object], request))
        elif event.get("type") == "result":
            request_id = body.get("request_id")
            if isinstance(request_id, str):
                results[request_id] = body
    finished = _finished_times(execution)
    rows: list[dict[str, object]] = []
    for request in requests:
        request_id = request.get("request_id")
        if not isinstance(request_id, str):
            continue
        result = results.get(request_id, {})
        kind = result.get("kind")
        status = "pending" if not result else _status_name(kind)
        objective = result.get("objective_value") if status == "accepted" else None
        if isinstance(objective, bool) or not isinstance(objective, (int, float)):
            objective = None
        metadata = request.get("selection_metadata")
        observations = None
        if isinstance(metadata, dict):
            raw_count = cast(dict[str, object], metadata).get("observations")
            if isinstance(raw_count, int) and not isinstance(raw_count, bool):
                observations = raw_count
        width = _named_parameter(request, "rail_width_mm")
        gap = _named_parameter(request, "slot_gap_mm")
        timing = _attempt_timing(execution, request_id, finished.get(request_id))
        result_path = _result_path(execution, request_id)
        measured = status == "accepted"
        rows.append({
            "acquisition": _finite(request.get("acquisition")),
            "candidate_id": request.get("candidate_id"),
            "end": timing.get("end"),
            "elapsed_seconds": _host_elapsed(execution, finished.get(request_id)),
            "ey_mean_enhancement": (
                _metric(result_path, "ey_mean_enhancement") if measured else None
            ),
            "field_cv": _metric(result_path, "field_cv") if measured else None,
            "objective": None if objective is None else float(objective),
            "observations": observations,
            "output": None if result_path is None else str(result_path.parent),
            "peak_over_reference_mean": (
                _metric(result_path, "peak_over_reference_mean") if measured else None
            ),
            "rail_width_mm": width,
            "request_id": request_id,
            "sampling_roi": _sampling_text(result_path) if measured else None,
            "selection_reason": request.get("selection_reason"),
            "slot_gap_mm": gap,
            "start": timing.get("start"),
            "status": status,
            "status_reason": result.get("reason"),
            "wall_seconds": timing.get("wall_seconds"),
            "width_mm": width,
        })
    return rows


def _plot_group(reason: object) -> str | None:
    if reason == "qlognei":
        return "qlognei"
    if reason in {"shared_warmup", "warmup"}:
        return "shared_warmup"
    return None


def _markdown(summary: Mapping[str, object], rows: list[dict[str, object]]) -> str:
    widths = ", ".join(
        str(row.get("width_mm"))
        for row in rows
        if _plot_group(row.get("selection_reason")) == "shared_warmup"
    )
    qlognei = [
        row for row in rows if row.get("selection_reason") == "qlognei"
    ]
    shown = summary.get("model_based_selection_executed") is True
    lines = [
        "# PRELIMINARY openEMS adaptive trial",
        "",
        "This report is a bounded local exploration. It is not a Nick-approved domain,",
        "not a team-validated design, and not evidence of a global optimum.",
        "",
        f"- Status label: {summary.get('label')}",
        f"- Data origin: {summary.get('data_origin')}",
        f"- Issued / terminal / accepted / failed / pending: "
        f"{summary.get('issued')} / {summary.get('terminal')} / {summary.get('accepted')} / "
        f"{summary.get('failed')} / {summary.get('pending')}",
        f"- Solver attempts recorded: {summary.get('attempts')}",
        f"- Elapsed seconds: {summary.get('elapsed_seconds')}",
        f"- Stop reason: {summary.get('stop_reason')}",
        f"- Best observed mean_field_enhancement: {summary.get('best_observed')}",
        f"- Best observed parameters: {summary.get('best_parameters')}",
        f"- Best observed selection: {summary.get('best_selection_reason')}",
        f"- Best observed came from warmup: {summary.get('best_is_warmup')}",
        f"- physically_validated: {summary.get('physically_validated')}",
        f"- Warmup widths: {widths}",
        f"- Model-based selection was executed and returned: {shown}",
        f"- Completed qLogNEI evaluation accepted: {summary.get('qlognei_evaluation_accepted')}",
        "",
        "The primary objective is the mean field enhancement on each candidate's own",
        "slot sampling plane. It is not a fixed atom count and it is not a full",
        "sensor-sensitivity score. Changing slot_gap_mm changes that sampled region.",
        "Each candidate runs its own matched reference and silicon evaluation.",
        "",
        "field_cv is diagnostic only. Missing times stay empty. Failed objectives stay empty.",
        "No unevaluated candidate has a measured score. A partial campaign does not state",
        "the optimum or regret of the full candidate pool, and it does not claim that",
        "Bayesian optimization beat random search.",
        "",
        "## qLogNEI requests",
        "",
    ]
    if not qlognei:
        lines.append("No qLogNEI request is in the journal.")
    for row in qlognei:
        lines.append(
            f"- {row.get('request_id')} rail_width_mm {row.get('rail_width_mm')}, "
            f"slot_gap_mm {row.get('slot_gap_mm')}, "
            f"observations {row.get('observations')}, acquisition {row.get('acquisition')}, "
            f"status {row.get('status')}, objective {row.get('objective')}"
        )
    lines.append("")
    return "\n".join(lines)


def _geometry_points(
    rows: list[dict[str, object]],
) -> list[tuple[float, float, float, object, int]]:
    points: list[tuple[float, float, float, object, int]] = []
    for order, row in enumerate(rows, start=1):
        if row.get("status") != "accepted":
            continue
        width = row.get("rail_width_mm")
        gap = row.get("slot_gap_mm")
        score = row.get("objective")
        if not isinstance(width, float) or not isinstance(gap, float):
            continue
        if not isinstance(score, float):
            continue
        points.append((width, gap, score, row.get("selection_reason"), order))
    return points


def _draw_geometry(axis: Any, rows: list[dict[str, object]]) -> None:
    import matplotlib.pyplot as plt
    from matplotlib.colors import Normalize

    points = _geometry_points(rows)
    axis.set_xlabel("rail_width_mm")
    axis.set_ylabel("slot_gap_mm")
    axis.set_title("PRELIMINARY accepted scores")
    if not points:
        return
    scores = [item[2] for item in points]
    low = min(scores)
    high = max(scores) if max(scores) != min(scores) else min(scores) + 1.0
    norm = Normalize(vmin=low, vmax=high)
    cmap = plt.get_cmap("viridis")
    groups = (
        ("shared_warmup", "o", "warmup"),
        ("qlognei", "s", "qLogNEI"),
    )
    drawn: Any = None
    for reason, marker, label in groups:
        chosen = [item for item in points if _plot_group(item[3]) == reason]
        if not chosen:
            continue
        drawn = axis.scatter(
            [item[0] for item in chosen],
            [item[1] for item in chosen],
            c=[item[2] for item in chosen],
            cmap=cmap,
            norm=norm,
            marker=marker,
            label=label,
            s=60,
        )
    other = [item for item in points if _plot_group(item[3]) is None]
    if other:
        drawn = axis.scatter(
            [item[0] for item in other],
            [item[1] for item in other],
            c=[item[2] for item in other],
            cmap=cmap,
            norm=norm,
            marker="^",
            label="other",
            s=60,
        )
    for width, gap, _score, _reason, order in points:
        axis.annotate(
            str(order),
            (width, gap),
            fontsize=8,
            textcoords="offset points",
            xytext=(4, 4),
        )
    axis.legend()
    if drawn is not None:
        axis.figure.colorbar(drawn, ax=axis, label="mean_field_enhancement")


def _draw_best_by_count(axis: Any, rows: list[dict[str, object]]) -> None:
    best: float | None = None
    counts: list[int] = []
    values: list[float] = []
    completed = 0
    for row in rows:
        if row.get("status") != "accepted" or not isinstance(row.get("objective"), float):
            continue
        completed += 1
        score = float(cast(float, row["objective"]))
        best = score if best is None else max(best, score)
        counts.append(completed)
        values.append(best)
    if counts:
        axis.plot(counts, values, marker="o")
    axis.set_xlabel("completed evaluations")
    axis.set_ylabel("best observed so far")
    axis.set_title("PRELIMINARY progress")


def _draw_best_by_time(axis: Any, rows: list[dict[str, object]]) -> None:
    timed = [
        row for row in rows
        if isinstance(row.get("elapsed_seconds"), float)
        and isinstance(row.get("objective"), float)
        and row.get("status") == "accepted"
    ]
    timed.sort(key=lambda row: float(cast(float, row["elapsed_seconds"])))
    best: float | None = None
    times: list[float] = []
    values: list[float] = []
    for row in timed:
        score = float(cast(float, row["objective"]))
        best = score if best is None else max(best, score)
        times.append(float(cast(float, row["elapsed_seconds"])))
        values.append(best)
    if times:
        axis.plot(times, values, marker="o")
    axis.set_xlabel("host seconds since execution start")
    axis.set_ylabel("best observed so far")
    axis.set_title("PRELIMINARY progress")


def _write_plot(path: Path, rows: list[dict[str, object]]) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    figure, axes = plt.subplots(1, 2, figsize=(10, 4))
    if any(isinstance(row.get("slot_gap_mm"), float) for row in rows):
        _draw_geometry(axes[0], rows)
        _draw_best_by_count(axes[1], rows)
    else:
        for reason, marker in (("shared_warmup", "o"), ("qlognei", "s")):
            xs = [
                float(cast(float, row["width_mm"]))
                for row in rows
                if _plot_group(row.get("selection_reason")) == reason
                and isinstance(row.get("width_mm"), float)
                and isinstance(row.get("objective"), float)
            ]
            ys = [
                float(cast(float, row["objective"]))
                for row in rows
                if _plot_group(row.get("selection_reason")) == reason
                and isinstance(row.get("width_mm"), float)
                and isinstance(row.get("objective"), float)
            ]
            axes[0].scatter(xs, ys, marker=marker, label=reason)
        axes[0].set_xlabel("rail_width_mm")
        axes[0].set_ylabel("mean_field_enhancement")
        axes[0].set_title("PRELIMINARY scores")
        axes[0].legend()
        _draw_best_by_time(axes[1], rows)
    figure.tight_layout()
    cast(Any, figure).savefig(path)
    plt.close(figure)


def _write_csv(path: Path, rows: list[dict[str, object]]) -> None:
    fields = (
        "request_id",
        "candidate_id",
        "rail_width_mm",
        "slot_gap_mm",
        "width_mm",
        "selection_reason",
        "observations",
        "acquisition",
        "status",
        "status_reason",
        "objective",
        "field_cv",
        "ey_mean_enhancement",
        "peak_over_reference_mean",
        "wall_seconds",
        "sampling_roi",
        "start",
        "end",
        "output",
    )
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: "" if row.get(key) is None else row.get(key) for key in fields})


def _attempt_timing(
    execution: Path,
    request_id: str,
    finished_at: float | None,
) -> dict[str, object]:
    attempt = _latest_attempt(execution, request_id)
    start = attempt.get("dispatched_at", attempt.get("container_started_at"))
    end = attempt.get("ended_at", attempt.get("container_finished_at", finished_at))
    wall = attempt.get("wall_seconds")
    return {
        "end": end if _present(end) else None,
        "start": start if _present(start) else None,
        "wall_seconds": (
            float(wall) if isinstance(wall, (int, float)) and not isinstance(wall, bool) else None
        ),
    }


def _latest_attempt(execution: Path, request_id: str) -> dict[str, object]:
    matches = sorted((execution / "cases" / request_id).glob("attempt-*/attempt.json"))
    if not matches:
        return _latest_attempt_from_state(execution, request_id)
    loaded = _read_object(matches[-1])
    state_attempt = _latest_attempt_from_state(execution, request_id)
    if "dispatched_at" not in loaded and "dispatched_at" in state_attempt:
        loaded["dispatched_at"] = state_attempt["dispatched_at"]
    return loaded


def _latest_attempt_from_state(execution: Path, request_id: str) -> dict[str, object]:
    tasks = _read_object(execution / "state.json").get("tasks")
    if not isinstance(tasks, list):
        return {}
    for item in cast(list[object], tasks):
        if not isinstance(item, dict):
            continue
        task = cast(dict[str, object], item)
        if task.get("id") != request_id:
            continue
        attempts = task.get("attempts")
        if not isinstance(attempts, list) or not attempts:
            continue
        latest = cast(list[object], attempts)[-1]
        if isinstance(latest, dict):
            return cast(dict[str, object], latest)
    return {}


def _finished_times(execution: Path) -> dict[str, float]:
    found: dict[str, float] = {}
    path = execution / "events.jsonl"
    if not path.is_file():
        return found
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(raw, dict):
            continue
        event = cast(dict[str, object], raw)
        if event.get("event") != "finished":
            continue
        stamp = event.get("time")
        name = event.get("id")
        if (
            isinstance(name, str)
            and isinstance(stamp, (int, float))
            and not isinstance(stamp, bool)
        ):
            found[name] = float(stamp)
    return found


def _result_path(execution: Path, request_id: str) -> Path | None:
    matches = sorted((execution / "cases" / request_id).glob("attempt-*/evaluation/result.json"))
    if not matches:
        return None
    return matches[-1]


def _named_parameter(request: Mapping[str, object], name: str) -> float | None:
    parameters = request.get("parameters")
    if not isinstance(parameters, dict):
        return None
    return _finite(cast(dict[str, object], parameters).get(name))


def _finite(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _metric(path: Path | None, name: str) -> float | None:
    if path is None or not path.is_file():
        return None
    metrics = _read_object(path).get("metrics")
    if not isinstance(metrics, dict):
        return None
    return _finite(cast(dict[str, object], metrics).get(name))


def _sampling_text(path: Path | None) -> str | None:
    if path is None or not path.is_file():
        return None
    sampling = _read_object(path).get("sampling")
    if not isinstance(sampling, dict):
        return None
    body = cast(dict[str, object], sampling)
    kept = {
        key: body[key]
        for key in ("average_method", "x_limits_m", "y_limits_m", "z_m")
        if key in body
    }
    if not kept:
        return None
    return json.dumps(kept, sort_keys=True)


def _host_elapsed(execution: Path, finished_at: float | None) -> float | None:
    if finished_at is None:
        return None
    started = _read_object(execution / "state.json").get("started_at")
    if isinstance(started, bool) or not isinstance(started, (int, float)):
        return None
    return float(finished_at) - float(started)


def _status_name(kind: object) -> str:
    if kind == "accept":
        return "accepted"
    if kind == "cancel":
        return "cancelled"
    if isinstance(kind, str):
        return kind
    return "unknown"


def _elapsed(started: object, finished: object) -> float | None:
    if isinstance(started, bool) or isinstance(finished, bool):
        return None
    if not isinstance(started, (int, float)) or not isinstance(finished, (int, float)):
        return None
    return float(finished) - float(started)


def _present(value: object) -> bool:
    return value is not None and value != ""


def _as_int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("trial preview expected an integer")
    return value


def _read_object(path: Path) -> dict[str, object]:
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return cast(dict[str, object], raw)


def _write_json(path: Path, document: Mapping[str, object]) -> None:
    path.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")
