# Original mesh spacing experiment evidence

Reporting scope: the main scheduling comparison uses six slots and eight
threads per task. Alternative-allocation measurements and figures are presented
separately as a supplementary test, outside the main scheduling conclusions.

All 13 single-run campaigns completed without failed or interrupted evaluations:
156 evaluations and 312 reference/silicon solves, over approximately 20 hours
3 minutes. Each configuration ran once on the same 48-physical-core CPU pool.
Global and slot mesh spacings are 0.125 mm and 0.0625 mm. The six v2 geometries,
task sequences and all other simulation inputs are retained.

## Retained records

- `study/plan.json` embeds frozen inputs, resources, timeouts and campaign order.
- `study/study-status.json` records executed commands, timestamps, exit codes and host loads.
- Each campaign directory contains state, summaries, results and time-slot records.
- Each `raw-records.tar.gz` contains input snapshots, evaluator results, attempt
  metadata and solver logs. Large field arrays, XML and MAT files remain in the
  original server directory `~/Project/EMA759/runs/scheduling-v3-study`.
- `verification/provenance.json` records initial execution-source hashes, CPU
  topology, host resources and the experiment scope.
- `verification/executed-run_scheduling_study.py` is the exact executed driver;
  its hash matches the recorded study runner hash.
- `verification/final-audit.json` records successful raw-input, objective-record
  and stopping-check validation and the failed objective-consistency check.
- `verification/reporting-tests.log` records six passing tests for single-run
  reporting, raw-record auditing and automatic finalization behavior.
- Archived reporting sources and runtime package hashes preserve provenance.
- `SHA256SUMS` covers every retained file except the checksum file itself.

## Interpretation

All evaluations passed their configured solver stopping checks, but strict
objective consistency **failed**: maximum relative difference 0.01735% versus
the unchanged 0.01% threshold. The reporting override retains that failure and
permits timing analysis only. Comparison references are the first observed
objective for each case ID; equality with coarse-grid objectives is not required.

These are individual campaign observations, without repeated-run averages or
error bars. CPU affinity did not reserve the server against other users, and
solver timing can vary with contention, frequency and stopping steps. Restored
baseline mesh spacing does not establish mesh convergence or physical accuracy.
Task-level duplicates preserve the original twelve-task workload; they are not
two repetitions of each scheduling configuration.

See the [report and English figures](../../report/scheduling-benchmark-v3/report.md)
and [experiment protocol](../../docs/scheduling-study-v3.md). The report was
regenerated locally from the compact archives and checked against the server's
measurement values before adding plots. Later reporting edits present the
alternative-allocation run as a supplementary test outside the main conclusions, retaining all raw
measurements and the original numerical audit. No additional simulations were run.
