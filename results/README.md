# Small result fixtures

`fake_sweep.csv` and `sweep.csv` are the placeholder tables used by the Euler fake workflow. They are not physical measurements.

`adaptive_summary.csv` is a compact extract of the already verified synthetic study `analysis/adaptive/synthetic_full_v3`. That study was not rerun for this table. The source report is `analysis/adaptive/synthetic_full_v3_reported/report/per_seed.csv`. The selection-code digest of that study is `b89b5f86640ebbed1c1a5b4e9438e2da6d711e51f422813aea61a53d17af0ec8`.

Each row is `SYNTHETIC`. The score maximizes a negated analytic benchmark, so a higher `median_best_objective` is better. Finite-pool regret is the maximum value in that campaign's finite pool minus the best accepted value. It is not continuous global regret. `median_logical_makespan_seconds` is simulator-logical time from the first start to the last end. It is not host time and it is not cluster queue time.

The table keeps the primary dynamic comparison: Branin and Hartmann-3, policies `bo_async`, `sobol_fixed`, and `random_fixed`, concurrency 1, 2, and 4. Each cell uses five seeds, 0 through 4. The budget is 32 issued attempts. Five seeds times three caps are not fifteen independent replicates. Fixed Sobol and random sequences do not depend on the cap, so their scores repeat and a hit at one cap is the same seed at the other caps. Branin Sobol and Branin random each contribute one hit per cap, which is 3 of 15 only if those caps are added together.

Branin `bo_async` seed 3 at cap 4 is the retained exception. Its best objective is `-0.4344022223818431`, the pool maximum is `-0.41286575771625955`, and the finite-pool regret is `0.021536464665583566`. The other four seeds at that cap reach the pool maximum, so the median regret is still 0. The run does reach the predeclared target `-1.0`.

Recompute the medians from the stored `per_seed.csv` by grouping `comparison=primary`, `scheduling=dynamic`, and the problem, policy, and concurrency above. Take the median of `best_objective`, `finite_pool_regret`, and `makespan_first_start_to_last_end`, and count rows whose `target_status` is `reached`.
