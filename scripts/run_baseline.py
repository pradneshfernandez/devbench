#!/usr/bin/env python3
"""
Baseline run — Categories A (geocoding) and B (GeoJSON).

These are verified entirely by the local PostGIS + OSM stack, so NO VOYGR_API_KEY is
required. You need at least one LLM provider key — any provider whose key is absent is
logged and skipped, so a Gemini-only setup runs fine. Limit providers explicitly with
the PROVIDERS env var, e.g. `PROVIDERS=gemini`.

    make run-baseline
    PROVIDERS=gemini make run-baseline      # only Gemini
"""
import asyncio
import logging

from dotenv import load_dotenv

from runner.pipeline import print_summary, run_benchmark


async def main() -> None:
    load_dotenv()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("google_genai.models").setLevel(logging.WARNING)
    results = await run_benchmark(categories={"A", "B"})
    print_summary(results)


if __name__ == "__main__":
    asyncio.run(main())
