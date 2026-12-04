# Final adaptive-search case study

**Result:** in one real two-worker, matched-attempt-budget case,
adaptive BO achieved a best accepted mean field enhancement of **7.209920×**
versus **6.607536×** for fixed Sobol: an observed **9.1166%** difference.
These are OPENEMS_PRELIMINARY numerical-model results,
`physically_validated=false`.

![BO and fixed Sobol comparison](comparison.png)

## 1. Research question and contribution

Each geometry requires a costly electromagnetic evaluation. We ask whether using
completed simulation results to select subsequent geometries can improve the best
observed design within a fixed number of attempted evaluations.

The implemented contribution is a durable asynchronous simulation/search loop:
finite-pool ask/tell, Gaussian-process / qLogNEI selection with pending candidates,
parallel evaluator execution, result validation, failure handling and restartable
records. It is implemented in Python around the openEMS solver; this report does
not claim a new electromagnetic solver, CUDA kernel, or a new Bayesian optimizer.

Two distinct decisions must be separated:
- **Search:** which geometry to evaluate next.
- **Scheduling:** when and where to execute it.

Both policies in this case use the same dynamic refill scheduler.
Fixed Sobol follows a predetermined candidate order; BO updates its choice using
accepted observations. This is a search-policy comparison, not a comparison of
adaptive refill against a fixed-batch barrier.

## 2. Workflow

```mermaid
flowchart TB
    A["Select candidate: fixed Sobol or GP/qLogNEI"]
    B["Worker 1: geometry, reference, silicon, metrics"]
    C["Worker 2: geometry, reference, silicon, metrics"]
    D["Validate identity and result; record success or failure"]
    A --> B
    A --> C
    B --> D
    C --> D
    D -->|"Tell result; refill a free slot"| A
```

Every evaluation generates a model/mesh and runs matched reference and silicon
cases. The provisional objective maximizes `mean_field_enhancement`,
the area-weighted mean field magnitude in the candidate's sensing-region plane
relative to its own reference. Runtime is not part of the score.
The ROI changes with gap under the same sampling rules; it is not a fixed common
volume. `field_cv` is retained as a diagnostic, not an objective or constraint.

The first six issued designs share the warmup order. This is not a barrier that
requires all six to finish before later work starts. Once sufficient accepted
observations exist, qLogNEI considers completed observations and pending
coordinates; pending candidates are not training labels.
Failed or timed-out attempts consume budget and keep null objectives.

## 3. Experimental setup

| Factor | Shared configuration |
| --- | --- |
| Candidate pool | 64 candidates, identical complete pool file |
| Geometry domain | Rail width 2.0–2.4 mm; gap 0.5–0.75 mm; both step 0.025 mm |
| Underlying discrete domain | 187 possible coordinate pairs; not exhaustively measured |
| Budget | 24 attempted evaluations per policy |
| Warmup / seed | Six shared warmup designs; seed 0 |
| Parallel workers | Two, with two solver threads / 4 GiB per worker |
| Model | Same baseline, mesh, material, excitation and sampling definitions |
| Timesteps / stopping criterion | 60000 maximum; requested logged energy threshold -50 dB |
| Reference / silicon / case timeout | 1800 / 5400 / 7200 seconds |
| Runtime | Local macOS host optimizer; ARM64 Linux Docker evaluator |
| Image / evaluator source / baseline | Identical immutable image ID and source/baseline digests |

The complete configs and versions are in the
[compact export](../../../results/adaptive-case-study/20261126T010519Z-2w-seed0/manifest.json).
The compared frozen campaign configs differ only in policy and campaign ID.

## 4. Observations

| Metric | Adaptive BO | Fixed Sobol |
| --- | ---: | ---: |
| Attempts / terminal / pending | 24 / 24 / 0 | 24 / 24 / 0 |
| Accepted / failed | 22 / 2 | 21 / 3 |
| Best accepted score | 7.209920375398445 | 6.607535507414609 |
| Best width × gap, mm | 2.275 × 0.525 | 2.300 × 0.675 |
| Issued request number of best result | 11 | 7 |
| Best-design field CV | 0.483223 | 0.510626 |
| Observed controller elapsed | 43181.168 s (~12.0 h) | 40763.103 s (~11.3 h) |

At the seventh issued prefix, Sobol's best score was 6.6075 and BO's was 6.4008.
BO overtook it at the eleventh request, reaching 7.2099.
Neither policy subsequently improved its own maximum.

The six BO warmup observations had a best score of 5.749821844972749.
BO improved this by 25.4%, but that within-run improvement is not itself a baseline
comparison: BO also received more evaluation opportunities after warmup.
The 9.1% figure is the matched-attempt-budget comparison to Sobol.

All 18 BO selections recorded a pending candidate. Independent journal replay
matched those pending IDs and observation counts to preceding events.
This supports real asynchronous selection while another simulation was pending;
it does not establish CPU utilization or parallel speedup.

### Failure-aware interpretation

Failures are retained in both budgets. Sobol's first warmup failed, so although
the warmup designs match, the successful initial observations do not.
Sobol request 9, at 2.275 × 0.575 mm, timed out; the same geometry scored 6.9195
in BO's separate run. Execution failures can therefore affect the observed gap.
Do not replace Sobol failures using BO's measurements or report equal successful
budgets. The BO-best geometry was not among Sobol's first 24 issued designs.

The new analysis checked all 43 accepted journal scores against the corresponding
result files, their existing logged stopping checks, common configuration, and
all 48 cleanup records. It did not independently recompute HDF5 field integrals.

## 5. What is and is not supported

**Supported:** this real, one-seed end-to-end case produced a higher best accepted
score with adaptive BO than fixed Sobol under the same attempted budget and
configured resources.

**Not established:** universal superiority; statistical significance; the best of
all 64 candidates or the continuous domain; fewer evaluations to a predeclared
target; faster elapsed time; or a physically validated sensor design.

BO elapsed was longer in this observation. Background image building and other
host activity overlapped the local run; host and container clock intervals also
differed for late attempts. Do not derive a clean scaling/speedup claim.

Mean enhancement and field uniformity are separate: the BO best has CV 0.483,
higher than the BO warmup best's 0.414. Maximizing mean enhancement did not
simultaneously optimize uniformity.

Random was not run for this final case. No further simulation is required for
closeout. Additional seeds, a random baseline and clean scheduling benchmarks
remain optional future studies, not completed evidence.

### Preserve the historical negative result

The earlier fifteen-point, budget-six, twenty-seed **offline replay** had BO median
Best@6 of 6.438340 versus Sobol 6.623231 and random 6.438340: BO did not win.
Those twenty seeds reused one measured table and were not independent physical
repeats. Different candidate pools/budgets and replay vs real execution must stay
separate. The new case does not overwrite or invalidate the older observation.

### Euler platform status

Operator-provided remote logs show:
- Single-case batch smoke job 131125: 1 accepted / 0 failed, score 3.666372 at
  2.2 × 0.65 mm, completed in about 90 minutes.
- Two-worker pilot job 131257: 0 accepted / 8 failed, no scores.
  First/last supplied logs show silicon timeouts at 5400 seconds, still below the
  requested -50 dB criterion and below the timestep cap.

Raw Euler directories were not imported into this compact export.
Multi-worker Euler success, CPU-topology/root-cause diagnosis, and CHTC operation
are not claimed. The failed pilot is a deployment limitation, not another
search-quality comparison. Further Euler investigation is outside closeout.

## 6. Reproduction and handoff

From a checkout containing the compact data:

```bash
python3 scripts/summarize_adaptive_case.py --out /tmp/rydberg-case-NEW
```

This standard-library-only command verifies the export and regenerates
`summary.json`, `summary.csv`, `best-vs-attempt.csv` and a short `report.md`.
It needs no raw runs, Docker, openEMS or optimizer dependencies.
The reviewed figure is committed here; independent plots can be made from the
regenerated prefix CSV. Existing output directories are refused.

This is **report-statistic regeneration**, not BO replay or raw-physics verification.
Use the existing `reproduce` command for the separate fifteen-point offline study,
and `integration-report` for a local original run when raw files are available.

Original Docker run roots:
- `runs/adaptive-docker/20261126T010519Z-2w-seed0/bo`
- `runs/adaptive-docker/20261126T010519Z-2w-seed0/sobol`

Keep original runs unchanged on the operator machine. The export records hashes,
configs, the pool, package versions and 48 outcome rows; it is not a backup of
all raw simulation files. No commit/push, solver run or algorithm change was
performed as part of closeout.

