# Prepared inputs shared by annealing and QAOA

The canonical inputs live in `datasets/prepared/<dataset-id>/`. This directory
is bind-mounted into the regular pipeline and both quantum-testing Compose
services, so inputs survive container removal, image rebuilds and PostgreSQL
volume resets. It is separate from experimental results.

Each bundle contains:

- `dataset.csv`: observations for probability fitting and database import.
- `solver_input.txt`: the matching encoded observations for structure learning.
- `encoding.json`: variable order, state counts and category/group definitions.
- `workload.csv`: the queries for this dataset family.
- `manifest.json`: dataset identity, row count, SHA-256 hashes and encoding-source hashes.
- `preparation.log`: output from the existing generators/converters.

The six IDs are `wetgrass_100`, `wetgrass_10000`, `market_basket_100`,
`market_basket_10000`, `nhanes` and `tpcds_store_sales`. Existing repository
CSV/TXT files are adopted on first preparation when they agree. Missing files
are prepared with the existing generators/converters. TPC-DS also passes its
existing sample checksum check. Neither scoring nor QUBO code is changed.

## Prepare once

From the repository root, without credentials, a database or quantum access:

```bash
docker compose -f quantum_testing/compose.local.yml run --build --rm --entrypoint python local scripts/prepare_inputs.py --all
```

Running the same command again verifies and reuses every bundle. Missing bundles
are created; existing bundles are never regenerated automatically. A changed or
missing cached file, a changed encoding definition or a changed workload stops
the run. Review the difference rather than editing a manifest to bypass it.

`reproduce_all` runs this shared preparation automatically, stages verified copies
at the existing pipeline CSV/TXT paths, and imports those CSVs into PostgreSQL.
Individual dataset experiment scripts do the same. Each full experiment records
its frozen input manifest in `results/<dataset-id>/inputs.json`.

The quantum-testing `learn` and `session --plan` commands snapshot these same verified
bundles into their return folders. Each contains `prepared_manifest.json` and its
hash in `run.json`. `session --prepared` uses the snapshots and saved QUBOs already
inside that session folder. It does not require the original cache or generate
new observations. Local `evaluate` verifies and uses the returned snapshots.

## Share and preserve

All six frozen bundles are committed in this branch, so a clone includes the
exact observations and manifests. A prepared session folder also contains its
own input snapshots and QUBOs and can be transferred for hardware execution.
Keep the original bundles with the experiment archive. Runtime lock files and
staging directories are ignored. Git attributes disable line-ending conversion
for frozen inputs and their CSV/workload sources so checksums remain identical
across Windows, macOS and Linux.

The current workloads contain only non-empty selection results. If a workload is
revised, prepare a new hardware session: previously prepared session folders retain
their original workload snapshots and cannot be mixed with revised comparisons.

Do not regenerate data while collecting results for the same experiment. To
intentionally start a new input version after reviewing changes, archive the old
bundle first, then explicitly rebuild the selected dataset:

```bash
docker compose -f quantum_testing/compose.local.yml run --build --rm --entrypoint python local scripts/prepare_inputs.py --dataset wetgrass_100 --regenerate
```

Rebuilding uses the original synthetic generator or the current committed
NHANES/TPC-DS CSV. Existing completed hardware runs retain their own snapshots.
Native Python commands are also supported on macOS/Linux with the repository
dependencies installed; on Windows use the Docker commands above.
