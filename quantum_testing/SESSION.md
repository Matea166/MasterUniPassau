# One shared session for the professor's experiment list

Use this workflow when many QAOA experiments should run consecutively in one
IBM Runtime session on one backend. It is optional hardware-testing code;
the conference end-to-end runners continue using their existing job mode.

The session spans **every dataset, trial and QAOA objective evaluation in the
plan**, including each trial's final sampling. It is not recreated per trial.
The QPU supplies every optimization measurement. Classical COBYLA updates the
angles from those measurements. There is no Aer option or simulator fallback.

## 1. Choose the experiments

Edit `quantum_testing/experiments.json`, or copy it to another path in the
repository before building. It contains all six dataset configurations with
their existing trial counts (30, 20, 10, 30, 20 and 5), depth 1, 30 evaluations,
and 1,024 training/final shots. At most 3,565 IBM jobs run in the full plan, all
through the same session. Set `"trials": 1` in each entry for a small hardware check.

Each experiment supports:

| Setting | Default | Meaning |
|---|---:|---|
| `dataset` | required | One of the six dataset IDs in `experiments.json` |
| `trials` | Existing dataset count | Independent optimization runs; override per entry |
| `depth` | 1 | QAOA layers p |
| `maxiter` | 30 | Maximum objective evaluations per trial |
| `shots` | 1024 | QPU measurements per objective evaluation |
| `final_shots` | 1024 | Final measurements after optimization |
| `seed` | 42 | First trial's transpiler seed; increments per trial |

Omit `trials` to read the existing dataset configuration: explicit `QAOA_TRIALS`
first, otherwise `SA_TRIALS` or `HEADLINE_TRIALS`. TPC-DS keeps its SA count (5).
Set `"trials": 3`, for example, to change only that experiment in the professor's
plan. Prepared folders retain the resolved counts; changing trials requires a
new preparation. The conference configurations are never edited by this workflow.

Repeat a dataset entry with a different depth or budget to compare settings.
`maxiter >= 2 * depth + 2` is required. Unknown fields and invalid settings are
rejected before IBM access. The experiment order is the JSON list order.

## 2. Prepare locally, without credentials or hardware

Both pipelines reuse the same `datasets/prepared/<dataset-id>/` bundles. Missing
bundles are created once; existing ones are checked against their manifests.
To use your exact frozen data on another computer, copy `datasets/prepared/`
there before preparing a new plan, or send the already prepared session folder.
See [shared dataset instructions](../datasets/README.md).

From the repository root:

```bash
docker compose -f quantum_testing/compose.local.yml run --build --rm local session --plan quantum_testing/experiments.json --dry-run
```

The command snapshots every dataset and workload and computes **each QUBO once**.
It writes a folder under `results/quantum_testing/session_<id>/` and a preview ZIP.
This step can take time, particularly for TPC-DS. It uses the existing scoring
unchanged, including original NHANES counting and current TPC-DS `divmod`.

No IBM authentication, compilation, session or hardware job occurs in this
preview. The prepared folder is reusable for the actual launch: the QUBOs do not
need to be recomputed. Do not edit the folder; edit the source plan and prepare a
new one to change settings. Checksums protect dataset and QUBO identity.

## 3. Professor: run that prepared list in one session

Configure the external IBM key and instance in `.env` using the main README.
The professor's instance must support sessions. Replace `<id>` with the actual
prepared folder ID:

```bash
docker compose --env-file .env -f quantum_testing/compose.yml run --build --rm session --prepared /workspace/results/quantum_testing/session_<id> --max-time 28800
```

Alternatively, one command can prepare and execute the source plan:

```bash
docker compose --env-file .env -f quantum_testing/compose.yml run --build --rm session --plan quantum_testing/experiments.json --max-time 28800
```

The order of work is:

1. Verify/load all prepared QUBOs, or prepare the complete source plan.
2. Select one backend with enough qubits for the largest experiment.
3. Build and transpile all **parameterized** trial circuits for that backend.
4. Create one IBM `Session` and one `SamplerV2(mode=session)`.
5. Run all trials consecutively: QPU measurement → classical angle update → next
   QPU measurement → final sampling. Save matrices and results after each trial.
6. Close the shared session and write the complete return ZIP.

Step 3 translates circuits into supported gates. It does not optimize their QAOA
angles; those are optimized using QPU measurements in step 5. Dataset generation,
QUBO construction and transpilation do not consume an active session.

`--max-time` is the requested maximum session duration in seconds (default 28800, or 8 hours),
not a reserved number of QPU execution seconds. IBM enforces the instance's
allowed duration and inactivity timeout. Session priority starts with execution
of its first job; subsequent jobs use the same session while it remains active.
This reduces ordinary re-queuing, but is not a guarantee against interruptions,
provider maintenance, session deactivation or limits. Long gaps can deactivate a
session and lead to another scheduling wait. The client must stay running and
connected during the optimization loop. No artificial keep-alive jobs are sent.

All experiments must fit one backend and the session limits. The backend can be
selected with `IBM_BACKEND` in `.env` or `--ibm-backend`. If absent, the runner
chooses a least-busy real backend large enough for the entire list.
A session creation failure stops execution. There is no automatic fallback to
job mode, no automatic new session, and no automatic resubmission of a partially
executed plan.

## Results and failures

`session_<id>/session.json` records the session ID, backend, time budget, overall
status and experiment folders. Each dataset/configuration has its own subfolder
with the existing handoff format: `run.json`, snapshots, matrix files and
`trial_<n>.json`/`.log`. Every submitted job records the same session ID, job ID,
phase (training/final), and optimizer history when available.

Earlier completed experiments remain usable if a later experiment fails.
The runner stops on provider errors, preserves the current submitted job ID,
and closes the session to new submissions. Already queued/running jobs may still
finish; closing is not cancellation. Inspect the saved IBM job IDs before any
manual rerun. Recovery/resume of interrupted optimizer state is not implemented.
Invalid selected graph samples are preserved and excluded, and scheduled trials
continue within the same session. No graph is repaired or replaced.

Return the **whole `session_<id>.zip`**. For cardinalities and a complete comparison report against existing frozen-input SA/SQA, PostgreSQL and Chow–Liu results:

```bash
docker compose -f quantum_testing/compose.local.yml run --build --rm local evaluate-session --run /workspace/results/quantum_testing/session_<id>.zip
```

See the [evaluation instructions](REFERENCE.md#you-evaluate-a-returned-session-zip) for comparison inputs and outputs. To compute only cardinalities for one experiment, extract the ZIP under `results/quantum_testing/` and evaluate its child folder:

```bash
docker compose -f quantum_testing/compose.local.yml run --build --rm local evaluate --run /workspace/results/quantum_testing/session_<id>/03_nhanes
```

Use `stage --run <child-folder>` in the regular persistent app container to make
that child's matrices available in the existing previous-matrices menu. Details
are in [REFERENCE.md](REFERENCE.md#optional-use-the-existing-interactive-end-to-end-tools). Neither local evaluation nor staging submits QPU jobs.
A child with status `failed` or `no_valid_graph` is preserved for inspection and
cannot be automatically imported as a successful experiment. Explicit partial
evaluation of previously accepted graphs is described below.

## Verification

The existing handoff suite additionally checks one session shared across datasets
and trials, parameter-bound training/final submissions, importable output,
preparation without IBM access, QUBO checksum rejection, completed-result
preservation, submitted-job recovery information and session cleanup on failure.
These checks mock IBM service/session/sampler boundaries and do not validate an
actual account, queue delay or physical hardware performance.

## Logs and what to return

Logging is local only. Each submitted and completed job is recorded in
`events.jsonl` with a UTC timestamp, experiment/trial, session ID, job ID and
training/final phase. `SUMMARY.md` and `summary.json` report accepted, rejected,
failed and unstarted trials. A provider error stops execution and returns a
nonzero exit status; `failure.json` and `failure.log` identify the last known job
and preserve the error and traceback. A failed result retrieval is labelled as
unavailable; it does not assert that the IBM job itself failed.

Each experiment also retains:

- `dataset.csv`, `solver_input.txt`, `encoding.json` and `workload.csv`: exact
  data, encoded observations, category/bin mappings, column order and queries.
- `qubo.npy`, checksums, software versions and source hashes.
- `trial_<n>_compiled.qpy`: the parameterized circuit compiled for the backend.
- `trial_<n>.json`: submitted/completed job information, measurement counts,
  optimizer angles and energies, final counts, constraint checks and the
  accepted adjacency matrix when available.
- `trial_<n>.log`, preparation/compilation logs and the accepted matrix files.

Progress is written after job submissions, completed evaluations and completed
trials. Reports and the ZIP are generated on normal completion and handled
failures. For an abrupt process kill, machine shutdown or storage failure, the
latest written folder may be available without a finished report/ZIP; retain
that folder. Keep the host-mounted `results/quantum_testing/` directory.
Return the complete ZIP/folder, including successful experiments from failed
sessions. It contains the inputs needed to fit probability tables locally; the
professor does not perform cardinality estimation.

A failed experiment can still contain accepted graphs from earlier trials.
Default evaluation refuses to treat it as a completed experiment. After reviewing
its failure report, explicitly evaluate those saved accepted graphs with:

```bash
docker compose -f quantum_testing/compose.local.yml run --build --rm local evaluate --run /workspace/results/quantum_testing/session_<id>/03_nhanes --allow-partial
```

These outputs go to a `partial_inference` folder with `PARTIAL.md` and an
`inference.json` recording the source failure, planned/accepted trial counts and
`partial: true`. Rejected and failed trials supply no graph. The original run
status remains failed. This does not resume optimization or submit hardware jobs.
