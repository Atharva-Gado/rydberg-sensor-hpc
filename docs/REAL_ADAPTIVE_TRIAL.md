# Bounded Mac openEMS adaptive trial

This trial asks one local Docker evaluator to score a provisional one-dimensional rail width, update the Gaussian process, and let qLogNEI choose the next width. It is not Nick's domain and it is not a physically validated design. Every score stays `OPENEMS_PRELIMINARY` with `physically_validated` false.

The earlier 2.0 mm sensor smoke used a 30000 timestep cap and is not loaded into this model. This trial freezes a separate baseline at 60000 timesteps. One earlier silicon evaluation took on the order of an hour. A full round of up to six evaluations can take several hours. The eight-hour limit stops new work; it does not promise that six scores will finish.

Run these commands from the repository root. Replace `RUN_ID` with one new directory name and keep that same name for status, resume, cancel, and report.

```bash
cd /Users/liyunchen/Desktop/rydberg-sensor-hpc
.venv/bin/python scripts/adaptive_search.py integration-doctor --backend docker
.venv/bin/python scripts/adaptive_search.py integration-run \
  --backend docker \
  --config configs/adaptive/mac_real_trial.json \
  --out runs/adaptive-docker/RUN_ID \
  --max-wall-seconds 28800 \
  --max-failed-evaluations 2 \
  --dry-run
.venv/bin/python scripts/adaptive_search.py integration-run \
  --backend docker \
  --config configs/adaptive/mac_real_trial.json \
  --out runs/adaptive-docker/RUN_ID \
  --max-wall-seconds 28800 \
  --max-failed-evaluations 2
.venv/bin/python scripts/adaptive_search.py integration-status \
  --campaign runs/adaptive-docker/RUN_ID/campaign \
  --execution runs/adaptive-docker/RUN_ID/execution
.venv/bin/python scripts/adaptive_search.py integration-resume \
  --backend docker \
  --campaign runs/adaptive-docker/RUN_ID/campaign \
  --execution runs/adaptive-docker/RUN_ID/execution
.venv/bin/python scripts/adaptive_search.py integration-cancel \
  --backend docker \
  --campaign runs/adaptive-docker/RUN_ID/campaign \
  --execution runs/adaptive-docker/RUN_ID/execution
.venv/bin/python scripts/adaptive_search.py integration-report \
  --campaign runs/adaptive-docker/RUN_ID/campaign \
  --execution runs/adaptive-docker/RUN_ID/execution \
  --out report/adaptive-trial/RUN_ID
```

`--max-wall-seconds` and `--max-failed-evaluations` are stored when the execution is created. Resume keeps the original start time and the original failure count. Passing a larger limit on resume is refused. Downtime counts toward the wall limit. Two terminated unqualified evaluations stop new dispatch. A container that is still awaiting logs, or a daemon whose state is unknown, is not counted as one of those failures.

The range is rail width 2.0 to 2.2 mm with step 0.025. Gap, height, and slot length stay at the baseline values. Workers stay at 1, with 2 threads and 4g for that one container. The image pin is the reviewed linux/arm64 openEMS image. This command does not submit work to Euler or CHTC.

`approved` in `configs/adaptive/mac_real_trial.json` authorizes only this provisional run. `configs/adaptive/mac_preliminary_draft.json` remains unapproved.

Local evidence that was produced in the temporary integration worktree was copied byte-for-byte into the matching `runs/` paths in this checkout. Those files still contain the absolute paths they recorded at the time. This note does not rewrite them.
