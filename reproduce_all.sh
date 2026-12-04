#!/usr/bin/env bash
# One-button reproduction for macOS/Linux. Windows: use reproduce_all.bat.
#
#   ./reproduce_all.sh              full Table 6.2 grid (all thesis tables)
#   QUICK=1 ./reproduce_all.sh      headline configuration only (smoke test)
#   FRESH=0 ./reproduce_all.sh      keep the existing PostgreSQL volume
#
# The experiment sequence itself runs inside the container
# (scripts/run_all.sh); this wrapper only drives Docker, so the pipeline is
# identical on every platform. Configure the external IBM key in .env first.

set -euo pipefail
cd "$(dirname "$0")"

QUICK="${QUICK:-0}"
FRESH="${FRESH:-1}"
compose=(docker compose -f docker-compose.yml -f docker-compose.hardware.yml)

if ! docker info > /dev/null 2>&1; then
    echo "Docker is not running - start Docker Desktop first."
    exit 1
fi

# Validate before removing any existing containers or database volume.
if ! "${compose[@]}" config --quiet; then
    echo "Configure IBM_API_KEY_FILE in .env using .env.example before running."
    exit 1
fi
ibm_key_path=$("${compose[@]}" config --environment | sed -n 's/^IBM_API_KEY_FILE=//p')
if [ ! -f "$ibm_key_path" ] || [ ! -r "$ibm_key_path" ] || [ ! -s "$ibm_key_path" ]; then
    echo "IBM_API_KEY_FILE must point to a readable, nonempty key file outside the repository."
    exit 1
fi

if [ "$FRESH" = "1" ]; then
    echo "=== Removing previous containers and database volume ==="
    "${compose[@]}" down -v --remove-orphans
fi

echo "=== Building self-contained images and starting services ==="
"${compose[@]}" up -d --build

"${compose[@]}" exec -T -e QUICK="$QUICK" app bash scripts/run_all.sh

echo ""
echo "Done. All outputs are in ./results/."
echo "Open ./results/index.html for the experiment report."
