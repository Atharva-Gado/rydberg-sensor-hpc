# Rydberg sensor simulation and adaptive search

This project connects openEMS reference/silicon evaluations to a finite-pool
Gaussian-process / qLogNEI search. The local Docker closed loop is implemented
and has completed real two-worker preliminary BO and fixed-Sobol campaigns.
The fifteen-point width/gap table and its three-policy offline comparison are
complete. Formal physical interpretation, parameter approval and sensitivity
studies remain research questions for Nick/Jackson; they are separate from
whether the software is implemented.

On the historical fifteen-point offline table, **BO did not beat the baselines**: median Best@6 is
6.438340 for BO, 6.623231 for fixed Sobol and 6.438340 for random search.
The maximum 6.623231 at 2.3 × 0.625 mm came from fixed collection. These are
`OPENEMS_PRELIMINARY` numerical results, `physically_validated=false`.

## Final adaptive-search case study

**Question:** with a fixed simulation-attempt budget, can result-guided selection
find a higher-scoring design than a predetermined design list? Both policies use
dynamic refill; this comparison isolates search policy, not fixed-batch scheduling.

| Real two-worker policy | Attempts | Accepted / failed | Best mean enhancement |
| --- | ---: | ---: | ---: |
| Adaptive BO | 24 | 22 / 2 | 7.209920 |
| Fixed Sobol | 24 | 21 / 3 | 6.607536 |

BO's best accepted score was **9.1% higher in this single paired-seed case**.
The candidate pool, warmup parameter list, model, image and configured resources
match. Actual failures differ and remain in the attempted budget. This is not a
statistical-significance, physical-optimum, fewer-evaluations or speedup claim.
Random was not run for this case; it is not required to regenerate these two runs.

[Methods, evidence and limitations](report/adaptive-comparison/20261126T010519Z-2w-seed0/report.md) ·
[Figure](report/adaptive-comparison/20261126T010519Z-2w-seed0/comparison.png) ·
[Compact frozen data](results/adaptive-case-study/20261126T010519Z-2w-seed0/manifest.json)

Regenerate the case-study tables without Docker or original runs:

```bash
python3 scripts/summarize_adaptive_case.py --out /tmp/rydberg-case-NEW
```

This recomputes the final BO/Sobol statistics from exported observations. It does
not replay BO, refit a GP, rerun openEMS or replace the older fifteen-point study.

## Install and reproduce without Docker

The pinned search stack requires **Python >=3.12**, because of NumPy/SciPy.
The handoff is tested with Python 3.14.8 on macOS ARM64. The standard-library
core separately declares Python >=3.11. Other Python/OS combinations are not
claimed as tested. A GPU is not required.

From the repository root:

```bash
python3.14 -m venv .venv
.venv/bin/python -m pip install -e . -r requirements-search.txt
.venv/bin/python scripts/adaptive_search.py --help
.venv/bin/python scripts/adaptive_search.py reproduce --out report/adaptive-reproduced/NEW_ID
```

Choose a fresh `NEW_ID`. The single reproduce command creates `study/` and
`report/`, including CSVs, figures and the full `report.md`: three policies ×
20 seeds, four shared warmup points, budget 6, concurrency 1. It needs only the
small bundled dataset and collection metadata, **no raw runs, old analysis,
Docker, Octave or openEMS**. Selection sees only observations revealed after
ask. Seed 0 must reproduce the historical order and utilities before the
remaining comparison proceeds. `--dry-run` validates inputs without writing
or fitting a GP. Existing output is never overwritten. `--dataset PATH`
selects another measured table.

Python 3.14 may emit PyTorch's `torch.jit.script` future warning. It is retained,
not suppressed or treated as physical validation. The tested pins and their
Requires-Python constraints are recorded in [the usage guide](docs/ADAPTIVE_SEARCH.md).

## Look at existing results

- [Fifteen-point measured table](results/adaptive-measured-grid/20261125T074507-2d-remaining7/dataset.json)
- [Dataset-bound collection facts](results/adaptive-measured-grid/20261125T074507-2d-remaining7/collection_metadata.json)
- [Verified historical comparison](report/adaptive-comparison/20261125T074507-2d-remaining7/report.md)
- [Main CSV](report/adaptive-comparison/20261125T074507-2d-remaining7/summary.csv)
- [Per-seed CSV](report/adaptive-comparison/20261125T074507-2d-remaining7/per_seed.csv)

Twenty seeds reuse one numerical table; they are not independent physical
experiments. In 15/20 seeds the common warmup already reaches the 95% reporting
threshold. There are 15 distinct unordered warmup sets. Collection wall time,
source-duration sums, cancelled-attempt cost and the current replay's host/CPU
time are reported separately. Replay timing is not solver speedup.

## Synthetic example

```bash
.venv/bin/python scripts/adaptive_search.py demo --out analysis/adaptive/demo-NEW_ID
```

This is a short `SYNTHETIC` demonstration, not a new physical measurement or
the historical 110-campaign study. `report STUDY` is the synthetic report
command; `replay-report STUDY` rebuilds a measured replay report;
`integration-report --run RUN_ROOT` reports one Docker campaign.

## Real Docker operation

The example explicitly names an immutable image ID. Inspect and plan first:

```bash
.venv/bin/python scripts/adaptive_search.py integration-doctor --backend docker --config configs/adaptive/docker_handoff.example.json
.venv/bin/python scripts/adaptive_search.py integration-run --backend docker --config configs/adaptive/docker_handoff.example.json --out runs/adaptive-docker/NEW_ID --dry-run
```

Doctor only inspects the image/resources, without pull/build or a diagnostic
container. Dry-run does not contact Docker or create a run. The example has
`real_execution_enabled=false`: review parameters, image and resource limits,
obtain authorization, and explicitly enable it before removing `--dry-run`.
Approval flags authorize an exploratory local run; they do not imply team
physical approval. Never resume a historical execution with a different image.

```bash
.venv/bin/python scripts/adaptive_search.py integration-status --run runs/adaptive-docker/NEW_ID
.venv/bin/python scripts/adaptive_search.py integration-resume --backend docker --run runs/adaptive-docker/NEW_ID
.venv/bin/python scripts/adaptive_search.py integration-cancel --backend docker --run runs/adaptive-docker/NEW_ID
.venv/bin/python scripts/adaptive_search.py integration-report --run runs/adaptive-docker/NEW_ID --out report/adaptive-trial/NEW_ID
```

The legacy `--campaign ... --execution ...` form remains supported; do not mix
it with `--run`. `openems-execute` is a disabled legacy entry; real high-level
search uses `integration-run`.

## Scope and handoff

- Verified local operation: **Docker ARM64, two workers**, with the matched-budget
  BO/Sobol score comparison above. No clean wall-clock scaling benefit is claimed.
- Euler/Singularity: operator-reported single-case smoke passed; the two-worker
  pilot failed with 0/8 accepted. First/last supplied logs show silicon timeouts.
  This deployment is not ready for formal multi-worker results; see the Euler guide.
- No CHTC/Apptainer/HTCondor/SSH adaptive backend is implemented or verified.
  A Docker command or `--cluster` label is not remote submission.
- Euler FAKE and `slurm/` remain optional development tools, not required steps
  for adaptive search. Native fixed-workload scheduling evidence is separate
  from adaptive-search quality and from this measured replay.

[Usage and command reference](docs/ADAPTIVE_SEARCH.md) ·
[Controller integration and remaining platform boundary](docs/INTEGRATION.md) ·
[Historical trials, partial cancellation and completion](docs/REAL_ADAPTIVE_TRIAL.md) ·
[Result provenance](results/README.md)

Suggested handoff files (review and stage explicitly; no automatic staging):
`optimization/adaptive/`, `scripts/adaptive_search.py`, relevant tests and
requirements, the example/baseline configs, these existing guides, and the small
fifteen-point `dataset.json`, `observations.csv`, `collection_metadata.json`.
Historical comparison CSVs/figures may accompany them. Raw `runs/`, generated
`analysis/`, audit trees, venvs and local settings are not required for offline
reproduction and should not be duplicated into another bundle or search package.

Euler Singularity implementation and staged execution evidence: [setup and staged validation](docs/EULER_ADAPTIVE.md). Docker remains supported.
