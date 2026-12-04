# Adaptive search verification record

This is the implementer's evidence for an external reviewer. It is not an independent verification, and it is not a completed physical optimization.

Base commit: `9d58722979f6270362d0a4f3442cd4c783cf6b81` on branch `feature/adaptive-search`. No commit or push was made for this work. The remote was not updated.

## What was executed

| Command | Exit | Output |
| --- | --- | --- |
| `PYTHONPATH=scripts .venv/bin/python scripts/adaptive_search.py demo --out analysis/adaptive/demo-synthetic-v1` | 0 | Small preset, 5 campaigns, plus `local_executor/` |
| `PYTHONPATH=scripts .venv/bin/python scripts/adaptive_search.py benchmark --config configs/adaptive/synthetic_demo.json --out analysis/adaptive/synthetic_full_v1` | 0 | 110 campaigns, about 352 seconds of host time |
| `PYTHONPATH=scripts .venv/bin/python -m unittest discover -s tests` | 0 | 27 tests, including the scheduling oracles |
| `.venv/bin/python scripts/verify_workflow.py` | 0 | Legacy HFSS/fake workflow still passes |
| `.venv/bin/ruff check scripts tests` | 0 | No findings |
| `.venv/bin/pyright` | 1 | Only the 9 pre-existing errors in `scripts/prepare_slot.py` |

Pyright was already failing on `scripts/prepare_slot.py` before this work: missing annotations on `prepare(config_path, output_dir)` and the unknown values that follow from them. Those 9 errors are unchanged. The new modules and tests add no Pyright errors. `prepare_slot.py` was not removed from the check and was not edited to silence it. Ruff was not given a wider ignore list.

`configs/slot_baseline.json` remains sha256 `792ff2b536958e2fab2c5a0d17a0bead9842e7ed7117313a3e539ef1dbe8ecc4`. `examples/baseline_metrics_v1.json` remains sha256 `db375191da43bed7a340f27b126635d356dd295c9af6019d512580ee8e72e299`. The sample is still `postprocessed_preliminary` and `optimization_ready` is false.

## Synthetic suite

Config: `configs/adaptive/synthetic_demo.json`, study id `synthetic_full_v1`. Problems: negated Branin and negated Hartmann-3. Seeds 0 through 4. Pool 1024. Budget 32 issued attempts. Warmup 8. Monte Carlo samples 128. Every campaign finished in state `complete`. No accepted result was dropped. There were no failed synthetic evaluations in this suite (`failed_or_ineligible` is 0 on all 110 rows).

The score is the negated benchmark. Higher is better. Finite-pool regret is the pool maximum minus the best accepted value. It is not continuous global regret. Targets were locked before the run: Branin `-1.0`, Hartmann-3 `2.5`. Logical time starts at 0, so first-start-to-last-end and submission-to-end are the same number. Host time is recorded separately.

Primary comparison, dynamic scheduling, median and interquartile range across the five seeds:

| Problem | Policy | Cap | Median best | Median finite-pool regret | Median logical makespan |
| --- | --- | --- | --- | --- | --- |
| Branin | bo_async | 1, 2 | -0.412866 | 0 | 176.98 s at cap 1; 86.23 s at cap 2 |
| Branin | bo_async | 4 | -0.427581 | 0 | 48.66 s |
| Branin | random_fixed | 1, 2, 4 | -2.91387 | 2.501 | 187.74 / 94.12 / 49.49 s |
| Branin | sobol_fixed | 1, 2, 4 | -3.01542 | 2.610 | 173.47 / 87.25 / 45.99 s |
| Hartmann-3 | bo_async | 1, 2, 4 | 3.82870 | 0 | 187.85 / 94.97 / 47.43 s |
| Hartmann-3 | random_fixed | 1, 2, 4 | 3.53404 | 0.246 | 172.89 / 88.11 / 45.86 s |
| Hartmann-3 | sobol_fixed | 1, 2, 4 | 3.61769 | 0.213 | 179.48 / 92.59 / 49.56 s |

Fixed-point and random selection do not depend on the concurrency cap, so their best values repeat across caps. Asynchronous Bayesian selection can change with the cap because pending candidates change.

All 15 primary Branin `bo_async` runs reached the target `-1.0` (15/15). Primary Branin `sobol_fixed` reached it on 3 of 15 runs, and primary `random_fixed` reached it on 3 of 15. Each cap uses the same five seeds, so 15 is three caps times five seeds, not 15 independent replicates. The static-batch ablation adds one more Branin Sobol hit, seed 4 at cap 4, which makes 4 of 20 only if that ablation is mixed into the primary denominator. It is not part of the primary comparison. All 15 primary Hartmann-3 campaigns of all three policies reached `2.5`. The final objectives still differ, so that easy target does not strongly separate the methods. With five seeds this is a description of the observed sample, not a significance claim.

`bo_async` found the finite-pool maximum on 14 of 15 Branin runs and on all 15 Hartmann-3 runs. The exception is retained: Branin seed 3 at cap 4 finished at `-0.434402`, while that pool's maximum is `-0.412866` (regret `0.021536`). The same seed at caps 1 and 2 did find `-0.412866`. The median regret is still 0 because four of the five cap-4 regrets are 0. That one seed is why the cap-4 median best (`-0.427581`) is worse than the cap-1 and cap-2 median (`-0.412866`).

At cap 4, dynamic slot refill has a shorter logical makespan than a static batch of the same Sobol designs. Branin Sobol medians are about 45.99 s dynamic versus 64.93 s static. Hartmann-3 Sobol medians are about 49.56 s dynamic versus 67.40 s static. Occupancy is higher for the dynamic runs. Synchronous qLogNEI batches (`bo_sync`, dynamic driver, cap 4) have longer makespans than asynchronous qLogNEI at the same cap, roughly 63–69 s versus 45–50 s on Branin. On Branin seed 3, the synchronous batch found the pool maximum and the asynchronous cap-4 run did not. Quality and idle time are separate outcomes.

## Demo preset

`demo` is not the table above. It uses Branin, seed 0, pool 64, budget 10, warmup 4, and cap 2. At that short budget, `sobol_fixed`, `random_fixed`, and `bo_async` all stopped at `-3.545194`. `bo_sync` reached `-2.205235`. None reached the target `-1.0`. The pool maximum in that small table is `-0.697164`. The local sleep demo completed out of order (`issued` indexes `[1, 2, 3, 0]`) and is labeled `local_sleep_demo`, not a cluster time.

## Claim table

| Claim | Status |
| --- | --- |
| Finite-pool ask/tell, restart, lock, budget, and qLogNEI selection on synthetic benchmarks | Exercised in unit tests and in `synthetic_full_v1` |
| Preliminary metrics parser and result contract | Parser and rejection tests only. The sample was not relabeled |
| openEMS stage order with injected commands | Stub executor tests. No real solver |
| Discrete-event schedule and the local sleep demo | Simulated or local sleeps |
| Real cluster execution | Not run |
| Physical objective, bounds, materials, and convergence | Not approved and not validated |

## Still required

| Question | Owner | Evidence that would close it |
| --- | --- | --- |
| Approved names, units, and bounds for each search variable | Nick | A domain block with `approved: true` and a non-empty variable list |
| Confirmation that the objective is maximize `mean_field_enhancement`, with `field_cv` retained and not thresholded | Nick | The same approved campaign config |
| Container image, bind mounts, and whether the image contains Python | Atharva | An environment profile that has been executed on a compute node |
| Convergence and reference/silicon pair checks beyond `compare_slot.m` | Atharva | A checked result that can honestly be marked `OPENEMS_VALIDATED` |
| Queue launch and `SLURM_CPUS_PER_TASK` from a real allocation | Chenchen | One allocation log and the execution records it produced |
| Whether a separate C++/OpenMP/CUDA study is still required | Instructor and the team | A written decision. This Python controller is not that study |

## How to recompute

From a copy of `analysis/adaptive/synthetic_full_v1`, or from the copy inside the audit bundle:

```bash
PYTHONPATH=scripts .venv/bin/python scripts/adaptive_search.py report PATH/TO/synthetic_full_v1
```

The report reads `events.jsonl` and `pool.json`. It does not trust `report/summary.json`. While it recomputes finite-pool maxima it uses float64, then restores the previous default dtype. A fresh run of the command above matched `per_seed.csv` and `aggregate.csv` from the benchmark process.

The audit bundle is `audit/adaptive-search-bundle/`. Its digest is the separate file `audit/adaptive-search-bundle.sha256`, computed with `COPYFILE_DISABLE=1 tar -C audit --format ustar -cf - adaptive-search-bundle | shasum -a 256`. The digest file is not inside the bundle. That bundle and digest are the v1 review artifact and were not rewritten.

## Repair pass

The independent review's F1–F7 findings were fixed without rerunning a physical solver and without retuning the study. `synthetic_full_v1` was not overwritten. A fresh five-seed suite was written to `analysis/adaptive/synthetic_full_v2`. Its report was recomputed from a copy at `analysis/adaptive/synthetic_full_v2_reported/report`. The raw v2 directory has no `report/` directory.

| Check | Exit | Result |
| --- | --- | --- |
| `PYTHONPATH=scripts .venv/bin/python -m unittest discover -s tests` | 0 | 36 tests |
| `.venv/bin/ruff check scripts tests` | 0 | No findings |
| `.venv/bin/pyright` | 1 | Still only the 9 pre-existing `scripts/prepare_slot.py` errors |
| Isolated `scripts/verify_workflow.py` | 0 | Ran in a separate source copy. Ended `verified`. The project tree and `synthetic_full_v1` were not the verifier's working directory |
| `run_study` of `configs/adaptive/synthetic_demo.json` into `analysis/adaptive/synthetic_full_v2` | 0 | 110 campaigns, 128.751 seconds of host time for the study process. No real solver |

The v2 study used the same config, targets, Monte Carlo count, pool size, budget, and seeds. All 110 campaigns finished `complete`, with 3520 issued, 3520 terminal, and 3520 accepted results. There were no failures, ineligible rows, pending reservations, or Sobol fallbacks. A read-only replay of `synthetic_full_v1` reproduced `aggregate.csv` and the previous objective, regret, makespan, and target columns. It did not modify that directory. v1 campaigns remain tied to algorithm digest `9c48af193e813bbc86958d24e8cbbcafac658d89642f39ee15c0d328cc2c78e7`. v2 campaigns use `f979b8e3568c2f643e94fe51ce09c5ed73b01cbf663fe0bee71cab8aceb0f3b8`. `ask` and `tell` still refuse a digest mismatch; only the report path can read the older journals.

Final accepted objectives and primary target hits match v1 on all 110 campaigns. Primary Branin hits remain BO 15/15, Sobol 3/15, and random 3/15. All 15 primary Hartmann-3 campaigns of each policy still reach 2.5. The Branin seed-3 cap-4 asynchronous run is still the exception: best `-0.434402`, pool maximum `-0.412866`, regret `0.021536`. Ten asynchronous BO campaigns diverged at a late issued index. Those late swaps did not change the final best. They did change some logical makespans because the replacement candidates have different declared durations. The Branin asynchronous medians at caps 2 and 4 are 89.51 s and 49.40 s in v2, compared with 86.23 s and 48.66 s in v1. The Hartmann-3 asynchronous cap-4 median is 47.19 s in v2 and 47.43 s in v1. Sobol and random sequences did not change. Dynamic Sobol at cap 4 remains shorter than static Sobol: Branin 45.99 s versus 64.93 s, Hartmann-3 49.56 s versus 67.40 s.

The earlier note that those ten swaps are explained by restoring float64 is not established. v2 also removed the per-decision `torch.manual_seed` call. Baseline pruning draws an unseeded sampler, so the v2 journals are a valid numerical record of an uncontrolled random-number stream. They are not a selection history that a later process is expected to repeat. The seeded v3 suite below returns to the v1 candidate sequences on those ten campaigns.

The openEMS bridge was tested only by injection. `ask`, stubbed stages, `tell_envelope`, `tell`, `status`, and the next `ask` run in a unit test. No container was started, no `openEMS` binary was called, and validated acceptance stays disabled without an injected synthetic evidence checker. Nick still has to approve the domain and objective. Atharva still has to confirm the image, binds, and convergence evidence. Chenchen still has to provide a real allocation. The instructor still has not confirmed a separate C++/OpenMP/CUDA study.

| Finding | Resolution |
| --- | --- |
| F1 | Manual and openEMS routes both require approved physical metadata. A nonempty evidence string is not validation. Production leaves the evidence validator unset. |
| F2 | A matched preliminary result consumes the attempt and stores a null objective. The injected bridge preserves the request identity. Unrelated classes stay pending. |
| F3 | A nonzero exit cannot pair with `completed_unchecked`. `TimeoutExpired` and `OSError` stop later stages. The outer wait is the runner deadline plus 5 seconds. |
| F4 | Container commands use `container_python` and `container_octave` and the longest matching bind. `/lab/work-other` is not mapped as `/lab/work`. Real execution stays off. |
| F5 | Reports separate issued, terminal, accepted, failed or ineligible, and pending counts. Partial and missing campaigns are excluded from ordinary aggregates. Historical journals are replayed without repairing snapshots or requiring the current source digest. |
| F6 | Actual first-hit time is separate from dispatched-prefix readiness. Prefix curves stop at the first missing index. Primary Branin hits are 15/15, 3/15, and 3/15. |
| F7 | Hartmann and qLogNEI pin float64 and restore the ambient dtype. NaN and +infinity raise `ModelFitError`. Negative infinity is a valid log-utility and does not beat a finite score. |

The repair bundle is `audit/adaptive-search-bundle-v2/`. Its digest is the separate file `audit/adaptive-search-bundle-v2.sha256`.

## Seeded decisions

The review's R1–R5 findings were fixed without a physical solver and without retuning targets or the study config. `synthetic_full_v1`, `synthetic_full_v2`, and both earlier audit bundles were left in place. A new five-seed suite was written to `analysis/adaptive/synthetic_full_v3`. Its report was recomputed from a copy at `analysis/adaptive/synthetic_full_v3_reported/report`. The raw v3 directory has no `report/` directory.

Each qLogNEI decision now uses `campaign_seed + 10000 + issued_count` inside a scoped PyTorch random-number context before fitting, retries, baseline pruning, and the Sobol sampler. The caller's random state and default dtype are restored on success and on error. The seed is not set once at study startup. New seeded choices were not forced to equal the uncontrolled v2 histories.

| Check | Exit | Result |
| --- | --- | --- |
| `PYTHONPATH=scripts .venv/bin/python -m unittest discover -s tests` | 0 | 43 tests. Includes fresh-process replays of `branin-s2-bo_async-dynamic-c4` and `hartmann3-s0-bo_async-dynamic-c4` under different ambient seeds and dtypes, plus a Branin resume after 16 issued requests in a new process |
| `.venv/bin/ruff check scripts tests` | 0 | No findings |
| `.venv/bin/pyright` | 1 | Still only the 9 pre-existing `scripts/prepare_slot.py` errors. That file was not edited and was not excluded |
| Isolated `scripts/verify_workflow.py` | 0 | Ran from a separate source copy. Last line `verified` |
| `run_study` into `analysis/adaptive/synthetic_full_v3` | 0 | 110 campaigns. Host time of the study process `159.501` seconds. No real solver |

Read-only reports of v1 and v2 were written to external directories. The v1 tree hash was `b26a3ec90b82b785d6ae301be811df93df35de6808f75465d6b92fd5f679c56c` before and after. v3 campaigns use algorithm digest `b89b5f86640ebbed1c1a5b4e9438e2da6d711e51f422813aea61a53d17af0ec8`. `ask` and `tell` still refuse a digest mismatch. Baseline `configs/slot_baseline.json` remains sha256 `792ff2b536958e2fab2c5a0d17a0bead9842e7ed7117313a3e539ef1dbe8ecc4`. `examples/baseline_metrics_v1.json` remains sha256 `db375191da43bed7a340f27b126635d356dd295c9af6019d512580ee8e72e299`.

All 110 v3 campaigns finished `complete`, with 3520 issued, 3520 terminal, and 3520 accepted results. Coverage is `complete` and `excluded.csv` is empty. Candidate sequences match v1 on all 110 campaigns. They differ from v2 on the same ten asynchronous campaigns, at the same issued indexes. v3 selects the v1 candidate at each of those indexes: Branin seed 0 cap 2 index 24 `c0188`, seed 0 cap 4 index 30 `c0913`, seed 2 cap 2 index 16 `c0425`, seed 2 cap 4 index 15 `c0727`, seed 3 cap 2 index 24 `c0359`, seed 4 cap 1 index 14 `c0644`, seed 4 cap 2 index 12 `c0837`, Hartmann-3 seed 0 cap 4 index 13 `c0711`, seed 1 cap 2 index 15 `c0555`, and seed 2 cap 4 index 11 `c0990`. Sobol, random, and synchronous BO sequences are unchanged across v1, v2, and v3.

Primary Branin hits remain BO 15/15, Sobol 3/15, and random 3/15. All 15 primary Hartmann-3 campaigns of each policy reach 2.5. Five seeds at three caps are not 15 independent replicates. The Branin seed-3 cap-4 asynchronous exception remains: best `-0.4344022223818431`, pool maximum `-0.41286575771625955`, regret `0.021536464665583566`. v3 logical-makespan medians for asynchronous BO match the v1 sample rather than the uncontrolled v2 sample: Branin cap 2 `86.23227135059057`, Branin cap 4 `48.65795671859924`, Hartmann-3 cap 4 `47.43151468261885`. These are simulator-logical seconds, not cluster time. Dynamic Sobol at cap 4 remains `45.99351301571348` on Branin and `49.559852751895505` on Hartmann-3.

The report now also writes best-versus-logical-time plots, `best_time_{problem}_c{cap}.png`, from completed observations only.

| Finding | Resolution |
| --- | --- |
| R1 | One recorded seed covers fit, retries, pruning, and acquisition. Caller RNG and dtype are restored. Fresh processes and a mid-campaign resume agree. v2 is kept as an uncontrolled-RNG record. |
| R2 | `evaluate_request` binds the frozen request. A stage from another campaign or gap is rejected and does not release that other reservation. |
| R3 | Runner timeout, outer timeout, launch `OSError`, contradictory exit, and compare timeout stop later stages and keep their text. An ordinary nonzero solver exit still runs silicon and skips extraction. The executor collects only its own child session. Host paths are resolved once. |
| R4 | `write_report` checks manifest, expected factors, campaign config, pool, and resource identity. Duplicate terminal events are invalid. Missing timestamps do not crash and do not invent a makespan. Ordinary plots use the eligible cohort. |
| R5 | Prefix readiness uses the contiguous issued prefix. A lone later hit can be the actual first hit while the prefix stays unknown. Elapsed-time curves are exported separately from completion order. |

The seeded bundle is `audit/adaptive-search-bundle-v3/`. Its digest is the separate file `audit/adaptive-search-bundle-v3.sha256`. The v1 digest `efd8548ddf865627f6608c4301936fd914939220344b1a7f9b2c5a6f332c35d3` and the v2 digest `6e099121fc862a894e204e9a4c410929daf11ae24296fbf7359efc9f170304ed` still refer to the earlier bundles.

## Execution-interface patch

The synthetic search core, including the scoped decision seed and the recorded v3 scores, was left unchanged. This patch covers three interface gaps found after that review. No 110-campaign suite was rerun. Old campaign provenance digests were not rewritten.

| Check | Exit | Result |
| --- | --- | --- |
| `PYTHONPATH=scripts .venv/bin/python -m unittest discover -s tests` | 0 | 46 tests, including the baseline/resource, process-group, and elapsed-curve regressions |
| `.venv/bin/ruff check scripts tests` | 0 | No findings |
| `.venv/bin/pyright` | 1 | Still only the 9 pre-existing `scripts/prepare_slot.py` errors |
| Isolated `scripts/verify_workflow.py` | 0 | Separate source copy. Last line `verified` |
| Read-only `write_report` of v1, v2, and raw v3 | 0 | New report `analysis/adaptive/synthetic_full_v3_interface_report`. Objective, regret, makespan, and target columns match the stored v3 report. v1, v2, and raw v3 trees were not rewritten |

| Finding | Resolution |
| --- | --- |
| Remaining 1 | `evaluate_request` checks the campaign digest, the baseline SHA-256, and the frozen thread and timeout values before creating a stage directory. A byte-identical baseline may move. Changed material, frequency, mesh, threads, or timeout is refused and the reservation stays pending. No timeout override is allowed. |
| Remaining 2 | The executor records the session id at launch. Timeout collection SIGTERMs that session, then SIGKILLs any member that is still alive, including after the leader has exited. The caller's process group is not signaled. |
| Remaining 3 | Elapsed-time x and y come from the same known-clock helper and have equal length. An unknown-time acceptance stays off that curve and is not drawn at time zero. Completion order remains a separate series. |

The patch bundle is `audit/adaptive-search-bundle-v4/`. Its digest is the separate file `audit/adaptive-search-bundle-v4.sha256`. The three earlier bundle digests remain the digests of those earlier archives.

## Repository cleanup

The sections above are past evidence. They describe the checks that were run when the search package lived under `scripts/adaptive/` and when the fake workflow still contained an HFSS path. This cleanup did not rerun the 110-campaign study, did not rewrite those journals, and did not create another audit bundle.

The package now lives only in `optimization/adaptive/`. The six selection modules and `algorithm_source_digest()` are unchanged: `b89b5f86640ebbed1c1a5b4e9438e2da6d711e51f422813aea61a53d17af0ec8`. HFSS execution was removed. `--mode hfss`, `--hfss-module`, and `--config` are rejected before a run directory or a scheduler call. Slurm remains the Euler fake smoke and fixed-width concurrency tool.

| Check | Exit | Result |
| --- | --- | --- |
| Clean editable install, then `python -m unittest discover -s tests` | 0 | 47 tests. `adaptive.__file__` is that copy's `optimization/adaptive/__init__.py` |
| `.venv/bin/ruff check optimization scripts tests` | 0 | No findings |
| `.venv/bin/pyright` | 1 | The same 9 errors in `scripts/prepare_slot.py`. That file was not edited |
| `scripts/adaptive_search.py --help`, `demo`, and `scripts/run_one.py 0.5` | 0 | No `PYTHONPATH` |
| `openems-plan` | 0 | The requested work directory was not created |
| `openems-execute` | 2 | Real execution stays disabled |
| Isolated `scripts/verify_workflow.py` | 0 | Last line `verified` |
| Heterogeneous replay of `branin-s2-bo_async-dynamic-c4`, `hartmann3-s0-bo_async-dynamic-c4`, and a Branin resume after 16 issued requests | 0 | All 32 candidate ids match the saved v3 journals |
| Read-only `write_report` of v1, v2, and v3 | 0 | 110 rows. v3 objective, regret, makespan, and target columns match. Study trees were not rewritten |

HFSS-only checks removed from `verify_workflow.py`: template-adapter execution, invalid adapter output, numpy magnitudes accepted as HFSS, an adapter crash recorded inside an HFSS run, `prepare_run` accepting HFSS, a fake-versus-HFSS chart group, a failed HFSS smoke that still submitted, and private-work adapter rows. Rejection of the removed mode and flags replaced those cases.

The preimage and replay log are in `analysis/cleanup-2026-11-22/`. `audit/` was unstaged and ignored. Its local files and the four bundle digests were not rewritten. This note is the implementer's record, not an independent review.

## C1: empty removed-module flag

Independent review found that `--hfss-module` with an explicit empty value was treated as an omitted flag. `scripts/sweep_cli.py` and `scripts/prepare_run.py` now register that option with `argparse.SUPPRESS`. Any present value, including `""`, `--hfss-module=`, and a repeated flag whose last value is empty, is rejected before a run directory or a scheduler call. A valid FAKE command that omits the flag is unchanged. `slurm/submit_sweep.sh` was not edited.

| Check | Exit | Result |
| --- | --- | --- |
| `env -u PYTHONPATH .venv/bin/python -m unittest tests.test_removed_hfss_module` | 0 | Empty, equals-form, nonempty, and repeated-empty flags create no run and no sbatch log. A FAKE dry-run and `prepare_run` without the flag still succeed |
| `env -u PYTHONPATH .venv/bin/python -m unittest discover -s tests` | 0 | 48 tests, 33.414 seconds |
| `.venv/bin/ruff check optimization scripts tests` | 0 | No findings |
| `.venv/bin/pyright` | 1 | The same 9 errors in `scripts/prepare_slot.py`. That file was not edited |
| Isolated `scripts/verify_workflow.py` in `/tmp/rydberg-c1-src` | 0 | Last line `verified`. Includes the empty-flag rejections and a valid FAKE dry-run |

The reviewed dry-run `scripts/sweep.py smoke --mode fake --partition instruction --time 00:30:00 --mem 2G --hfss-module= --dry-run` now exits 1 and does not create its `--runs-root`. No 110-campaign study or audit bundle was created. This note is the implementer's record, not an independent review.

## Scheduler integration

The cleanup paragraph above is pre-integration evidence. `contract.py` and `state.py` changed so a preliminary campaign can opt in and so stage timeouts can be stored. `algorithm_source_digest()` therefore differs from `b89b5f86640ebbed1c1a5b4e9438e2da6d711e51f422813aea61a53d17af0ec8`. `results/README.md` still records that older digest. `bo.py` was not redesigned. An old campaign opened with this source raises `source-version mismatch` and tells the caller to resume with the recorded source version. The v1–v4 audit bundles, historical journals, sample metrics, and scheduler evidence trees were not rewritten. `docs/INTEGRATION.md` describes the joined loop. This note is the implementer's record, not an independent review.
