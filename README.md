# QARDINAL

Research code for cardinality estimation with Bayesian networks.
This branch extends the [University of Passau master's thesis](docs/Master%20Thesis.pdf),
originally named AnnealBN-CE, for a planned submission to the
[BTW 2027 Student Program](https://btw2027.gi.de/calls/student-program) under the name QARDINAL.

The experiments compare cardinality estimates from Bayesian networks learned
with SA, SQA and QAOA, a tree baseline and PostgreSQL on fixed single-table workloads.

Structure learning supports simulated annealing (SA), simulated quantum annealing
(SQA) and the quantum approximate optimization algorithm (QAOA). PostgreSQL uses ordinary
statistics after `ANALYZE`.

QAOA supports noiseless Qiskit Aer and IBM hardware sampling; see the
[IBM smoke-test setup](#ibm-quantum-smoke-test) below and the
[usage guide](docs/USAGE.md#qaoa).

## Run the experiments

Install and start Docker Desktop. Python and PostgreSQL run inside Docker.
The reproduction wrappers include IBM hardware QAOA and load the hardware
Compose configuration automatically. Configure the external IBM API-key file
and `.env` using the [IBM setup](#ibm-quantum-smoke-test) before launching.

```bash
git clone --branch btw2027 https://github.com/Matea166/MasterUniPassau.git
cd MasterUniPassau
cp .env.example .env
# Edit .env: set IBM_API_KEY_FILE to your external, nonempty API-key file.
QUICK=0 ./reproduce_all.sh
```

On Windows, copy `.env.example` to `.env`, configure the external key file,
then run `.\reproduce_all.bat` from the cloned folder with `QUICK=0`.
See the [usage guide](docs/USAGE.md#running-experiments) for platform commands
and individual experiments.

Before starting, the wrappers validate the Compose settings and check that
the key file exists, is readable and is nonempty. This local check does not
validate IBM account access. The default run recreates this project's Docker
database volume. Set `FRESH=0`
to keep the volume; experiment tables are still reloaded. Allow several hours
for the full run. On macOS, keep the machine awake with:

```bash
caffeinate -i env QUICK=0 ./reproduce_all.sh
```

For a smaller workflow check:

```bash
QUICK=1 ./reproduce_all.sh
```

Quick mode reduces the WetGrass, NHANES and Market Basket configuration grids
and the random-structure check. TPC-DS uses the same fixed settings in both modes:
SA and SQA each use 5 trials × 500 reads. QAOA uses each dataset's configured
trial count with an optional hardware override; details are below.

The runners include QAOA, which uses IBM QPU measurements for both parameter
training and final sampling by default. COBYLA runs classically and makes at most
30 objective evaluations per trial, followed by one final sampling job. Each
trial can therefore submit up to 31 IBM jobs; quick mode still includes QAOA
trials. Use the small smoke test below first. Market Basket and TPC-DS require
57 and 100 logical qubits; backend capacity and compiled circuit depth still
limit hardware execution. Explicit `--qaoa-backend aer` is available for small
local checks; 57- and 100-qubit statevector simulation is impractical.

## End-to-end execution with IBM hardware

Use the external key file and `.env` setup below, then start the regular app with
its hardware override. It mounts the key as a Docker secret and forwards the IBM
backend, instance and QAOA settings to the experiment runners:

```bash
docker compose -f docker-compose.yml -f docker-compose.hardware.yml up -d --build
docker compose -f docker-compose.yml -f docker-compose.hardware.yml exec -T -e QUICK=1 app bash scripts/run_all.sh
```

This runs the complete pipeline, including classical baselines, database queries
and cardinality estimation. Every QAOA objective evaluation and final sampling
uses the IBM QPU; classical COBYLA updates the angles. No Aer fallback is used.
Hardware mode defaults to the existing dataset trial counts: WetGrass 100: 30;
WetGrass 10,000: 20; NHANES: 10; Market Basket 100: 30; Market Basket 10,000: 20;
TPC-DS: 5. Leave `QAOA_TRIALS` empty in `.env` to keep these counts, or set a
positive integer to override QAOA trials for every dataset in this hardware run.
If an older `.env` contains `QAOA_TRIALS=1`, clear it to use dataset defaults.
Depth defaults to 1, with at most 30 evaluations and 1,024 training/final shots. Set `QAOA_TRIALS`, `QAOA_READS`,
`QAOA_REPS`, `QAOA_MAXITER`, `QAOA_SHOTS`, `QAOA_FINAL_SHOTS` and `QAOA_SEED` in
`.env` as needed; these runtime settings override the dataset's QAOA defaults.
SA/SQA budgets retain their configured values. One QAOA trial permits at most
31 IBM jobs at the default evaluation budget. Recreate the app after changing
`.env` settings.

For **learning-only hardware tests**, use the separate
[hardware run guide](quantum_testing/README.md). It returns matrices and
run metadata for local inference and is not called by the conference runners.

## IBM Quantum smoke test

Start Docker and follow these steps from the cloned repository's root directory.
Credentials are supplied through an external file; no Qiskit account-saving step
is needed.

1. Create an API-key file **outside the repository**.

   **macOS/Linux:**

   ```bash
   mkdir -p "$HOME/.config/annealbn-ce"
   touch "$HOME/.config/annealbn-ce/ibm_api_key.txt"
   chmod 600 "$HOME/.config/annealbn-ce/ibm_api_key.txt"
   ```

   `chmod 600` allows only the file owner to read or write it. Open the file in a
   local editor, paste only your IBM Cloud API key, and save it.

   **Windows (PowerShell):**

   ```powershell
   $ibmKeyDir = Join-Path $env:USERPROFILE ".config\annealbn-ce"
   New-Item -ItemType Directory -Force -Path $ibmKeyDir | Out-Null
   $ibmKeyFile = Join-Path $ibmKeyDir "ibm_api_key.txt"
   New-Item -ItemType File -Path $ibmKeyFile | Out-Null
   $ibmIdentity = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
   icacls $ibmKeyFile /inheritance:r /grant:r "${ibmIdentity}:(R,W)"
   notepad $ibmKeyFile
   ```

   For this newly created file, `icacls` removes inherited access permissions
   and grants your Windows user read/write access. Paste only your IBM Cloud
   API key into Notepad, save the file, and close it.

2. Copy the settings template once, if `.env` does not already exist:

   ```bash
   cp .env.example .env
   ```

   In Windows PowerShell, use:

   ```powershell
   Copy-Item .env.example .env
   ```

   Edit `.env` with the key file's **absolute path** and your IBM instance CRN:

   ```dotenv
   IBM_API_KEY_FILE=/absolute/path/to/ibm_api_key.txt
   IBM_INSTANCE=your-instance-crn
   IBM_BACKEND=
   ```

   On Windows, use forward slashes and quote the absolute path, for example:

   ```dotenv
   IBM_API_KEY_FILE="C:/Users/YourName/.config/annealbn-ce/ibm_api_key.txt"
   ```

   Leave `IBM_BACKEND` empty to select the least-busy suitable IBM backend, or
   enter a specific backend name. These settings are reused on later runs.
   `.env` contains the key's path, not the key itself, and is excluded from Git
   and the Docker build context.

3. Build and run the smoke test. This command is the same in macOS/Linux shells
   and Windows PowerShell:

   ```bash
   docker compose -f docker-compose.quantum.yml run --build --rm quantum
   ```

   This uses ten WetGrass rows and the Rain/WetGrass attributes. Every objective
   evaluation runs the circuit on the IBM QPU; classical COBYLA updates the angles.
   Defaults are one QAOA layer and at most 30 evaluations, plus one final sampling
   job (up to 31 IBM jobs per trial). Change `QAOA_REPS` and `QAOA_MAXITER` in
   `.env`, or override them on the command line:

   ```bash
   docker compose -f docker-compose.quantum.yml run --build --rm quantum --depth 1 --maxiter 30
   ```

   `--depth` selects QAOA layers, not an exact physical gate depth. The compiled
   gate depth is recorded in the results. Training never uses Aer in IBM mode.
   Results, logs and a ZIP archive are saved under `results/ibm/`. All submitted
   job IDs and available per-job QPU usage and timing are saved.

Docker mounts the key file read-only at `/run/secrets/ibm_api_key` when the
container runs. The key is not baked into the image. The original key file on
your computer remains unencrypted; keep its permissions restricted.

## Data and results

| Dataset | Rows | Modeled attributes |
|---|---|---|
| WetGrass | 100 and 10,000 | 4 |
| NHANES | 2,278 | 4 |
| Market Basket | 100 and 10,000 | 6 |
| TPC-DS `store_sales` sample | 10,000 | 8 |

Each dataset has [20 queries](workloads/), all with non-empty results on its frozen
relation. WetGrass and Market Basket are generated
with fixed settings; NHANES and TPC-DS CSVs are included. No dataset download is
needed for a normal run. The TPC-DS experiment uses a research sample and custom
queries; it is not an official TPC-DS benchmark result.

Both annealing and QAOA reuse inputs from `datasets/prepared/<dataset-id>/`.
Missing bundles are prepared once with the existing generators/converters;
existing bundles are verified and reused. The CSV, solver TXT, encoding, workload
and SHA-256 manifest persist outside Docker containers. The regular pipeline
stages those same bytes for learning, probability fitting and database import.
See [frozen dataset preparation](datasets/README.md).

Open `results/index.html` after a run. It contains estimates, clamped q-error
summaries and comparison charts, with CSV downloads. Logs and per-structure
estimates are stored under `results/<experiment>/`.

See the usage guide for [data and grouping](docs/USAGE.md#datasets),
[metrics](docs/USAGE.md#metrics) and [output files](docs/USAGE.md#outputs).
Saved PostgreSQL measurements and input hashes are in [reference_results/](reference_results/).

## Checks

```bash
docker compose run --build --rm --no-deps app python -m unittest discover -s tests -v
```

SA/SQA pipelines have been run on all six frozen dataset configurations. The
returned-session evaluation has been checked with offline fixtures; IBM hardware
execution has not been tested. SA, SQA and QAOA are stochastic, so structures and
estimates can vary between runs.

## Licence and sources

The project includes code adapted from
[BNSL-QA-python](https://github.com/massimo-rizzoli/BNSL-QA-python) and
[tldks-2020](https://github.com/MaxHalford/tldks-2020).
See [LICENSE.md](LICENSE.md), [NOTICE.md](NOTICE.md) and
[THIRD_PARTY_LICENSES/](THIRD_PARTY_LICENSES/) for attribution and licence terms.
