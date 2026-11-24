# OFFLINE REPLAY · MEASURED OPENEMS DATA

Finite numerical-model measured reference table. Not validated physical ground truth.

- Dataset digest: `7368271a5e4e181cdac6eb865679937753883974aad79fb5abc4685c9ae5fe95`
- Label: OFFLINE_REPLAY_FROM_OPENEMS_PRELIMINARY
- solver_ran: false
- Real solver calls in this replay: 0
- Logical evaluations: 90 (15 campaigns, not 15 physical repeats and not 90 new simulations)
- Nine-point maximum used only for scoring: 5.138510846156512
- 95% reporting threshold: 4.881585303848686
- The 95% line is a method-comparison mark, not a sensor specification.
- Recorded durations are a cost estimate from the source runs, not a new wall clock.
- Replay CPU time is not a solver speedup.

On this five-seed replay, the three policies have the same median best score at evaluation 6.
Five seeds share one measured table, so this file does not claim statistical significance.

## Seed 0 Bayesian sequence

Seed 0 Bayesian optimization reproduced the historical six-point order and utilities.

## Per seed

- seed 0 bo_async: best 5.138510846156512, regret 0.0, evaluations to 95% 2, warmup_reached True, improvement after warmup 0.0
- seed 0 sobol_fixed: best 5.138510846156512, regret 0.0, evaluations to 95% 2, warmup_reached True, improvement after warmup 0.0
- seed 0 random_fixed: best 5.138510846156512, regret 0.0, evaluations to 95% 2, warmup_reached True, improvement after warmup 0.0
- seed 1 bo_async: best 5.138510846156512, regret 0.0, evaluations to 95% 6, warmup_reached False, improvement after warmup 1.0423271738275215
- seed 1 sobol_fixed: best 5.138510846156512, regret 0.0, evaluations to 95% 5, warmup_reached False, improvement after warmup 1.0423271738275215
- seed 1 random_fixed: best 4.096183672328991, regret 1.0423271738275215, evaluations to 95% not_reached, warmup_reached False, improvement after warmup 0.0
- seed 2 bo_async: best 5.138510846156512, regret 0.0, evaluations to 95% 6, warmup_reached False, improvement after warmup 1.0423271738275215
- seed 2 sobol_fixed: best 4.594025496939137, regret 0.5444853492173749, evaluations to 95% not_reached, warmup_reached False, improvement after warmup 0.4978418246101466
- seed 2 random_fixed: best 5.138510846156512, regret 0.0, evaluations to 95% 6, warmup_reached False, improvement after warmup 1.0423271738275215
- seed 3 bo_async: best 5.138510846156512, regret 0.0, evaluations to 95% 6, warmup_reached False, improvement after warmup 1.0423271738275215
- seed 3 sobol_fixed: best 5.138510846156512, regret 0.0, evaluations to 95% 6, warmup_reached False, improvement after warmup 1.0423271738275215
- seed 3 random_fixed: best 4.594025496939137, regret 0.5444853492173749, evaluations to 95% not_reached, warmup_reached False, improvement after warmup 0.4978418246101466
- seed 4 bo_async: best 5.138510846156512, regret 0.0, evaluations to 95% 5, warmup_reached False, improvement after warmup 0.5444853492173749
- seed 4 sobol_fixed: best 5.138510846156512, regret 0.0, evaluations to 95% 6, warmup_reached False, improvement after warmup 0.5444853492173749
- seed 4 random_fixed: best 5.138510846156512, regret 0.0, evaluations to 95% 5, warmup_reached False, improvement after warmup 0.5444853492173749

A warmup hit is shared by every policy for that seed and is not credited to Bayesian optimization.
not_reached stays censored. It is not imputed as a success at evaluation 6.
