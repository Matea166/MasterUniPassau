#!/usr/bin/env bash
# E0: reuse frozen dataset inputs and prepare database representations
# (solver TXT files, CSV relations, PostgreSQL databases and tables).
# Generation is deterministic: WetGrass uses expected-value generation,
# Market Basket uses a fixed seed, NHANES is a committed CSV.
#
# Table *content* for WetGrass and Market Basket is imported by the
# individual run_*.sh scripts, because the two dataset sizes share one table.

source "$(dirname "$0")/lib.sh"

log "=== E0: dataset preparation ==="

# Create missing bundles once, verify existing bundles, then stage the same
# CSV/TXT bytes at the regular pipeline paths. No solver runs here.
prepare_inputs --all --install

log "WetGrass: creating database and table"
ensure_database wetgrass
psql_db wetgrass -c "CREATE TABLE IF NOT EXISTS wetgrass_data (
    cloud CHAR(1), sprinkler VARCHAR(3), rain CHAR(1), wetgrass CHAR(1));"

log "Market Basket: creating database and table"
ensure_database market_basket
psql_db market_basket -c "CREATE TABLE IF NOT EXISTS transactions (
    beer INTEGER, bread INTEGER, cola INTEGER,
    diapers INTEGER, eggs INTEGER, milk INTEGER);"

# Import unconditionally so reused PostgreSQL volumes (where the image's
# init script does not run again) still end up with the right content.
log "NHANES: creating database and importing CSV"
ensure_database nhanes
psql_db nhanes -c "CREATE TABLE IF NOT EXISTS nhanes_data (
    seqn DOUBLE PRECISION, age_group TEXT, ridageyr DOUBLE PRECISION,
    riagendr DOUBLE PRECISION, paq605 DOUBLE PRECISION,
    bmxbmi DOUBLE PRECISION, lbxglu DOUBLE PRECISION,
    diq010 DOUBLE PRECISION, lbxglt DOUBLE PRECISION,
    lbxin DOUBLE PRECISION);"
(cd "$REPO_ROOT/bnsl/datasets" && python3 csv_to_db_nhanes.py)
psql_db nhanes -c "ANALYZE nhanes_data;"

log "TPC-DS: checking the fixed sample and importing CSV"
source "$REPO_ROOT/config/tpcds_store_sales.env"
prepare_tpcds

log "=== E0 complete: all datasets prepared ==="
