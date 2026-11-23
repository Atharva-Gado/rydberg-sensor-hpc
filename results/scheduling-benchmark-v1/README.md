# Retained scheduling experiment evidence

This directory contains the original records from three completed real openEMS
campaigns on `yu-lab-gpu1`, plus the separate two-case pilot and software test log.
Each measured campaign evaluates the same ordered four-case workload. All 12
measured evaluations completed with both solver stopping checks passing, without
retries or campaign restarts. Pilot timings are excluded from the comparison.

- `serial/`, `batch/`, `dynamic/`: queue state, input snapshots, attempt records,
  events, results, CPU accounting, evaluator and solver logs, and feedback.
- `benchmark-status.json`: commands, sequential strategy order, wall-clock
  timestamps, exit codes, and host load before/after each campaign.
- `provenance.json`: hardware and source hashes recorded at experiment start.
- `pilot/`: the successful sizing pilot, outside the measured workloads.
- `verification/unittest.log`: all 16 final software tests passed on Linux.
- `verification/runtime-packages.txt`: checksums of the extracted runtime packages.
- `SHA256SUMS`: checksums of the retained evidence files, excluding itself.

Large HDF5 fields and generated solver XML remain on the server under
`~/Project/EMA759/runs/scheduling-benchmark-v1`; they are not duplicated here.
Absolute paths inside original JSON records refer to that server. These copies
support analysis; campaign resume must use the original server directories.
No credentials or installed runtime binaries are included.

The [report](../../report/scheduling-benchmark-v1/report.md) records the measured
speedups and limitations. The strict 0.01% objective-consistency check failed
for one fixed-batch case (maximum difference 0.0169%). The reporting override
preserves this failed check and the final timestep differences. Dynamic results
match their serial counterparts at the stored precision. None of these
coarse-grid results establish physical-model validity.

`provenance.json` preserves the reporting source version present when the
experiment started. The final report generator was subsequently extended to
expose the observed objective drift and dispatch gaps; its actual SHA-256 is
stored in `report/scheduling-benchmark-v1/comparison.json`. The evaluator and
solver pipeline hashes are identical across all three measured campaigns.
