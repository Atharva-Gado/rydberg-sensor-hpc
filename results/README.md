# Results and preserved evidence

`fake_sweep.csv` and `sweep.csv` are the placeholder tables used by the Euler fake workflow. They are not physical measurements.

`adaptive_summary.csv` is a compact extract of the already verified synthetic study `analysis/adaptive/synthetic_full_v3`. That study was not rerun for this table. The source report is `analysis/adaptive/synthetic_full_v3_reported/report/per_seed.csv`. The selection-code digest of that study is `b89b5f86640ebbed1c1a5b4e9438e2da6d711e51f422813aea61a53d17af0ec8`.

Each row is `SYNTHETIC`. The score maximizes a negated analytic benchmark, so a higher `median_best_objective` is better. Finite-pool regret is the maximum value in that campaign's finite pool minus the best accepted value. It is not continuous global regret. `median_logical_makespan_seconds` is simulator-logical time from the first start to the last end. It is not host time and it is not cluster queue time.

The table keeps the primary dynamic comparison: Branin and Hartmann-3, policies `bo_async`, `sobol_fixed`, and `random_fixed`, concurrency 1, 2, and 4. Each cell uses five seeds, 0 through 4. The budget is 32 issued attempts. Five seeds times three caps are not fifteen independent replicates. Fixed Sobol and random sequences do not depend on the cap, so their scores repeat and a hit at one cap is the same seed at the other caps. Branin Sobol and Branin random each contribute one hit per cap, which is 3 of 15 only if those caps are added together.

Branin `bo_async` seed 3 at cap 4 is the retained exception. Its best objective is `-0.4344022223818431`, the pool maximum is `-0.41286575771625955`, and the finite-pool regret is `0.021536464665583566`. The other four seeds at that cap reach the pool maximum, so the median regret is still 0. The run does reach the predeclared target `-1.0`.

Recompute the medians from the stored `per_seed.csv` by grouping `comparison=primary`, `scheduling=dynamic`, and the problem, policy, and concurrency above. Take the median of `best_objective`, `finite_pool_regret`, and `makespan_first_start_to_last_end`, and count rows whose `target_status` is `reached`.

## Completed fifteen-point preliminary table

The small shareable input for the current handoff is
`adaptive-measured-grid/20261125T074507-2d-remaining7/`:

- `dataset.json`: fifteen distinct width/gap pairs, full observed scores/CV,
  durations, ROI and input/result/source provenance; `OPENEMS_PRELIMINARY`,
  `physically_validated=false`.
- `observations.csv`: compact measurement rows.
- `collection_metadata.json`: schema version 1, bound to the exact dataset
  digest; recorded collection window, attempt counts and old cancellation cost.
  Its provenance names original records and their file digests. Reproduction
  does not need to read those raw records.

Sources are the six-point pilot, two accepted partial-completion results and
seven later singleton evaluations. Total: 15 accepted, 16 historical attempts,
including one cancelled attempt. The old pending journal was not backfilled.
Maximum observed score: 6.623231113934006 at width 2.3 / gap 0.625 mm, from fixed
collection. The ROI y limits change with gap, and every score uses its own
matched reference/silicon result.

From an installed checkout, with no original runs/analysis or Docker:

```bash
.venv/bin/python scripts/adaptive_search.py reproduce --out report/adaptive-reproduced/NEW_ID
```

This rebuilds the **offline strategy comparison**, not physical simulations:
60 complete campaigns, 360 logical evaluations, zero solver calls. Expected
median Best@6: BO 6.438339873375376, fixed Sobol 6.623231113934006, random
6.438339873375376. Highest-value hits are 9/20, 13/20 and 9/20; 95% hits are
16/20, 20/20 and 18/20. BO did not win. There are 15 distinct warmup sets;
15/20 shared warmups already reach 95%, and 9/20 contain the maximum.

Missing collection metadata is reported as unknown rather than zero. A metadata
file bound to another dataset is rejected. The historical comparison is under
`report/adaptive-comparison/20261125T074507-2d-remaining7/`; reproduce writes a
new directory. Package versions, newly measured CPU time and PNG bytes need not
be identical; seed 0's gate and numerical CSVs remain the checks. No physical
optimum, statistical significance or solver speedup is claimed.

## Final real two-worker case-study export

`adaptive-case-study/20261126T010519Z-2w-seed0/` contains the 48 attempted BO/Sobol evaluations,
both frozen configs, the common pool, and a digest-bound manifest with source
hashes, versions and elapsed records. It is a compact reporting snapshot, not a
new replay experiment or raw solver verification bundle.

BO best: 7.209920375398445; fixed Sobol best: 6.607535507414609.
Each attempted 24 candidates with identical pool/model/configured resources.
There were 22/21 accepted and 2/3 failures. Random was not run.
The 9.1% score difference is one preliminary paired-seed outcome, not significance,
a global optimum, a faster runtime, or proof of fewer required evaluations.

```bash
python3 scripts/summarize_adaptive_case.py --out /tmp/rydberg-case-NEW
```

The standard-library command recomputes summary tables and prefix best values
from the compact export without fitting a model, contacting a runtime or opening
the ignored source runs. It checks hashes and input structure, not the truth of
the original field integrations. Keep original raw runs for stronger audits.
