# Optional quantum hardware tests

Start with the [quick start](QUICKSTART.md) to run all six frozen dataset configurations.

This folder is an optional handoff for hardware testing. The conference runners
never import or call it. It uses the existing QUBO/scoring, QAOA solver and
cardinality estimators without changing their implementations. NHANES retains
its original counting; TPC-DS retains its current `divmod` counting.

The handoff has two independent parts:

1. **Professor:** dataset preparation → QUBO → QAOA on real IBM hardware →
   adjacency matrices. No database, query evaluation or cardinality estimation.
2. **You:** returned run folder → fit probabilities using your existing
   estimators → cardinalities. No quantum jobs or structure learning.

An adjacency matrix describes the BN structure; its probability tables are fitted
later on your computer. Matrix rows are parents, columns are children, and
`matrix[i][j] == 1` means `columns[i] -> columns[j]`.

## Many experiments with one shared session

For the professor's full experiment list, use the
[shared-session workflow](SESSION.md). It prepares all QUBOs and compiles the
parameterized circuits before opening **one IBM session for all datasets and
trials**. All optimization measurements and final sampling use the QPU.

The `learn` command documented below retains ordinary job mode for one dataset.

## Shared frozen inputs

This workflow and `reproduce_all` both use `datasets/prepared/<dataset-id>/`.
The original preparation code runs only when a bundle is missing. Existing
bundles are checksum-verified and copied into the run folder; they are never
silently regenerated. Copy this directory to the professor's clone, or send
an already prepared session with its saved QUBOs and snapshots. See
[prepared dataset instructions](../datasets/README.md).

## Preview without credentials or hardware

Run from the repository root. These commands build the existing app image but
start no PostgreSQL service. The local service has networking disabled.

```bash
docker compose -f quantum_testing/compose.local.yml run --build --rm local learn --dataset nhanes --depth 1 --maxiter 30 --trials 1 --dry-run
```

This prepares the exact data and exports a `planned` run under
`results/quantum_testing/`. It does not run Aer or contact IBM. A planned run
cannot be evaluated as a hardware result. It is not resumable: omit `--dry-run`
in the hardware command below to create a new execution run.

Supported datasets:

| Dataset argument | Variables | Logical qubits |
|---|---:|---:|
| `wetgrass_100`, `wetgrass_10000` | 4 | 26 |
| `nhanes` | 4 | 26 |
| `market_basket_100`, `market_basket_10000` | 6 | 57 |
| `tpcds_store_sales` | 8 | 100 |

On first preparation, the shared input manager calls the existing scripts: the WetGrass
expected-value generator and CSV converter, the fixed-seed Market Basket generator
and `Market_Basket_synthetic_data_gen.py`, `Nhanes_csv_to_txt.py`, and
`Tpcds_csv_to_txt.py`. NHANES accepts optional `CSV_FILENAME`, `OUTPUT_FILE`, and
`MAPPING_DIR` paths so this workflow can keep all files inside its run folder;
its regular defaults and encoding are unchanged.

Both workflows call the existing `calcQUBOMatrix` and QAOA solver. The regular
QAOA runner and shared-session workflow also call the same `adjacency_from_bits`
function to extract graph edges. The testing wrapper adds session orchestration,
validation, logging and handoff files around those shared implementations.
No repository dataset is overwritten.

## Professor: learn on real hardware

Use the external IBM API-key file and `.env` setup described in the repository's
IBM smoke-test instructions. This compose file reads `IBM_API_KEY_FILE`,
`IBM_INSTANCE` and `IBM_BACKEND` from that `.env`. An empty backend selects a
suitable least-busy IBM device. Never put a key inside this folder or the repo.

```bash
docker compose --env-file .env -f quantum_testing/compose.yml run --build --rm learn --dataset nhanes --depth 1 --maxiter 30 --trials 1 --shots 1024 --final-shots 1024
```

Omit `--trials` to keep the existing dataset trial count. Use `--trials 1` for
an initial hardware check, or another positive integer to override only this
run. Defaults come from each dataset's explicit `QAOA_TRIALS`, otherwise its
`SA_TRIALS` or `HEADLINE_TRIALS`; TPC-DS uses its SA count (5). No conference
configuration is modified. Session plans support the same defaults and a
`trials` override per experiment (see [SESSION.md](SESSION.md)).

Set `--dataset`, `--depth`, `--maxiter`, `--trials`,
`--shots`, `--final-shots` and `--seed` explicitly for the intended test.
`--depth` is QAOA layers p, not the physical compiled gate depth. COBYLA requires
`maxiter >= 2 * depth + 2`. Trials are independent runs; they are separate from
optimizer evaluations. Seeds increment from 42 unless overridden.

**There is no Aer option or simulator fallback in this workflow.** Every
objective evaluation and final sampling uses the IBM QPU. Dataset encoding,
score/QUBO construction, compilation and COBYLA's parameter updates remain
classical. One trial with `maxiter=30` submits at most 31 IBM jobs; three trials
permit at most 93. IBM job mode can queue each evaluation separately. No hardware
jobs are launched by repository tests.

The run folder and matching ZIP are under `results/quantum_testing/`. Return the
**whole ZIP**, rather than matrices alone, so column order and data identity are
preserved. The bundle includes:

| File | Contents |
|---|---|
| `run.json` | Dataset/columns/states, settings, hashes, trial statuses |
| `dataset.csv`, `solver_input.txt`, `encoding.json` | Exact data snapshots and state mappings |
| `workload.csv` | Snapshot for later local evaluation; not run by the professor |
| `trial_<n>.json` | Counts, energy, angles, graph, constraints and IBM job IDs |
| `trial_<n>.log` | Solver output |
| `failure.json`, `failure.log` (on failure) | Redacted error type, traceback and last known job/trial |
| `unique_adjacency_matrix.txt` | One JSON matrix per line, duplicates removed |
| `adjacency_matrix.txt` | Accepted trial matrices in existing pipeline log format |

Selected samples undergo the existing full constraint validation. Invalid samples
are preserved and excluded; no repair or replacement samples are used. Scheduled
trials continue after a constraint rejection. Provider failures stop execution
and preserve earlier results and submitted job IDs. Single-dataset failures also
save `failure.json` and a traceback in `failure.log`, included in the ZIP. A result
retrieval error does not establish that the remote IBM job failed. A failed run
needs inspection before another submission; automatic resume/retrieval is not implemented.

A successful return has status `completed` or `completed_with_rejections`, with at
least one accepted graph. `no_valid_graph`, `failed` and `planned` bundles are
not accepted by the local importer. For a shared-session experiment that fails after some successful trials,
`evaluate --allow-partial` can explicitly evaluate its accepted graphs and labels
the inference output as partial; see [session logging](SESSION.md#logs-and-what-to-return).
A run can finish without a valid graph on
noisy hardware; this is not silently replaced with a classical result.

## You: evaluate a returned session ZIP

For a complete local comparison, place the returned ZIP in `results/quantum_testing/` and run:

```bash
docker compose -f quantum_testing/compose.local.yml run --build --rm local evaluate-session --run /workspace/results/quantum_testing/session_<id>.zip
```

An extracted session folder is also accepted. The command evaluates every completed experiment with accepted graphs, fits probabilities with the production estimators, and reuses the existing stable aggregation and q-error functions. It reads completed SA/SQA estimates and PostgreSQL/Chow–Liu measurements from `results/<dataset>/`; use `--baseline-results /workspace/results/<other-root>` if those folders are elsewhere under the mounted results directory. Missing comparisons, changed frozen inputs/encoding, unfinished measurements or mismatched queries stop the import before any report is written. It never reruns learning, IBM or PostgreSQL.

A new evaluation folder contains `index.html`, combined and per-experiment `cardinality_estimates.csv` and `qerror_summary.csv`, input/settings provenance, and a copy of the returned session. The original ZIP and comparison results remain unchanged. The report includes the existing median, maximum and p95 q-errors and exact-estimate percentages. `Tree baseline` denotes Chow–Liu.

Completed experiments from a failed session can be evaluated. Other experiments are explicitly listed as skipped. Add `--allow-partial` only to include accepted graphs from a failed experiment; all resulting tables and inference files label them as partial. A preparation preview cannot be evaluated. For a fresh clone, restore the completed classical comparison results before using this command; they are generated artifacts, not committed inputs.

## You: evaluate returned graphs locally

Extract the ZIP into `results/quantum_testing/`. Pass the extracted folder, which
contains `run.json`, not the ZIP path. Replace `nhanes_<run-id>` below with its
actual name.

```bash
docker compose -f quantum_testing/compose.local.yml run --build --rm local evaluate --run /workspace/results/quantum_testing/nhanes_<run-id>
```

This checks dataset/workload/matrix checksums, column order, binary shape,
acyclicity and the two-parent limit. It uses the production dataset-specific
`load_data`, `fit_model`, `estimate_probability` and shared workload loader.
All inference uses the saved CSV and workload, with no PostgreSQL or IBM access.

Outputs in a new inference folder:

- `final_queries_cardinality.csv`: `query_sql,Graph_1.png,...`, compatible with
  existing downstream merges (the column labels do not imply images were drawn).
- `graph_<n>_cardinality.csv`: per-graph cardinalities.
- `stable_cardinalities.csv`: existing modal aggregation across unique graphs.
- `inference.json` and `unique_adjacency_matrix.txt`: provenance and structures.

This command computes cardinalities only. Use your existing PostgreSQL evaluation
and reporting pipeline for database comparisons and conference metrics.

## Optional: use the existing interactive end-to-end tools

To make the return selectable in the existing dispatch menu, stage and dispatch
in the same persistent app container. That keeps the staged files available and
provides the normal pipeline and database access:

```bash
docker compose up -d --build
docker compose exec app bash
python quantum_testing/run.py stage --run /workspace/results/quantum_testing/nhanes_<run-id>
cd /workspace/bnsl-qa
```

The command prints the exact staging folder and estimator. Set `CE_DATASET_CSV`
to the printed `dataset.csv` path, then run:

```bash
CE_DATASET_CSV=/workspace/bnsl-qa/dispatch_output/solver_outputs/QAOA/<printed-folder>/dataset.csv bash dispatch.sh
```

Select **Use previous unique matrices**, the staged file, and the printed
estimator. The existing script fits networks and computes/merges cardinalities
without launching a solver. Staging refuses a changed current workload; the
standalone `evaluate` command can still use the saved one. For the existing
`qerror_calculation.sh`, choose the same matrix folder, dataset and the database
loaded from that same dataset. PostgreSQL preparation is a separate local step.

## Native Python and verification

With the repository requirements already installed, the equivalent commands are:

```bash
python quantum_testing/run.py learn --dataset nhanes --ibm-backend YOUR_DEVICE --ibm-api-key-file /external/key-file --depth 1 --maxiter 30 --trials 1
python quantum_testing/run.py evaluate --run results/quantum_testing/nhanes_<run-id>
```

A saved Qiskit IBM account can be used when no key file is supplied. No account
is saved by this workflow. Results and logs are archived; API-key files are never
copied, and provider messages containing the supplied key are redacted.

The isolated behavioral tests mock only the IBM execution boundary and exercise
the real QUBO, QAOA orchestration, graph validation and production estimator:

```bash
docker compose run --build --rm --no-deps app python -m unittest discover -s quantum_testing -p 'test_*.py' -v
```

Passing offline tests does not validate real-device connectivity, runtime,
compiled depth, noise tolerance or graph acceptance rate. Those require the
professor's hardware run.
