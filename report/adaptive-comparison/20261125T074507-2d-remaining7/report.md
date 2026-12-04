# OFFLINE REPLAY · MEASURED OPENEMS DATA

Preliminary finite numerical-model table, not physical ground truth. Fifteen width/gap pairs from matched openEMS preliminary evaluations.

- Dataset digest: `6f14d286ef28130cf726c620d5901fbfeec05866e3cfc058cd0013c6719c6e4b`
- Schema: width_gap_2d
- Label: OFFLINE_REPLAY_FROM_OPENEMS_PRELIMINARY
- solver_ran: false
- Real solver calls in this replay: 0
- Logical evaluations: 360 logical evaluations across 60 complete campaigns (60 planned; incomplete campaigns stay out of the complete medians)
- Incomplete campaigns: 0
- Fifteen-point maximum used only for scoring: 6.623231113934006 at 2.3 mm × 0.625 mm
- 95% reporting threshold: 6.292069558237305
- The 95% line is a method-comparison mark, not a sensor specification.
- Recorded durations are a cost estimate from the source runs, not a new wall clock.
- Replay CPU time is not a solver speedup.

On this 20-seed replay, Bayesian optimization does not have a higher median best score than both baselines among complete campaigns.
Twenty seeds share one measured table, so this file does not claim statistical significance. Distinct unordered warmup sets are counted below.

- Distinct unordered warmup sets among complete BO seeds: 15

## Main comparison

| Policy | Best at 6 median [Q1, Q3] | Median regret | Found max | Reached 95% | not_reached | Median improvement after warmup |
|---|---:|---:|---:|---:|---:|---:|
| bo_async | 6.438340 [6.301946, 6.623231] | 0.184891 | 9/20 | 16/20 | 4 | 0.000000 |
| sobol_fixed | 6.623231 [6.438340, 6.623231] | 0.000000 | 13/20 | 20/20 | 0 | 0.000000 |
| random_fixed | 6.438340 [6.404242, 6.623231] | 0.184891 | 9/20 | 18/20 | 2 | 0.000000 |

All 60 campaigns are complete; no incomplete campaign is folded into these medians. There are 15 distinct unordered warmup sets across the 20 seeds. The 95% threshold is 6.2920695582373.

### First evaluation reaching 95%

| Policy | 1 | 2 | 3 | 4 | 5 | 6 | not_reached |
|---|---:|---:|---:|---:|---:|---:|---:|
| bo_async | 7 | 1 | 3 | 4 | 0 | 1 | 4 |
| sobol_fixed | 7 | 1 | 3 | 4 | 0 | 5 | 0 |
| random_fixed | 7 | 1 | 3 | 4 | 2 | 1 | 2 |

In 15/20 seeds, the shared four-point warmup already reaches 95%; in 9/20 it already contains the grid maximum. All BO and random-search maximum hits come from those warmups. Fixed Sobol adds four maximum hits after warmup. The maximum coordinate itself was measured by fixed collection, not BO. These seeds reuse one preliminary numerical table and do not establish statistical significance or a physical optimum.

## Seed 0 Bayesian sequence

Seed 0 Bayesian optimization reproduced the historical two-parameter pilot order and utilities.

## Per seed

- seed 0 bo_async: complete True, best 5.138510846156512, regret 1.4847202677774938, evaluations to 95% not_reached, found_table_max False, warmup_reached False, improvement after warmup 0.0
- seed 0 sobol_fixed: complete True, best 6.623231113934006, regret 0.0, evaluations to 95% 6, found_table_max True, warmup_reached False, improvement after warmup 1.4847202677774938
- seed 0 random_fixed: complete True, best 6.438339873375376, regret 0.18489124055863027, evaluations to 95% 5, found_table_max False, warmup_reached False, improvement after warmup 1.2998290272188635
- seed 1 bo_async: complete True, best 6.438339873375376, regret 0.18489124055863027, evaluations to 95% 2, found_table_max False, warmup_reached True, improvement after warmup 0.0
- seed 1 sobol_fixed: complete True, best 6.438339873375376, regret 0.18489124055863027, evaluations to 95% 2, found_table_max False, warmup_reached True, improvement after warmup 0.0
- seed 1 random_fixed: complete True, best 6.438339873375376, regret 0.18489124055863027, evaluations to 95% 2, found_table_max False, warmup_reached True, improvement after warmup 0.0
- seed 2 bo_async: complete True, best 6.623231113934006, regret 0.0, evaluations to 95% 1, found_table_max True, warmup_reached True, improvement after warmup 0.0
- seed 2 sobol_fixed: complete True, best 6.623231113934006, regret 0.0, evaluations to 95% 1, found_table_max True, warmup_reached True, improvement after warmup 0.0
- seed 2 random_fixed: complete True, best 6.623231113934006, regret 0.0, evaluations to 95% 1, found_table_max True, warmup_reached True, improvement after warmup 0.0
- seed 3 bo_async: complete True, best 3.8670174418688656, regret 2.7562136720651402, evaluations to 95% not_reached, found_table_max False, warmup_reached False, improvement after warmup 0.0
- seed 3 sobol_fixed: complete True, best 6.438339873375376, regret 0.18489124055863027, evaluations to 95% 6, found_table_max False, warmup_reached False, improvement after warmup 2.57132243150651
- seed 3 random_fixed: complete True, best 3.8670174418688656, regret 2.7562136720651402, evaluations to 95% not_reached, found_table_max False, warmup_reached False, improvement after warmup 0.0
- seed 4 bo_async: complete True, best 6.623231113934006, regret 0.0, evaluations to 95% 1, found_table_max True, warmup_reached True, improvement after warmup 0.0
- seed 4 sobol_fixed: complete True, best 6.623231113934006, regret 0.0, evaluations to 95% 1, found_table_max True, warmup_reached True, improvement after warmup 0.0
- seed 4 random_fixed: complete True, best 6.623231113934006, regret 0.0, evaluations to 95% 1, found_table_max True, warmup_reached True, improvement after warmup 0.0
- seed 5 bo_async: complete True, best 6.623231113934006, regret 0.0, evaluations to 95% 3, found_table_max True, warmup_reached True, improvement after warmup 0.0
- seed 5 sobol_fixed: complete True, best 6.623231113934006, regret 0.0, evaluations to 95% 3, found_table_max True, warmup_reached True, improvement after warmup 0.0
- seed 5 random_fixed: complete True, best 6.623231113934006, regret 0.0, evaluations to 95% 3, found_table_max True, warmup_reached True, improvement after warmup 0.0
- seed 6 bo_async: complete True, best 6.623231113934006, regret 0.0, evaluations to 95% 1, found_table_max True, warmup_reached True, improvement after warmup 0.0
- seed 6 sobol_fixed: complete True, best 6.623231113934006, regret 0.0, evaluations to 95% 1, found_table_max True, warmup_reached True, improvement after warmup 0.0
- seed 6 random_fixed: complete True, best 6.623231113934006, regret 0.0, evaluations to 95% 1, found_table_max True, warmup_reached True, improvement after warmup 0.0
- seed 7 bo_async: complete True, best 6.623231113934006, regret 0.0, evaluations to 95% 3, found_table_max True, warmup_reached True, improvement after warmup 0.0
- seed 7 sobol_fixed: complete True, best 6.623231113934006, regret 0.0, evaluations to 95% 3, found_table_max True, warmup_reached True, improvement after warmup 0.0
- seed 7 random_fixed: complete True, best 6.623231113934006, regret 0.0, evaluations to 95% 3, found_table_max True, warmup_reached True, improvement after warmup 0.0
- seed 8 bo_async: complete True, best 6.438339873375376, regret 0.18489124055863027, evaluations to 95% 4, found_table_max False, warmup_reached True, improvement after warmup 0.0
- seed 8 sobol_fixed: complete True, best 6.438339873375376, regret 0.18489124055863027, evaluations to 95% 4, found_table_max False, warmup_reached True, improvement after warmup 0.0
- seed 8 random_fixed: complete True, best 6.438339873375376, regret 0.18489124055863027, evaluations to 95% 4, found_table_max False, warmup_reached True, improvement after warmup 0.0
- seed 9 bo_async: complete True, best 6.438339873375376, regret 0.18489124055863027, evaluations to 95% 4, found_table_max False, warmup_reached True, improvement after warmup 0.0
- seed 9 sobol_fixed: complete True, best 6.438339873375376, regret 0.18489124055863027, evaluations to 95% 4, found_table_max False, warmup_reached True, improvement after warmup 0.0
- seed 9 random_fixed: complete True, best 6.438339873375376, regret 0.18489124055863027, evaluations to 95% 4, found_table_max False, warmup_reached True, improvement after warmup 0.0
- seed 10 bo_async: complete True, best 6.3019464543372585, regret 0.32128465959674735, evaluations to 95% 6, found_table_max False, warmup_reached False, improvement after warmup 1.1634356081807464
- seed 10 sobol_fixed: complete True, best 6.438339873375376, regret 0.18489124055863027, evaluations to 95% 6, found_table_max False, warmup_reached False, improvement after warmup 1.2998290272188635
- seed 10 random_fixed: complete True, best 6.438339873375376, regret 0.18489124055863027, evaluations to 95% 6, found_table_max False, warmup_reached False, improvement after warmup 1.2998290272188635
- seed 11 bo_async: complete True, best 6.3019464543372585, regret 0.32128465959674735, evaluations to 95% 1, found_table_max False, warmup_reached True, improvement after warmup 0.0
- seed 11 sobol_fixed: complete True, best 6.623231113934006, regret 0.0, evaluations to 95% 1, found_table_max True, warmup_reached True, improvement after warmup 0.32128465959674735
- seed 11 random_fixed: complete True, best 6.3019464543372585, regret 0.32128465959674735, evaluations to 95% 1, found_table_max False, warmup_reached True, improvement after warmup 0.0
- seed 12 bo_async: complete True, best 6.3019464543372585, regret 0.32128465959674735, evaluations to 95% 3, found_table_max False, warmup_reached True, improvement after warmup 0.0
- seed 12 sobol_fixed: complete True, best 6.623231113934006, regret 0.0, evaluations to 95% 3, found_table_max True, warmup_reached True, improvement after warmup 0.32128465959674735
- seed 12 random_fixed: complete True, best 6.3019464543372585, regret 0.32128465959674735, evaluations to 95% 3, found_table_max False, warmup_reached True, improvement after warmup 0.0
- seed 13 bo_async: complete True, best 3.8670174418688656, regret 2.7562136720651402, evaluations to 95% not_reached, found_table_max False, warmup_reached False, improvement after warmup 0.0
- seed 13 sobol_fixed: complete True, best 6.3019464543372585, regret 0.32128465959674735, evaluations to 95% 6, found_table_max False, warmup_reached False, improvement after warmup 2.434929012468393
- seed 13 random_fixed: complete True, best 3.8670174418688656, regret 2.7562136720651402, evaluations to 95% not_reached, found_table_max False, warmup_reached False, improvement after warmup 0.0
- seed 14 bo_async: complete True, best 6.623231113934006, regret 0.0, evaluations to 95% 1, found_table_max True, warmup_reached True, improvement after warmup 0.0
- seed 14 sobol_fixed: complete True, best 6.623231113934006, regret 0.0, evaluations to 95% 1, found_table_max True, warmup_reached True, improvement after warmup 0.0
- seed 14 random_fixed: complete True, best 6.623231113934006, regret 0.0, evaluations to 95% 1, found_table_max True, warmup_reached True, improvement after warmup 0.0
- seed 15 bo_async: complete True, best 3.8670174418688656, regret 2.7562136720651402, evaluations to 95% not_reached, found_table_max False, warmup_reached False, improvement after warmup 0.006686293978955593
- seed 15 sobol_fixed: complete True, best 6.438339873375376, regret 0.18489124055863027, evaluations to 95% 6, found_table_max False, warmup_reached False, improvement after warmup 2.5780087254854656
- seed 15 random_fixed: complete True, best 6.438339873375376, regret 0.18489124055863027, evaluations to 95% 5, found_table_max False, warmup_reached False, improvement after warmup 2.5780087254854656
- seed 16 bo_async: complete True, best 6.3019464543372585, regret 0.32128465959674735, evaluations to 95% 1, found_table_max False, warmup_reached True, improvement after warmup 0.0
- seed 16 sobol_fixed: complete True, best 6.623231113934006, regret 0.0, evaluations to 95% 1, found_table_max True, warmup_reached True, improvement after warmup 0.32128465959674735
- seed 16 random_fixed: complete True, best 6.3019464543372585, regret 0.32128465959674735, evaluations to 95% 1, found_table_max False, warmup_reached True, improvement after warmup 0.0
- seed 17 bo_async: complete True, best 6.623231113934006, regret 0.0, evaluations to 95% 4, found_table_max True, warmup_reached True, improvement after warmup 0.0
- seed 17 sobol_fixed: complete True, best 6.623231113934006, regret 0.0, evaluations to 95% 4, found_table_max True, warmup_reached True, improvement after warmup 0.0
- seed 17 random_fixed: complete True, best 6.623231113934006, regret 0.0, evaluations to 95% 4, found_table_max True, warmup_reached True, improvement after warmup 0.0
- seed 18 bo_async: complete True, best 6.623231113934006, regret 0.0, evaluations to 95% 4, found_table_max True, warmup_reached True, improvement after warmup 0.0
- seed 18 sobol_fixed: complete True, best 6.623231113934006, regret 0.0, evaluations to 95% 4, found_table_max True, warmup_reached True, improvement after warmup 0.0
- seed 18 random_fixed: complete True, best 6.623231113934006, regret 0.0, evaluations to 95% 4, found_table_max True, warmup_reached True, improvement after warmup 0.0
- seed 19 bo_async: complete True, best 6.623231113934006, regret 0.0, evaluations to 95% 1, found_table_max True, warmup_reached True, improvement after warmup 0.0
- seed 19 sobol_fixed: complete True, best 6.623231113934006, regret 0.0, evaluations to 95% 1, found_table_max True, warmup_reached True, improvement after warmup 0.0
- seed 19 random_fixed: complete True, best 6.623231113934006, regret 0.0, evaluations to 95% 1, found_table_max True, warmup_reached True, improvement after warmup 0.0

A warmup hit is shared by every policy for that seed and is not credited to Bayesian optimization.
not_reached stays censored. It is not imputed as a success at evaluation 6.
Incomplete campaigns are excluded from the complete-campaign medians.

## Collection cost and warmup diversity

```json
{
  "accepted": 15,
  "dataset": "/Users/liyunchen/Desktop/rydberg-sensor-hpc/results/adaptive-measured-grid/20261125T074507-2d-remaining7",
  "distinct_warmup_sets": 15,
  "historical_attempts_including_cancelled": 16,
  "historical_cancelled": 1,
  "historical_cancelled_attempt_wall_seconds": 3165.1675770282745,
  "new_attempts": 7,
  "new_campaign_wall_seconds": 17083.339124679565,
  "physically_validated": false,
  "replay": "/Users/liyunchen/Desktop/rydberg-sensor-hpc/analysis/adaptive/measured-grid-replay/20261125T074507-2d-remaining7",
  "replay_cpu_seconds": 3.2053599999999998,
  "replay_solver_calls": 0,
  "replay_wall_seconds": 3.5880849361419678,
  "report": "/Users/liyunchen/Desktop/rydberg-sensor-hpc/report/adaptive-comparison/20261125T074507-2d-remaining7",
  "sampling_roi_by_gap": {
    "0.5": [
      {
        "average_method": "area_weighted_trapezoidal",
        "x_limits_m": [
          0.0001250000059371814,
          0.019875001162290573
        ],
        "y_limits_m": [
          -0.0001875000016298145,
          0.0001875000016298145
        ],
        "z_m": 0.000750000006519258
      }
    ],
    "0.625": [
      {
        "average_method": "area_weighted_trapezoidal",
        "x_limits_m": [
          0.0001250000059371814,
          0.019875001162290573
        ],
        "y_limits_m": [
          -0.0002500000118743628,
          0.0002500000118743628
        ],
        "z_m": 0.000750000006519258
      }
    ],
    "0.75": [
      {
        "average_method": "area_weighted_trapezoidal",
        "x_limits_m": [
          0.0001250000059371814,
          0.019875001162290573
        ],
        "y_limits_m": [
          -0.00031250002211891115,
          0.00031250002211891115
        ],
        "z_m": 0.000750000006519258
      }
    ]
  },
  "source_evaluation_seconds_sum": 38197.827364523924,
  "new_collection_makespan_seconds": 17093.599550008774,
  "provisional_replay_cpu_seconds": 3.027238999999554,
  "total_recorded_replay_cpu_seconds": 6.232598999999554
}
```

ROI coordinates above come from the accepted results. The same sampling rules are used, but the y limits and averaging area change with gap; each score uses its own matched reference and silicon ROI. These are preliminary model scores, not a physically validated optimum.

Seven new points came from fixed collection, not BO selection. The old cancelled attempt remains in the historical cost (16 attempts, 15 accepted). Source-duration sums, new campaign wall time and host replay CPU time are separate; none is a solver speedup.

## Implementation verification and preservation

- Final software regression: 158 tests, 145 passed, 13 skipped, 0 failures/errors.
- Full Ruff: 120 diagnostics (unchanged); strict Pyright: 673 errors, down from 680. No new diagnostics.
- Historical/protected files: 5862 unchanged SHA-256 digests; new accepted source files: 364 unchanged through export/status recovery. Git index, branch and HEAD were preserved.
- Original cancelled attempt remains cancelled in execution evidence and pending in its old search journal; that journal was not backfilled. It contributes 3165.1675770282745 seconds and one historical attempt, never a measured score.
- Each of the seven new campaigns has one accepted attempt, confirmed exit 0, collected logs and confirmed cleanup. Total: 15 accepted coordinates, 16 historical attempts including the old cancellation.
- A final-wrapper summary-field error was repaired using the same root with accepted points skipped. Export metadata was then made explicit before the final replay. Original solver sources/results stayed byte-identical. Both offline exports have identical 60 campaign/step traces; no solver was restarted.
- `physically_validated=false` is explicitly bound into the final dataset digest `6f14d286ef28130cf726c620d5901fbfeec05866e3cfc058cd0013c6719c6e4b`; all input/result/source provenance remains available in the dataset and original run folders.

The actual seven-campaign collection window is 17093.599550008774 seconds (first campaign start to last campaign finish), including between-campaign gaps. Campaign wall times sum to 17083.339124679565 seconds. Preflight tests, offline replay and report generation are outside this collection window. The provisional export replay used 3.027238999999554 CPU seconds; the final canonical replay used 3.20536 CPU seconds. Both used zero solver calls.
