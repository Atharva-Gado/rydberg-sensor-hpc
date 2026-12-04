# Local single-task validation

The Linux deployment runs the existing paired reference/silicon evaluator without
Slurm. It preserves the original geometry, mesh, excitation, sensing plane, and
stopping criteria. The default execution mode remains Slurm; direct execution
requires the explicit `--execution-mode local` option.

## Verified result on November 22 2026

The baseline passed after correcting the native Octave extension search path and
reprocessing the saved fields. All five field metrics exactly match the committed
Gado baseline at the precision stored in JSON.

| Measurement | Observed result |
|---|---:|
| Solver threads per simulation | 8 |
| Mean field enhancement | 3.8667627115443817 |
| Reference solver time | 321.637 s |
| Silicon solver time | 1626.016 s |
| Active evaluation time including recovered postprocessing | 1952.356 s (32.54 min) |
| GNU time maximum RSS | 325632 KiB (318 MiB) |
| Reference final step / energy | 3417 / -54.63 dB |
| Silicon final step / energy | 18717 / -50.43 dB |
| Required energy threshold | -50 dB |
| Relative objective difference from committed baseline | 0 |

The run directory is `runs/single-task-20261123T013455Z` (UTC timestamp).
The first postprocessing invocation failed because the extracted package's
architecture-specific `h5readatt_octave.oct` directory was missing from the search
path. Both expensive solver runs had already completed successfully. The path
was fixed, both solver logs were rechecked, and postprocessing completed in
0.924 seconds using the existing HDF5 files. No field values or solver settings
were modified. The active-time figure excludes the intervening diagnosis and
repair time; it is not uninterrupted end-to-end turnaround time.

The original failed result remains intact. The final result is in
`reprocessed/result.json`, and the final validation is in
`validation.recovered.json`. Local copies of the [validation evidence](../results/local-validation-20261122/validation.recovered.json)
and [recovered result](../results/local-validation-20261122/reprocessed/result.json)
are included with the solver logs and resource reports.

The 20-timestep negative test correctly returned a null objective. HDF5 reading
was also tested explicitly after the fix, and it is now checked during the smoke
phase before future full baseline runs. Five CPU-resource validation tests pass.

## Environment

- Project directory on the validation server: `~/Project/EMA759`.
- Host: Ubuntu 24.04, x86_64, dual Intel Xeon Platinum 8260.
- Runtime: Ubuntu 22.04 openEMS 0.0.35, CSXCAD 0.6.2, and Octave 6.4.0
  packages, extracted into the project's `environment/ubuntu22` directory.
- The wrappers invoke the matching dynamic loader and libraries directly.
  The actual solver runs natively, without PRoot, Docker, or Apptainer.
- Python uses the host Python 3.12. No host packages or security settings are
  changed. The GPU is not used.

On x86_64 Ubuntu/Debian hosts with `curl`, `apt-get`, `dpkg-deb`, and Python 3:

```bash
bash scripts/setup_native_environment.sh
```

The installer downloads packages into a private APT state/cache and extracts them;
it does not install them into the host package database. Downloaded package hashes
are saved in `environment/package-sha256.txt`. The validation deployment also
records source checksums and runtime information in `environment/provenance.json`.
The native Octave wrapper supplies package paths through `OPENEMS_OCTAVE_PATH`;
the existing container continues to use the standard `pkg load` mechanism.

## Repeat validation

```bash
cd ~/Project/EMA759
bash scripts/local_env.sh python3 scripts/validate_single_task.py --threads 8
```

Each invocation creates a fresh `runs/single-task-<UTC timestamp>` directory. It:

1. Runs a 20-timestep negative smoke test. The solver must launch successfully,
   but the evaluator must reject its incomplete result with a null objective.
   It then reads the smoke HDF5 output to exercise the compiled reader.
2. Runs the full reference and silicon baseline with the same numerical and
   physical parameters as `configs/slot_baseline.json`, except for the explicit
   thread-count override. The repository baseline file is left unchanged.
3. Checks both solver stopping conditions and compares mean field enhancement
   against `examples/evaluator_baseline_result.json`, with relative tolerance
   `1e-4` (0.01%).

Artifacts include `validation.json`, the exact input JSONs, per-case `result.json`,
solver logs, field HDF5 files, and GNU time resource reports. GNU time's maximum
RSS is the reported peak for a process in the measured command tree, not the sum
of simultaneously resident processes.

To evaluate an individual input directly, choose a new output directory:

```bash
bash scripts/local_env.sh python3 scripts/evaluate_slot.py \
    configs/slot_baseline.json runs/my-baseline --execution-mode local \
    --reference-timeout 1800 --silicon-timeout 7200
```

This direct command uses the input file's thread count (2 for the committed
baseline). Thread counts are checked against CPU affinity. Local mode cannot be
used inside a Slurm allocation to bypass its resource limits.
The extended wall-clock timeouts accommodate this host's slower two-thread
execution; they do not change the mesh, timestep budget, or energy-decay criterion.

For a recorded failure specifically in postprocessing, preserve the original
directory and recover into a fresh output directory:

```bash
bash scripts/local_env.sh python3 scripts/reprocess_slot.py \
    runs/my-baseline runs/my-baseline-reprocessed
```

Recovery rechecks both solver outputs and stores the original result's SHA-256
and timing provenance. It does not rerun the solver or overwrite the original.

## Scope

Matching the committed baseline verifies this deployment and the single-task
workflow. It does not establish mesh convergence, boundary-distance sensitivity,
time-window sensitivity, or physical-model validity. Results therefore retain
`completed_preliminary` and `optimization_ready: false`.

The validation's 8-thread runtime cannot be used as a scheduling speedup against
Gado's 2-thread result on different hardware. Scheduling experiments must control
the cases, solver settings, per-task threads, resource budget, and execution host.
