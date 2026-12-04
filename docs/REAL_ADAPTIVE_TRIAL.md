# Bounded Mac openEMS adaptive trial

> Closeout: the later real two-worker BO/Sobol case is complete. See
> [the final report](../report/adaptive-comparison/20261126T010519Z-2w-seed0/report.md)
> and [the handoff guide](ADAPTIVE_SEARCH.md#final-case-study-handoff).
> Commands below describe historical experiments, not a checklist to rerun.


> Historical experiment record, not the new-user Quick Start. The local single-worker
> Docker loop and fifteen-point comparison are complete. Use
> [ADAPTIVE_SEARCH.md](ADAPTIVE_SEARCH.md) for current commands and offline reproduce.
> The original three-batch completion stopped partially; seven later singleton
> campaigns filled the remaining coordinates. Neither collection command below is
> an instruction to repeat successful measurements. Original journals/reports stay
> read-only, including the old cancellation's pending journal entry.


This trial asks one local Docker evaluator to score a provisional one-dimensional rail width, update the Gaussian process, and let qLogNEI choose the next width. It is not Nick's domain and it is not a physically validated design. Every score stays `OPENEMS_PRELIMINARY` with `physically_validated` false.

The earlier 2.0 mm sensor smoke used a 30000 timestep cap and is not loaded into this model. This trial freezes a separate baseline at 60000 timesteps. One earlier silicon evaluation took on the order of an hour. A full round of up to six evaluations can take several hours. The eight-hour limit stops new work; it does not promise that six scores will finish.

Run these commands from the repository root. Replace `RUN_ID` with one new directory name and keep that same name for status, resume, cancel, and report.

```bash
cd /Users/liyunchen/Desktop/rydberg-sensor-hpc
.venv/bin/python scripts/adaptive_search.py integration-doctor --backend docker
.venv/bin/python scripts/adaptive_search.py integration-run \
  --backend docker \
  --config configs/adaptive/mac_real_trial.json \
  --out runs/adaptive-docker/RUN_ID \
  --max-wall-seconds 28800 \
  --max-failed-evaluations 2 \
  --dry-run
.venv/bin/python scripts/adaptive_search.py integration-run \
  --backend docker \
  --config configs/adaptive/mac_real_trial.json \
  --out runs/adaptive-docker/RUN_ID \
  --max-wall-seconds 28800 \
  --max-failed-evaluations 2
.venv/bin/python scripts/adaptive_search.py integration-status \
  --campaign runs/adaptive-docker/RUN_ID/campaign \
  --execution runs/adaptive-docker/RUN_ID/execution
.venv/bin/python scripts/adaptive_search.py integration-resume \
  --backend docker \
  --campaign runs/adaptive-docker/RUN_ID/campaign \
  --execution runs/adaptive-docker/RUN_ID/execution
.venv/bin/python scripts/adaptive_search.py integration-cancel \
  --backend docker \
  --campaign runs/adaptive-docker/RUN_ID/campaign \
  --execution runs/adaptive-docker/RUN_ID/execution
.venv/bin/python scripts/adaptive_search.py integration-report \
  --campaign runs/adaptive-docker/RUN_ID/campaign \
  --execution runs/adaptive-docker/RUN_ID/execution \
  --out report/adaptive-trial/RUN_ID
```

`--max-wall-seconds` and `--max-failed-evaluations` are stored when the execution is created. Resume keeps the original start time and the original failure count. Passing a larger limit on resume is refused. Downtime counts toward the wall limit. Two terminated unqualified evaluations stop new dispatch. A container that is still awaiting logs, or a daemon whose state is unknown, is not counted as one of those failures.

The range is rail width 2.0 to 2.2 mm with step 0.025. Gap, height, and slot length stay at the baseline values. Workers stay at 1, with 2 threads and 4g for that one container. The image pin is the reviewed linux/arm64 openEMS image. This command does not submit work to Euler or CHTC.

`approved` in `configs/adaptive/mac_real_trial.json` authorizes only this provisional run. `configs/adaptive/mac_preliminary_draft.json` remains unapproved.

## Two-parameter pilot

`configs/adaptive/mac_two_parameter_pilot.json` searches `rail_width_mm` (2.0–2.4 mm, step 0.1) and `slot_gap_mm` (0.5–0.75 mm, step 0.125) together. The pool has 15 combinations. Warmup is 4 and the budget is 6, with one worker, 2 threads, and 4g. The same pinned image and 60000 timestep baseline are reused. This range is exploratory: it is not approved by Nick or Jackson, and it is not physical validation.

Height stays 1.5 mm, slot length stays 20 mm, and the center frequency stays 37.4 GHz. Each candidate runs its own matched reference and silicon evaluation. The score is the mean field enhancement on that candidate's slot sampling plane. A run of at most six attempts does not identify the best of the 15 combinations.

```bash
.venv/bin/python scripts/adaptive_search.py integration-run \
  --backend docker \
  --config configs/adaptive/mac_two_parameter_pilot.json \
  --out runs/adaptive-docker/RUN_ID \
  --max-wall-seconds 28800 \
  --max-failed-evaluations 1 \
  --dry-run
```

Remove `--dry-run` only for the one authorized pilot. Use a new `RUN_ID` ending in `-2d-pilot`. One failed evaluation stops new dispatch. Resume cannot raise the wall or failure limit.

## Historical three-batch completion: partial, subsequently completed

After the six-point pilot, the missing nine pairs are collected with three fixed Sobol campaigns under `configs/adaptive/mac_two_parameter_completion_gap_*.json`. Each batch keeps both variables, uses `allowed` values only (no step), pool size 3, and the same pilot baseline and image. Build the fifteen-point table with:

```bash
.venv/bin/python scripts/adaptive_search.py measured-dataset \
  --schema width_gap_2d \
  --runs runs/adaptive-docker/PILOT_RUN \
         runs/adaptive-docker/COMPLETION/gap-0.5 \
         runs/adaptive-docker/COMPLETION/gap-0.625 \
         runs/adaptive-docker/COMPLETION/gap-0.75 \
  --out results/adaptive-measured-grid/STUDY_ID
.venv/bin/python scripts/adaptive_search.py replay-benchmark \
  --dataset results/adaptive-measured-grid/STUDY_ID/dataset.json \
  --out analysis/adaptive/measured-grid-replay/STUDY_ID
.venv/bin/python scripts/adaptive_search.py replay-report \
  analysis/adaptive/measured-grid-replay/STUDY_ID \
  --out report/adaptive-comparison/STUDY_ID
```

The default `--schema width_1d` path keeps the earlier nine-point workflow. Offline replay uses seeds 0–19 and does not start a solver.

### Remaining seven points after the partial completion

The original pilot has six accepted points; `20261125T022111-2d-completion/gap-0.5`
has two accepted points and one cancelled attempt. Those sources remain read-only,
including the old pending journal entry. The remaining seven pairs are collected
in fixed order by `scripts/complete_remaining7.py`, using the seven
`configs/adaptive/mac_two_parameter_remaining7_*.json` singleton campaigns.

```bash
RUN_ID=YOUR_UNIQUE_UTC_TIMESTAMP-2d-remaining7
.venv/bin/python scripts/complete_remaining7.py \
  --out runs/adaptive-docker/$RUN_ID --dry-run
.venv/bin/python scripts/complete_remaining7.py \
  --out runs/adaptive-docker/$RUN_ID
```

Dry-run validates the original eight-point evidence, all singleton pools and all
seven frozen inputs with `prepare_slot.py`; it creates no run and contacts no
Docker runtime. Real execution freezes `plan.json`, updates `status.json`, and
calls the existing CLI sequentially with `--max-wall-seconds 7800` and
`--max-failed-evaluations 1`. Each campaign permits one attempt, two threads,
two CPUs and 4g memory, with the original 1800/5400/7200-second stage/case
timeouts and 60000 timesteps. The configured campaign budget totals 54600
seconds. The wrapper requires at least 4 GiB free host disk before starting.

Use the **same** `RUN_ID` after interruption. Accepted points are checked and
skipped; a known pending container can only resume its original execution.
Changed plans, failed attempts, unknown containers, missing logs or unconfirmed
cleanup stop subsequent work. Another remaining-seven root prevents a fresh
collection. There is no automatic retry or additional attempt.

Only after all seven points pass the existing evidence/fidelity validator does
the wrapper invoke `measured-dataset`, `replay-benchmark` and `replay-report`.
Outputs use the same new ID under `results/adaptive-measured-grid/`,
`analysis/adaptive/measured-grid-replay/` and `report/adaptive-comparison/`.
The seed 0 gate remains mandatory. `comparison.json` records actual warmup-set
diversity and separates new campaign wall time, source duration sums and host
replay CPU time. Success means 15 accepted coordinates and 16 historical
attempts, including the old cancellation; fixed collection is not BO progress.

Local evidence that was produced in the temporary integration worktree was copied byte-for-byte into the matching `runs/` paths in this checkout. Those files still contain the absolute paths they recorded at the time. This note does not rewrite them.

### Completed remaining-seven run: 2026-11-25

`runs/adaptive-docker/20261125T074507-2d-remaining7/` completed all seven
authorized singleton campaigns: seven new attempts, seven accepted, zero failed
and zero pending. Each attempt has collected logs and confirmed cleanup. The
combined two-dimensional sources contain 15 accepted coordinates and 16 historical
attempts, including the original cancellation. Its old search journal remains
unchanged; the cancelled attempt is never imported as a measured score.

- [Final fifteen-point dataset](../results/adaptive-measured-grid/20261125T074507-2d-remaining7/dataset.json)
- [Offline replay manifest](../analysis/adaptive/measured-grid-replay/20261125T074507-2d-remaining7/manifest.json)
- [Comparison report and per-seed details](../report/adaptive-comparison/20261125T074507-2d-remaining7/report.md)

The export wrapper adds an explicit `physically_validated=false` field and
recomputes the dataset digest before replay, preserving the existing importer,
BO and gate behavior. The final digest is
`6f14d286ef28130cf726c620d5901fbfeec05866e3cfc058cd0013c6719c6e4b`.
The highest observed score is 6.623231113934006 at width 2.3 / gap 0.625 mm,
with CV 0.5109999170452758, from fixed collection.

All 60 replay campaigns completed, with 360 logical evaluations and zero solver
calls. Seed 0 reproduced the historical order and utilities. The 20 seeds use
15 distinct unordered warmup sets; 15 seeds already reach the 95% threshold
during the common four-point warmup.

| Policy | Median best at 6 | Median finite-grid regret | Grid maximum found | Reached 95% |
| --- | ---: | ---: | ---: | ---: |
| BO | 6.438340 | 0.184891 | 9/20 | 16/20 |
| Fixed Sobol | 6.623231 | 0 | 13/20 | 20/20 |
| Random | 6.438340 | 0.184891 | 9/20 | 18/20 |

These finite-table results do not show a BO advantage. The report preserves
`not_reached`, per-seed first-hit counts and post-warmup improvements; no
statistical significance or physical optimum is claimed. Its ROI section uses
the stored result coordinates, including the changing y limits across gaps.

The actual collection window is 17093.600 seconds, including gaps between the
seven campaigns and excluding software tests and offline analysis.
New campaign wall times sum to 17083.339 seconds. The 15 accepted evaluation
durations sum to 38197.827 seconds across all source runs. The old cancelled
attempt adds 3165.168 seconds of recorded attempt wall time. Final replay CPU
time is 3.205 seconds, measured separately from solver work.

Final regression: 158 tests, 145 passed, 13 skipped, no failures/errors.
Ruff remains at 120 diagnostics; strict Pyright decreased from 680 to the
existing 673 errors after removing the seven test private-usage diagnostics.
The importer, cancellation settlement, seed 0 gate, `bo.py`, physics baseline,
official draft, historical artifacts, independent probes and Git index were
preserved. Final status recovery skipped all accepted points and started no
additional solver attempt.

## Current handoff interface (no new measurement)

`reproduce --out NEW_DIR` now calls the shared report generator for comparison,
warmup, ROI and cost sections. New measured exports explicitly carry
`physically_validated=false` in the common dataset builder. The original dataset,
CSV and independently verified report were not rewritten. A new versioned
`collection_metadata.json` beside the fifteen-point dataset binds historical
collection facts to its existing digest; raw runs are not needed for reproduction.
`complete_remaining7.py` remains a historical bounded collection tool and delegates
new reports to that common interface; it no longer owns separate statistics or
appends report sections. Do not execute it as a general Quick Start.
