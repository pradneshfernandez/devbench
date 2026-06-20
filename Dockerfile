# DevBench application image — runs the FastAPI dashboard and the extraction runner.
FROM python:3.13-slim

# psql client libs for asyncpg are bundled in wheels; curl is handy for healthchecks.
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install deps first for layer caching.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Application code.
COPY . .

EXPOSE 8080

# Default: serve the results dashboard. Override `command` to run a benchmark instead,
# e.g. `docker compose run --rm devbench python scripts/run_baseline.py`.
CMD ["uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8080"]
