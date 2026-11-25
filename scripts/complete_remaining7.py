"""Bounded fixed-list wrapper around adaptive_search.py; no new executor.

Dry-run validates the original evidence and all seven pools/inputs without
creating a run or contacting Docker. Real invocations reuse the same plan and
execution paths, stop on any uncertainty, and never retry a failed attempt.
"""

from __future__ import annotations

import argparse
import json
import resource
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import cast

from adaptive.domain import generate_pool, parse_domain
from adaptive.errors import CampaignError
from adaptive.evaluator_bridge import freeze_input
from adaptive.measured_study import (
    SCHEMA_WIDTH_GAP_2D,
    accepted_pairs_from_run,
    build_measured_dataset,
    load_dataset,
    two_parameter_universe,
)
from adaptive.scheduler_loop import PINNED_OPENEMS_IMAGE, plan_real_evaluator
from adaptive.serialize import expect_dict, read_json, sha256_file, sha256_json, write_json
from adaptive.state import journal_view, normalize_config

ROOT = Path(__file__).resolve().parents[1]
POINTS = (
    (2.0, 0.5),
    (2.1, 0.625),
    (2.3, 0.625),
    (2.4, 0.625),
    (2.0, 0.75),
    (2.2, 0.75),
    (2.3, 0.75),
)
SOURCES = (
    ROOT / "runs/adaptive-docker/20261124T215609-2d-pilot",
    ROOT / "runs/adaptive-docker/20261125T022111-2d-completion/gap-0.5",
)
BASELINE = ROOT / "configs/adaptive/mac_two_parameter_pilot_baseline.json"
CLI = ROOT / "scripts/adaptive_search.py"
LIMIT = 7800
TOTAL_LIMIT = 54600


def obj(path: Path) -> dict[str, object]:
    return expect_dict(read_json(path), str(path))


def validated_pairs(runs: list[Path]) -> set[tuple[float, float]]:
    # The public builder validates *all* R1 evidence and cross-run fidelity before
    # checking coverage. Only its final missing-coordinate error is expected here.
    # Other errors (including damaged evidence) always propagate; no private API.
    with tempfile.TemporaryDirectory(prefix="remaining7-evidence-") as tmp:
        try:
            build_measured_dataset(
                runs, Path(tmp) / "dataset", repo_root=ROOT, schema=SCHEMA_WIDTH_GAP_2D
            )
        except CampaignError as exc:
            if not str(exc).startswith("measured grid is missing width/gap "):
                raise
    pairs: set[tuple[float, float]] = set()
    for run in runs:
        found = accepted_pairs_from_run(run)
        if pairs & found:
            raise CampaignError("duplicate accepted coordinates across sources")
        pairs.update(found)
    return pairs


def fixed_plan() -> dict[str, object]:
    accepted = validated_pairs(list(SOURCES))
    if len(accepted) != 8 or two_parameter_universe() - accepted != set(POINTS):
        raise CampaignError(f"original eight-point evidence/difference changed: {accepted}")
    pilot = obj(SOURCES[0] / "campaign/config.json")
    baseline = obj(BASELINE)
    source_hashes = {
        str(run.relative_to(ROOT)): {
            str(path.relative_to(run)): sha256_file(path)
            for path in sorted(run.rglob("*"))
            if path.is_file()
        }
        for run in SOURCES
    }
    entries: list[dict[str, object]] = []
    with tempfile.TemporaryDirectory(prefix="remaining7-prepare-") as tmp:
        for index, pair in enumerate(POINTS, 1):
            path = ROOT / f"configs/adaptive/mac_two_parameter_remaining7_{index:02d}.json"
            document = obj(path)
            expected = {
                "policy": "sobol_fixed",
                "seed": 0,
                "budget": 1,
                "warmup": 1,
                "pool_size": 1,
                "concurrency": 1,
            }
            if any(document.get(key) != value for key, value in expected.items()):
                raise CampaignError(f"single-point budget/policy changed: {path}")
            for key in (
                "resources",
                "bo",
                "baseline_config",
                "objective_name",
                "objective_definition",
                "data_class",
                "evaluator",
                "approved",
                "allow_preliminary_optimization",
                "environment_profile",
            ):
                if document.get(key) != pilot.get(key):
                    raise CampaignError(f"{path}: {key} differs from pilot")
            normalized = normalize_config(document)
            domain = parse_domain(normalized["domain"])
            if (
                domain.names != ("rail_width_mm", "slot_gap_mm")
                or tuple((v.lower, v.upper, v.unit) for v in domain.variables)
                != ((2.0, 2.4, "mm"), (0.5, 0.75, "mm"))
                or any(
                    v.step is not None or v.allowed != (value,)
                    for v, value in zip(domain.variables, pair, strict=True)
                )
            ):
                raise CampaignError(f"{path}: domain differs from authorized singleton")
            pool = generate_pool(domain, 1, 0, 1, random_order_seed=7919)
            if len(pool.candidates) != 1 or pool.candidates[0].parameters != pair:
                raise CampaignError(f"{path}: pool is not the one authorized point")
            plan = plan_real_evaluator(document, image_id=PINNED_OPENEMS_IMAGE)
            if plan["missing"]:
                raise CampaignError(f"{path}: preflight missing {plan['missing']}")
            frozen = freeze_input(baseline, dict(zip(domain.names, pair, strict=True)), 2)
            input_path = Path(tmp) / f"input-{index}.json"
            write_json(input_path, frozen)
            result = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts/prepare_slot.py"),
                    str(input_path),
                    str(Path(tmp) / f"prepared-{index}"),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            if result.returncode:
                raise CampaignError(f"prepare validation failed: {result.stderr}")
            entries.append(
                {
                    "order": index,
                    "pair_mm": list(pair),
                    "config": str(path.relative_to(ROOT)),
                    "config_sha256": sha256_file(path),
                    "frozen_input_digest": sha256_json(frozen),
                    "run": f"point-{index:02d}",
                }
            )
    return {
        "schema_version": 1,
        "points": entries,
        "source_hashes": source_hashes,
        "baseline": str(BASELINE.relative_to(ROOT)),
        "baseline_sha256": sha256_file(BASELINE),
        "image_id": PINNED_OPENEMS_IMAGE,
        "resources": pilot["resources"],
        "max_attempts_per_point": 1,
        "max_new_attempts": 7,
        "max_wall_seconds": LIMIT,
        "max_failed_evaluations": 1,
        "max_total_campaign_seconds": TOTAL_LIMIT,
        "data_origin": "OPENEMS_PRELIMINARY",
        "physically_validated": False,
    }


def docker_json(*arguments: str) -> object:
    result = subprocess.run(
        ["docker", *arguments], capture_output=True, text=True, timeout=30, check=False
    )
    if result.returncode:
        raise CampaignError(f"Docker unavailable/unknown: {result.stderr.strip()}")
    return json.loads(result.stdout)


def preflight(out: Path) -> dict[str, object]:
    info = expect_dict(docker_json("info", "--format", "{{json .}}"), "docker info")
    images = cast(list[object], docker_json("image", "inspect", PINNED_OPENEMS_IMAGE))
    image = expect_dict(images[0], "image")
    if image.get("Id") != PINNED_OPENEMS_IMAGE or image.get("Architecture") != "arm64":
        raise CampaignError("pinned image is missing or has a different architecture")
    if cast(int, info["NCPU"]) < 2 or cast(int, info["MemTotal"]) < 4 * 1024**3:
        raise CampaignError("Docker lacks the required 2 CPUs / 4 GiB capacity")
    free = shutil.disk_usage(ROOT).free
    if free < 4 * 1024**3:
        raise CampaignError("less than 4 GiB free host disk; no evaluation started")
    for other in (ROOT / "runs/adaptive-docker").glob("*-2d-remaining7"):
        if other.resolve() != out.resolve():
            raise CampaignError(f"another remaining7 plan exists; inspect/reuse it: {other}")
    # Listing is read-only. Ownership/adoption remains the existing controller's job.
    running = subprocess.run(
        ["docker", "ps", "--no-trunc", "--format", "{{json .}}"],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    ).stdout
    return {
        "cpus": info["NCPU"],
        "memory_bytes": info["MemTotal"],
        "free_host_disk_bytes": free,
        "image_id": image["Id"],
        "running_containers": [json.loads(line) for line in running.splitlines()],
    }


def cli(arguments: list[str], log: Path) -> int:
    with log.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"argv": arguments, "started_at": time.time()}) + "\n")
        stream.flush()
        result = subprocess.run(
            [sys.executable, str(CLI), *arguments],
            cwd=ROOT,
            stdout=stream,
            stderr=subprocess.STDOUT,
            check=False,
        )
        stream.write(
            json.dumps({"exit_code": result.returncode, "finished_at": time.time()}) + "\n"
        )
    return result.returncode


def confirmed_point(run: Path) -> dict[str, object]:
    view = journal_view(run / "campaign")
    if (view["issued"], view["accepted"], view["terminal"], view["pending"]) != (1, 1, 1, 0):
        raise CampaignError(f"{run}: not one accepted terminal, counts={view}")
    state = obj(run / "execution/state.json")
    identity = obj(run / "execution/identity.json")
    settings = expect_dict(state["settings"], "settings")
    if (
        settings.get("max_solver_attempts") != 1
        or identity.get("max_wall_seconds") != LIMIT
        or identity.get("max_failed_evaluations") != 1
    ):
        raise CampaignError(f"{run}: attempt/wall/failure limits changed")
    attempts = list((run / "execution/cases").glob("*/attempt-*"))
    if len(attempts) != 1:
        raise CampaignError(f"{run}: expected exactly one attempt")
    directory = attempts[0]
    attempt, terminal, cleanup = (
        obj(directory / name) for name in ("attempt.json", "daemon_terminal.json", "cleanup.json")
    )
    if (
        attempt.get("status") != "completed"
        or terminal.get("status") != "completed"
        or type(terminal.get("container_exit")) is not int
        or terminal.get("container_exit") != 0
        or terminal.get("log_status") != "collected"
        or attempt.get("cleanup_complete") is not True
        or cleanup.get("cleanup_complete") is not True
        or cleanup.get("container_id") != terminal.get("container_id")
    ):
        raise CampaignError(f"{run}: terminal/log/cleanup unconfirmed")
    result = obj(directory / "evaluation/result.json")
    metrics = expect_dict(result["metrics"], "metrics")
    return {
        "status": "accepted",
        "source_run": str(run.relative_to(ROOT)),
        "objective": metrics["mean_field_enhancement"],
        "field_cv": metrics["field_cv"],
        "evaluation_wall_seconds": result["evaluation_wall_seconds"],
        "campaign_wall_seconds": cast(float, state["finished_at"])
        - cast(float, state["started_at"]),
        "result_sha256": sha256_file(directory / "evaluation/result.json"),
        "attempts": 1,
        "accepted": 1,
        "failed": 0,
        "pending": 0,
    }


def run_collection(out: Path, spec: dict[str, object]) -> None:
    if out.parent != ROOT / "runs/adaptive-docker" or not out.name.endswith("-2d-remaining7"):
        raise CampaignError("--out must be runs/adaptive-docker/<unique-id>-2d-remaining7")
    if out.exists():
        if obj(out / "plan.json").get("spec") != spec:
            raise CampaignError("existing plan differs; refusing a new or changed execution")
    else:
        capacity = preflight(out)
        out.mkdir()
        write_json(
            out / "plan.json",
            {
                "spec": spec,
                "spec_digest": sha256_json(spec),
                "created_at": time.time(),
                "preflight": capacity,
            },
        )
    preflight(out)
    state: dict[str, object] = {"status": "running", "points": [], "new_attempts": 0}
    rows: list[dict[str, object]] = []
    runs = list(SOURCES)
    try:
        for index, pair in enumerate(POINTS, 1):
            run = out / f"point-{index:02d}"
            config = ROOT / f"configs/adaptive/mac_two_parameter_remaining7_{index:02d}.json"
            if sum(cast(float, row["campaign_wall_seconds"]) for row in rows) + LIMIT > TOTAL_LIMIT:
                raise CampaignError("remaining total campaign budget is insufficient; no new start")
            if not run.exists():
                state["active_point"] = index
                state["points"] = rows
                write_json(out / "status.json", state)
                code = cli(
                    [
                        "integration-run",
                        "--backend",
                        "docker",
                        "--config",
                        str(config),
                        "--out",
                        str(run),
                        "--max-wall-seconds",
                        str(LIMIT),
                        "--max-failed-evaluations",
                        "1",
                    ],
                    out / f"point-{index:02d}.log",
                )
            else:
                identity = obj(run / "execution/identity.json")
                settings = expect_dict(obj(run / "execution/state.json")["settings"], "settings")
                if (
                    identity.get("max_wall_seconds") != LIMIT
                    or identity.get("max_failed_evaluations") != 1
                    or settings.get("max_solver_attempts") != 1
                    or identity.get("config_digest") != sha256_json(normalize_config(obj(config)))
                ):
                    raise CampaignError("existing execution budget/config changed; refusing resume")
                view = journal_view(run / "campaign")
                if view["accepted"] == 1 and view["pending"] == 0:
                    code = 0
                elif view["pending"] == 1 and view["terminal"] == 0:
                    attempts = list((run / "execution/cases").glob("*/attempt-*"))
                    if len(attempts) != 1:
                        raise CampaignError(
                            "unfinished execution has no unique attempt; inspect manually"
                        )
                    dispatch = obj(attempts[0] / "dispatch.json")
                    # An absent/unknown container without confirmed terminal evidence is a stop.
                    docker_json("inspect", str(dispatch["container_id"]))
                    code = cli(
                        [
                            "integration-resume",
                            "--backend",
                            "docker",
                            "--campaign",
                            str(run / "campaign"),
                            "--execution",
                            str(run / "execution"),
                        ],
                        out / f"point-{index:02d}.log",
                    )
                else:
                    raise CampaignError(f"previous attempt failed/unqualified; no retry: {view}")
            if code:
                raise CampaignError(f"point {index} CLI exited {code}; stop, no retry")
            row = confirmed_point(run)
            runs.append(run)
            pairs = validated_pairs(runs)
            if pair not in pairs or len(pairs) != 8 + index:
                raise CampaignError(f"point {index}: evidence/coordinates differ")
            row["pair_mm"] = list(pair)
            rows.append(row)
            state.update(points=rows, new_attempts=index)
            write_json(out / "status.json", state)
            print(json.dumps({"point": index, **row}), flush=True)
        state["status"] = "collected"
        write_json(out / "status.json", state)
        compare(out, runs, rows)
        state["status"] = "complete"
    except (Exception, KeyboardInterrupt) as exc:
        state.update(status="partial", reason=str(exc))
        raise
    finally:
        progress: list[dict[str, object]] = []
        for i, pair in enumerate(POINTS, 1):
            run = out / f"point-{i:02d}"
            row: dict[str, object] = next(
                (dict(r) for r in rows if r["pair_mm"] == list(pair)),
                dict[str, object](
                    {
                        "pair_mm": list(pair),
                        "status": "stopped" if state.get("active_point") == i else "not_started",
                        "source_run": str(run.relative_to(ROOT)),
                        "objective": None,
                        "field_cv": None,
                        "evaluation_wall_seconds": None,
                        "accepted": 0,
                        "failed": 0,
                        "pending": 0,
                    }
                ),
            )
            row["attempts"] = len(list((run / "execution/cases").glob("*/attempt-*")))
            if (run / "campaign/events.jsonl").exists():
                try:
                    view = journal_view(run / "campaign")
                    row.update({key: view[key] for key in ("accepted", "pending")})
                    row["failed"] = view["failed_or_ineligible"]
                    if row["status"] != "accepted":
                        row["status"] = "failed" if view["terminal"] else "pending"
                except (OSError, CampaignError):
                    row["status"] = "unknown"
            progress.append(row)
        state["points"] = progress
        for source, target in (
            ("attempts", "new_attempts"),
            ("accepted", "accepted"),
            ("failed", "failed"),
            ("pending", "pending"),
        ):
            state[target] = sum(cast(int, row[source]) for row in progress)
        write_json(out / "status.json", state)


def preliminary_export(path: Path) -> dict[str, object]:
    """Bind the explicit export classification without changing measured scores."""
    table = load_dataset(path)
    if table.get("label") != "OPENEMS_PRELIMINARY":
        raise CampaignError("export is not OPENEMS_PRELIMINARY")
    if "physically_validated" in table and table["physically_validated"] is not False:
        raise CampaignError("preliminary collection cannot claim physical validation")
    if "physically_validated" not in table:
        body = {key: value for key, value in table.items() if key != "dataset_digest"}
        body["physically_validated"] = False
        body["dataset_digest"] = sha256_json(body)
        write_json(path, body)
    return load_dataset(path)


def compare(out: Path, runs: list[Path], rows: list[dict[str, object]]) -> None:
    dataset = ROOT / "results/adaptive-measured-grid" / out.name
    replay = ROOT / "analysis/adaptive/measured-grid-replay" / out.name
    report = ROOT / "report/adaptive-comparison" / out.name
    if not dataset.exists():
        if cli(
            [
                "measured-dataset",
                "--schema",
                SCHEMA_WIDTH_GAP_2D,
                "--runs",
                *map(str, runs),
                "--out",
                str(dataset),
            ],
            out / "dataset.log",
        ):
            raise CampaignError("full dataset validation failed")
    if (replay.exists() or report.exists()) and "physically_validated" not in obj(
        dataset / "dataset.json"
    ):
        raise CampaignError("existing replay needs a classified export; preserve outputs first")
    table = preliminary_export(dataset / "dataset.json")
    if table.get("schema") != SCHEMA_WIDTH_GAP_2D:
        raise CampaignError("unexpected dataset schema")
    cpu_before = resource.getrusage(resource.RUSAGE_CHILDREN)
    started = time.time()
    if not replay.exists():
        if cli(
            ["replay-benchmark", "--dataset", str(dataset / "dataset.json"), "--out", str(replay)],
            out / "replay.log",
        ):
            raise CampaignError("replay/seed 0 gate failed; no main report")
    manifest = obj(replay / "manifest.json")
    if (
        manifest.get("complete_campaigns"),
        manifest.get("logical_evaluations"),
        manifest.get("real_solver_calls"),
        manifest.get("seeds"),
    ) != (60, 360, 0, list(range(20))):
        raise CampaignError("replay incomplete or changed; no main report")
    cpu_after = resource.getrusage(resource.RUSAGE_CHILDREN)
    replay_wall = time.time() - started
    if manifest.get("dataset_digest") != table.get("dataset_digest"):
        raise CampaignError("replay belongs to a different measured dataset")
    if not report.exists():
        if cli(["replay-report", str(replay), "--out", str(report)], out / "report.log"):
            raise CampaignError("report/seed 0 gate failed")
    else:
        # Resume rechecks the public R3 gate before trusting any existing summary.
        required = (
            "summary.csv",
            "per_seed.csv",
            "report.md",
            "measured-grid.png",
            "best-vs-evaluations.png",
            "regret-vs-evaluations.png",
            "comparison.png",
        )
        if not all((report / name).is_file() for name in required):
            raise CampaignError("existing report is incomplete; refusing successful publication")
        with tempfile.TemporaryDirectory(prefix="remaining7-report-gate-") as tmp:
            checked = Path(tmp) / "report"
            if cli(["replay-report", str(replay), "--out", str(checked)], out / "report-check.log"):
                raise CampaignError("resumed report/seed 0 gate failed")
            if (checked / "summary.csv").read_bytes() != (report / "summary.csv").read_bytes():
                raise CampaignError("existing summary differs from gated traces")
    traces = obj(replay / "traces.json")
    campaigns = [expect_dict(item, "trace") for item in cast(list[object], traces["campaigns"])]
    warmups = {
        json.dumps(
            sorted(
                (cast(dict[str, float], point)["width_mm"], cast(dict[str, float], point)["gap_mm"])
                for point in cast(list[object], row["warmup_parameters"])
            )
        )
        for row in campaigns
        if row["policy"] == "bo_async"
    }
    observations = [
        expect_dict(item, "observation") for item in cast(list[object], table["observations"])
    ]
    attempts = [
        expect_dict(attempt, "source attempt")
        for run in runs
        for task in cast(list[object], obj(run / "execution/state.json")["tasks"])
        for attempt in cast(list[object], expect_dict(task, "task")["attempts"])
    ]
    cancelled_seconds = sum(
        float(value)
        for a in attempts
        if a.get("status") == "cancelled"
        and isinstance(value := a.get("wall_seconds"), (int, float))
        and not isinstance(value, bool)
    )
    rois: dict[str, list[object]] = {}
    for row in observations:
        values = rois.setdefault(str(row["gap_mm"]), [])
        if row["sampling_roi"] not in values:
            values.append(row["sampling_roi"])
    summary = {
        "dataset": str(dataset),
        "replay": str(replay),
        "report": str(report),
        "new_campaign_wall_seconds": sum(cast(float, r["campaign_wall_seconds"]) for r in rows),
        "source_evaluation_seconds_sum": sum(
            cast(float, r["duration_seconds"]) for r in observations
        ),
        "replay_wall_seconds": replay_wall,
        "replay_cpu_seconds": cpu_after.ru_utime
        + cpu_after.ru_stime
        - cpu_before.ru_utime
        - cpu_before.ru_stime,
        "distinct_warmup_sets": len(warmups),
        "new_attempts": 7,
        "historical_attempts_including_cancelled": len(attempts),
        "historical_cancelled_attempt_wall_seconds": cancelled_seconds,
        "sampling_roi_by_gap": rois,
        "physically_validated": False,
        "accepted": 15,
        "historical_cancelled": sum(a.get("status") == "cancelled" for a in attempts),
        "replay_solver_calls": 0,
    }
    if not (out / "comparison.json").exists():
        write_json(out / "comparison.json", summary)
        with (report / "report.md").open("a", encoding="utf-8") as stream:
            stream.write("\n## Collection cost and warmup diversity\n\n")
            stream.write("```json\n" + json.dumps(summary, indent=2) + "\n```\n\n")
            stream.write(
                "ROI coordinates above come from the accepted results. The same sampling rules "
                "are used, but the y limits and averaging area change with gap; each score uses "
                "its own matched reference and silicon ROI. These are preliminary model scores, "
                "not a physically validated optimum.\n\n"
            )
            stream.write(
                "Seven new points came from fixed collection, not BO selection. "
                "The old cancelled attempt remains in the historical cost (16 attempts, "
                "15 accepted). Source-duration sums, new campaign wall time and host "
                "replay CPU time are separate; none is a solver speedup.\n"
            )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    try:
        spec = fixed_plan()
        if args.dry_run:
            print(
                json.dumps(
                    {"out": str(args.out), "spec": spec, "solver_started": False},
                    indent=2,
                    sort_keys=True,
                )
            )
        else:
            run_collection(args.out.resolve(), spec)
        return 0
    except (Exception, KeyboardInterrupt) as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
