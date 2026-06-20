"""
Orchestrates PostGIS setup: applies migrations and checks whether OSM data is loaded.
Run directly (python -m spatial.setup) or import and call setup() from other scripts.
"""
import asyncio
import os
import subprocess
import sys
from pathlib import Path

import asyncpg

MIGRATIONS_DIR = Path(__file__).parent / "migrations"


def _dsn() -> str:
    return (
        f"postgresql://{os.environ.get('POSTGRES_USER', 'devbench')}:"
        f"{os.environ.get('POSTGRES_PASSWORD', 'devbench')}@"
        f"{os.environ.get('POSTGRES_HOST', 'localhost')}:"
        f"{os.environ.get('POSTGRES_PORT', '5432')}/"
        f"{os.environ.get('POSTGRES_DB', 'devbench_spatial')}"
    )


async def _wait_for_db(retries: int = 20, delay: float = 2.0) -> asyncpg.Connection:
    for attempt in range(1, retries + 1):
        try:
            conn = await asyncpg.connect(_dsn())
            print(f"[setup] Connected to PostGIS (attempt {attempt})")
            return conn
        except (asyncpg.exceptions.CannotConnectNowError, asyncpg.PostgresConnectionError, OSError) as exc:
            if attempt == retries:
                raise RuntimeError(f"[setup] Cannot reach PostGIS after {retries} attempts: {exc}") from exc
            print(f"[setup] Waiting for PostGIS… (attempt {attempt}/{retries})")
            await asyncio.sleep(delay)
    raise RuntimeError("unreachable")


async def _apply_migrations(conn: asyncpg.Connection) -> None:
    for sql_file in sorted(MIGRATIONS_DIR.glob("*.sql")):
        print(f"[setup] Applying migration: {sql_file.name}")
        sql = sql_file.read_text()
        await conn.execute(sql)


async def _osm_data_loaded(conn: asyncpg.Connection) -> bool:
    try:
        row = await conn.fetchrow(
            "SELECT EXISTS (SELECT 1 FROM information_schema.tables "
            "WHERE table_name = 'planet_osm_point') AS exists"
        )
        if not row["exists"]:
            return False
        count = await conn.fetchval("SELECT COUNT(*) FROM planet_osm_point LIMIT 1")
        return int(count) > 0
    except asyncpg.PostgresError:
        return False


def _load_osm() -> None:
    script = Path(__file__).parent.parent / "scripts" / "load_osm.sh"
    print(f"[setup] Running {script}")
    subprocess.run(["bash", str(script)], check=True)


async def _ensure_poi_index(conn: asyncpg.Connection) -> None:
    # osm2pgsql creates a GIST index on way, but not the partial one on named points.
    await conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_osm_point_way_named
            ON planet_osm_point USING GIST (way)
            WHERE name IS NOT NULL
        """
    )


async def setup(load_osm_if_missing: bool = True) -> None:
    conn = await _wait_for_db()
    try:
        await _apply_migrations(conn)
        if load_osm_if_missing and not await _osm_data_loaded(conn):
            print("[setup] OSM data not found — loading now (this may take a few minutes)…")
            _load_osm()
            if not await _osm_data_loaded(conn):
                print("[setup] WARNING: planet_osm_point still empty after load_osm.sh.")
            else:
                await _ensure_poi_index(conn)
        else:
            print("[setup] OSM data already present — skipping load.")
    finally:
        await conn.close()
    print("[setup] Done.")


if __name__ == "__main__":
    asyncio.run(setup(load_osm_if_missing="--no-osm" not in sys.argv))
