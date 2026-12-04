# Extended scheduling experiment evidence

Reporting scope: the main scheduling comparison uses six slots and eight
threads per task. Alternative-allocation measurements and figures are presented
separately as a supplementary test, outside the main scheduling conclusions.

The formal study contains 26 uninterrupted, sequential campaigns on `yu-lab-gpu1`,
with 12 evaluations each: **312 successful evaluations and 624 successful solves**.
Every evaluation independently ran reference and silicon solves; no result cache
was reused. The pool contains 48 distinct physical cores across two CPU sockets.
All geometry and mesh settings remain coarse and are not physically validated.

## Contents

- `study/plan.json`: frozen inputs, seed, CPU pool, trial order, repetitions and caps.
- `study/study-status.json`: executed commands, timestamps, exit codes and host loads.
- `study/<trial>/`: state, summary, events, results, feedback and slot timeline.
- `study/<trial>/raw-records.tar.gz`: original input snapshots, attempt records,
  evaluator output, objective/stop metadata and solver logs. Relative archive
  paths begin with `inputs/` or `cases/`.
- `verification/provenance.json`: hardware and source hashes at experiment start.
- `verification/package-sha256.txt`: installed native runtime package checksums.
- `verification/tests.log`, `study-tests.log`: pre-study software verification.
- `verification/final-tests.log`: all 26 tests passed after the final maintenance fix.
- `verification/final-audit.json`: complete input, raw-objective and stopping-check audit.
- `verification/executed-run_scheduling_study.py`: verbatim driver used for measurements.
- `SHA256SUMS`: checksums for all retained files except the checksum file itself.

Large field arrays and solver XML remain on the server in
`~/Project/EMA759/runs/scheduling-v2-study` and the pilot directories. Original
absolute paths inside JSON refer to that server. These local copies support
analysis; recovery of a campaign uses its original server directory.

## Pilot screening, excluded from measured comparisons

| Directory | Purpose | Outcome |
|---|---|---|
| `scheduling-v2-pilot` | Initial six geometries, 4 threads | 6 completed; 62–411 s each |
| `scheduling-v2-pilot-t1` | Initial geometries, 1 thread | All six intentionally interrupted after about 99 s; logs showed slower solves |
| `scheduling-v2-pilot-fast-t4` | Smaller/coarser workload, 4 threads | 6 completed; 22–147 s each |
| `scheduling-v2-pilot-fast-t2` | Smaller/coarser workload, 2 threads | 4 completed; 2 hit the 180 s silicon-solver cap |
| `scheduling-v2-pilot-fast-t8` | Selected sizing pilot, 8 threads | 6 completed; 29–129 s each |

Failed and interrupted pilot records are retained and are not counted as
successful formal evaluations. The six handpicked geometries and exact task
orders are documented in [the protocol](../../docs/scheduling-study-v2.md).

## Provenance and limitations

The controller, evaluator, simulation pipeline, runtime manifest and CPU pool
were identical across all 26 formal campaigns. Only the planned resource study
changes threads and slots. The exact study driver is archived and its hash
matches `study-status.json`. After measurement completion, the maintained driver
was corrected so that resuming an already-completed study preserves its original
completion timestamp. This maintenance did not change any measured campaign.
The final report generator records its own source hash in `comparison.json`.

Every formal solve passed the requested energy stopping check. The strict
0.01% objective-consistency check nevertheless **failed**, with a maximum
relative difference of 0.1214%. The explicit reporting override preserves this
failed check and does not assert numerical equivalence or physical accuracy.
Repeated-task runtimes also varied; for example, one matched task took 194 s
and 121 s despite having fewer solver steps in the slower run. CPU frequency
and background contention were not independently controlled. Two repetitions
support descriptive comparisons, not tight confidence intervals or universal
scheduling-optimality claims.

See the [full report](../../report/scheduling-benchmark-v2/report.md) for means,
standard deviations, paired comparisons, task-level stopping counts and figures.
Software-test fixtures are synthetic correctness tests; none of their timings
are included in these real openEMS measurements. No credentials or installed
runtime binaries are included in this archive.
