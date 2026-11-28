# Extended scheduling study

Current reporting scope: the main scheduling comparison and conclusions use
six slots with eight threads per task. Alternative-allocation measurements and
figures are shown separately as a supplementary test, outside the main
conclusions. The frozen execution plan and raw archive remain unchanged.

Only one shuffled permutation was tested, with seed 759, and it was reused on
both meshes. Coarse repetitions repeat the same permutation; they do not sample
additional random task orders. Conclusions about the shuffled case apply only
to that specific permutation.

This experiment extends the original four-evaluation demonstration with genuine
static partitioning, more geometries, reordered workloads, repeated campaigns,
and a fixed-budget concurrency/thread tradeoff. It uses real CPU openEMS solves.
It is not a CHTC/Slurm scheduling experiment or a GPU-kernel optimization.

User constraint: continue using coarse geometry and coarse meshes. Switching to
a fine model or fine-mesh benchmark requires the user's explicit approval.

## Policies

- **Static block:** split the ordered inputs into nearly equal contiguous private
  queues. Each slot runs its own queue independently.
- **Static cyclic:** assign input `i` to slot `i % workers`. Each slot runs its own
  queue independently.
- **Dynamic FIFO:** a free slot takes the next item from the shared input queue.
- **Batch:** launch a wave, wait for every member, then launch the next wave.

Only batch has a cross-slot wave barrier. Static policies never steal tasks.
All policies use the same task wrapper, input snapshots, CPU binding, solver
stop checks, failure handling and measurement definitions. The existing serial
result remains in v1; it is not mixed with the changed v2 workload.

## Workload and runtime screening

Initial screening (`benchmarks/scheduling-v2/pilot.json`) used six geometries
with lengths 8–20 mm and rail widths 1.5–3 mm. All six passed at four threads,
but their 62–411 second runtimes were too expensive for a repeated study.
A one-thread exploratory run was stopped after approximately 99 seconds when
solver logs showed a substantially slower timestep rate. Its interrupted
records are retained; they are not successful measurements.

The shorter-duration workload (`benchmarks/scheduling-v2/fast/pilot.json`) uses
lengths 4–10 mm and rail widths 1.5–2.5 mm. The global mesh is 1.5 mm, gap 2 mm,
and slot mesh 0.25 mm (still eight cells across the gap). Sampling margins are
0.5 mm in x and 0.25 mm in y. Air/source clearances are 6/3 mm, preserving the
input interface's mesh-spacing guards. The 60000-step ceiling, `1e-5` energy
criterion, silicon material, excitation and 1.5 mm height are retained.

These geometry ranges are workload construction choices, not Nick-approved
physical optimization bounds. Changing the gap and sampling also means these
objectives cannot be compared with v1 as if only scheduling had changed.
The meshes have not undergone a physical convergence study.

Screen the shorter-duration geometries at 2, 4 and 8 solver threads before
choosing the study's resource split. Four-thread screening completed all six
in 22–147 seconds. Two-thread screening completed four; the two longest hit the
180-second silicon-solver cap. Eight-thread screening completed all six in
29–129 seconds. Its 48-core pool was selected for the formal study, with six
slots × eight threads versus twelve slots × four threads. Preserve all pilot
records, including failed and intentionally interrupted exploratory runs. Pilot
runs select runtime scale and input orders; they are excluded from reported
policy performance. Every measured evaluation performs fresh reference and
silicon solves, even for repeated geometries.

The six points were handpicked, then screened for valid inputs, successful
stopping checks, bounded duration and a useful spread of runtimes. They are a
small scheduling stress-test set, with limited coverage of the design space.

| Label | Case family | Length (mm) | Rail width (mm) | Eight-thread pilot (s) |
|---|---|---:|---:|---:|
| A | `L4_W1p5` | 4 | 1.5 | 28.6 |
| B | `L6_W1p5` | 6 | 1.5 | 40.6 |
| C | `L8_W1p5` | 8 | 1.5 | 68.7 |
| D | `L8_W2` | 8 | 2.0 | 76.7 |
| E | `L10_W2` | 10 | 2.0 | 129.2 |
| F | `L10_W2p5` | 10 | 2.5 | 118.0 |

Each family has two independently solved occurrences, `_r01` and `_r02`, in
each campaign. Entire campaigns are then repeated twice. The center frequency
is 37.4 GHz, excitation cutoff 5 GHz, silicon relative permittivity 11.7,
conductivity zero, and PML thickness eight cells. These settings remain fixed.

## Controlled study

The frozen plan embeds all inputs and records the CPU pool, seed, trial order,
repetitions and timeouts. Each order contains exactly the same case IDs and
geometry multiset:

- `grouped`: geometries grouped from longest to shortest pilot duration.
- `interleaved`: cycle through geometries from shortest to longest.
- `shuffled`: seeded permutation of the grouped workload.

For the supplied frozen plan, the family sequences are:

| Order | Task families |
|---|---|
| `grouped` | E E F F D D C C B B A A |
| `interleaved` | A B C D F E A B C D F E |
| `shuffled` | F B D A C A C F D E B E |

These orders intentionally expose different static partitioning behavior. The
scheduler never receives the pilot durations. Trials are shuffled with seed
760; repetition 2 reverses repetition 1's configuration order to reduce linear
time-trend bias. The workload shuffle uses seed 759. Two observations per
configuration show variability but do not justify tight confidence intervals.

The measured workload has 12 evaluations (six geometries, two independent
evaluations each). Primary comparisons use six slots × eight threads; the
resource comparison uses twelve slots × four threads, both totaling 48 physical CPUs.
There are 26 measured campaigns: four policies × three orders × two repeats,
plus two dynamic campaigns at the alternative resource split.

No measured campaigns overlap. Affinity fixes the CPU pool but does not reserve
cores against other users; host load before and after each trial is recorded.
Each campaign has a 10-minute cap and each evaluation a 5-minute cap. Any failed,
interrupted or timed-out campaign stops the study and remains in the evidence.
The study driver does not silently rerun failed measurements.

## Commands

Run the supplied frozen plan with a fresh output directory:

```bash
bash scripts/local_env.sh python3 scripts/run_scheduling_study.py \
    benchmarks/scheduling-v2/plan.json --output runs/scheduling-v2-repeat
```

To construct another plan from the retained successful pilot, select an unused
output filename:

```bash
python3 scripts/make_scheduling_study.py runs/scheduling-v2-pilot-fast-t8 \
    --output /tmp/scheduling-v2-new-plan.json \
    --workers 6 --threads 8 --resource-threads 4 --repeats-per-design 2
```

Use a new output directory. `--resume` skips only study-recorded successful
trials; a partial campaign cannot become a clean measurement through resume.
The underlying campaign executor still supports recovery for ordinary work.

`scripts/export_scheduling_evidence.py` retains terminal campaign records and
packs inputs, attempt records, evaluator results and solver logs into
`raw-records.tar.gz` per campaign. Large field arrays and solver XML stay in the
original server run directories. `SHA256SUMS` protects the transferred evidence.
Both unpacked run directories and these compact archives are supported by the
report generator. Failed/interrupted pilots are retained separately from the
fully successful measured study.

After all trials finish, generate the report on a machine with Matplotlib:

```bash
python3 scripts/report_scheduling_study.py results/scheduling-benchmark-v2/study \
    --output report/scheduling-benchmark-v2-rebuilt --plots --allow-objective-drift
```

The validator checks completeness, nonoverlap, ordered input identity, CPU pool,
resource settings, solver/controller/runtime identity, host, success status and
CPU measurement availability. Only threads and simultaneous slots may vary in
the resource study. Invalid/failing evaluations cannot be reported as successes.

The objective consistency threshold is fixed at 0.01%. If it fails, the explicit
`--allow-objective-drift` option permits timing-only reporting while preserving
**FAIL**, the measured differences and the original threshold. This does not
establish numerical equivalence or physical accuracy. Solver stopping steps
must be considered when interpreting timing differences.

The completed report is available at [report/scheduling-benchmark-v2](../report/scheduling-benchmark-v2/report.md).
The supplied results require the explicit drift flag above; the strict check remains marked **FAIL**.
