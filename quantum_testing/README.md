# Run QAOA on IBM hardware

Requires Git, Docker and an IBM instance that supports sessions.

### 1. Clone the repository

```bash
git clone --branch btw2027 --single-branch https://github.com/Matea166/MasterUniPassau.git
cd MasterUniPassau
```

### 2. Choose settings

All settings below are configurable per dataset in `quantum_testing/experiments.json`. Set `shots` and `final_shots` independently before preparation:

- `depth`: QAOA layers, default **1**.
- `maxiter`: optimization evaluations per trial, default **30**.
- `shots`: number of times the circuit is run and measured to evaluate each set of angles during optimization, default **1,024**.
- `final_shots`: number of times the circuit is run and measured using the optimized angles to sample candidate solutions, default **1,024**.
- `trials`: number of complete QAOA runs; the default values are shown below.
- `seed`: fixed across trials, default **42**.

Default settings:

| Dataset | Size | Trials |
|---|---:|---:|
| WetGrass | 100 | 30 |
| WetGrass | 10,000 | 20 |
| NHANES | 2,278 | 10 |
| Market Basket | 100 | 30 |
| Market Basket | 10,000 | 20 |
| TPC-DS | 10,000 | 5 |

Omit `trials` to keep the dataset default.

### 3. Prepare offline

```bash
docker compose -f quantum_testing/compose.local.yml run --build --rm local session --plan quantum_testing/experiments.json --dry-run
```

This verifies the frozen inputs and builds the QUBOs without IBM access. Note the printed `session_<id>` folder.

### 4. Run on IBM

Create `.env` from `.env.example` if needed. Set:

```dotenv
IBM_API_KEY_FILE=/absolute/path/to/external/key.txt
IBM_INSTANCE=your-instance-crn
IBM_BACKEND=your-backend-name
```

The external file contains the API key. All six datasets require a backend with at least 100 qubits. See the main README for credential setup.

Replace `<id>` with the folder ID from step 3:

```bash
docker compose --env-file .env -f quantum_testing/compose.yml run --build --rm session --prepared /workspace/results/quantum_testing/session_<id> --max-time 28800
```

One session runs the plan. Every optimization evaluation and final sampling uses the QPU; COBYLA updates angles classically. Keep the computer connected. The requested limit is **8 hours** (28,800 seconds), subject to the IBM instance’s allowed duration. Adjust `--max-time` or the experiment list if needed.

### 5. Collect results

Keep the complete `results/quantum_testing/session_<id>.zip`: matrices, exact inputs, settings, job IDs and logs. Check `SUMMARY.md` for trial outcomes. If execution stops before a ZIP is created, keep the entire session folder. Inspect failed jobs before rerunning; automatic resume is unavailable.

### 6. Evaluate returned results locally

Place the returned ZIP in `results/quantum_testing/`, then run:

```bash
docker compose -f quantum_testing/compose.local.yml run --build --rm local evaluate-session --run /workspace/results/quantum_testing/session_<id>.zip
```

This fits probabilities, estimates cardinalities and creates an HTML/CSV comparison with SA, SQA, PostgreSQL and Chow–Liu. It uses the completed comparison results in `results/<dataset>/` and verifies that their frozen inputs match. No solvers or IBM jobs run. The command prints the report's `index.html` path.

For a stopped run, use a copy of the saved session folder instead of the ZIP and add `--allow-partial`. This evaluates only saved, validated graphs and labels incomplete experiments as partial; it does not resume IBM jobs.
