-- Idempotent: safe to run multiple times.
-- Only extensions here — planet_osm_point is created by osm2pgsql after this runs.

CREATE EXTENSION IF NOT EXISTS postgis;
CREATE EXTENSION IF NOT EXISTS hstore;
