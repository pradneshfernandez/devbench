#!/usr/bin/env bash
# Downloads an OSM extract and loads it into the PostGIS container.
# Idempotent: skips download if the .pbf already exists.
set -euo pipefail

FIXTURES_DIR="$(dirname "$0")/../spatial/fixtures"

OSM_EXTRACT_URL="${OSM_EXTRACT_URL:-https://download.bbbike.org/osm/bbbike/SanFrancisco/SanFrancisco.osm.pbf}"
PBF_FILE="${FIXTURES_DIR}/$(basename "$OSM_EXTRACT_URL")"

PG_HOST="${POSTGRES_HOST:-localhost}"
PG_PORT="${POSTGRES_PORT:-5432}"
PG_DB="${POSTGRES_DB:-devbench_spatial}"
PG_USER="${POSTGRES_USER:-devbench}"
PG_PASSWORD="${POSTGRES_PASSWORD:-devbench}"

mkdir -p "$FIXTURES_DIR"

if [[ ! -f "$PBF_FILE" ]]; then
  echo "[load_osm] Downloading $OSM_EXTRACT_URL …"
  if command -v curl &>/dev/null; then
    curl -L --progress-bar -o "$PBF_FILE" "$OSM_EXTRACT_URL"
  elif command -v wget &>/dev/null; then
    wget -O "$PBF_FILE" "$OSM_EXTRACT_URL"
  else
    echo "[load_osm] ERROR: neither curl nor wget found — install one and retry." >&2
    exit 1
  fi
else
  echo "[load_osm] Found existing extract: $PBF_FILE — skipping download."
fi

echo "[load_osm] Loading into PostGIS (host=$PG_HOST db=$PG_DB) …"
PGPASSWORD="$PG_PASSWORD" osm2pgsql \
  --create \
  --slim \
  --drop \
  --hstore \
  --host "$PG_HOST" \
  --port "$PG_PORT" \
  --database "$PG_DB" \
  --username "$PG_USER" \
  "$PBF_FILE"

echo "[load_osm] Done."
