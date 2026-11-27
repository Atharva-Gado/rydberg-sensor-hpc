"""High-level Singularity entry using the existing session and Controller."""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable
from pathlib import Path
from typing import cast

from adaptive.errors import PreflightError
from adaptive.scheduler_loop import AdaptiveSession, open_evaluator_execution
from adaptive.singularity_gateway import (
    SingularityGateway,
    SingularityRuntime,
    preflight,
    profile_config,
    read_object,
)


def prepare_or_run(args: argparse.Namespace, drive: Callable[[AdaptiveSession], int]) -> int:
    if args.profile is None or args.config is None:
        raise PreflightError("Singularity doctor/run requires --profile and --config")
    document = profile_config(read_object(args.config), args.profile)
    try:
        plan = preflight(document, inspect=args.command == "integration-doctor")
    except (OSError, ValueError, RuntimeError) as exc:
        raise PreflightError(str(exc)) from exc
    print(json.dumps(plan, indent=2))
    if args.command == "integration-doctor":
        return 0 if plan["execution_ready"] else 2
    checkout = Path(__file__).resolve().parents[2]
    if args.out.resolve().is_relative_to(checkout):
        raise PreflightError("Singularity --out must be outside the source checkout (scratch/work)")
    if args.out.exists():
        raise PreflightError("output already exists; use resume, not a new campaign")
    if args.dry_run:
        # A plan may be valid away from Euler, but explicitly is not execution-ready.
        return 0
    if not plan["execution_ready"]:
        raise PreflightError("execution not ready; see doctor limitations")
    profile = cast(
        dict[str, object], cast(dict[str, object], document["environment_profile"])["singularity"]
    )
    runtime = SingularityRuntime(
        args.out / "execution", profile, cast(dict[str, object], document["resources"])
    )
    session = open_evaluator_execution(
        args.out,
        document,
        runtime=runtime,
        image_id="sha256:" + str(profile["sif_sha256"]),
        baseline=read_object(Path(str(document["baseline_config"]))),
        gateway_type=SingularityGateway,
        max_wall_seconds=args.max_wall_seconds,
        max_failed_evaluations=args.max_failed_evaluations,
    )
    return drive(session)
