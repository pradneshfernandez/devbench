#!/usr/bin/env python3
"""
Integrated run — all categories (A, B, and C).

Category C (batch POI validation) calls the VOYGR /v1/business-status API and requires
VOYGR_API_KEY in the environment. If it is absent, Category C degrades gracefully:
verify_manifest logs a warning and skips it (per CLAUDE.md) — the run still completes
for A and B rather than aborting.

Provider selection works the same as the baseline: any provider whose key is absent is
skipped gracefully, and PROVIDERS=<comma-list> restricts the set (e.g. PROVIDERS=gemini).

    make run-integrated
    PROVIDERS=gemini make run-integrated
"""
import asyncio
import logging
import os

from dotenv import load_dotenv

from runner.pipeline import print_summary, run_benchmark

logger = logging.getLogger("run_integrated")


async def main() -> None:
    load_dotenv()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("google_genai.models").setLevel(logging.WARNING)

    if not os.environ.get("VOYGR_API_KEY"):
        logger.warning(
            "VOYGR_API_KEY is not set — Category C will be skipped gracefully. "
            "Set it in .env to exercise the batch-POI verifier."
        )

    results = await run_benchmark(categories={"A", "B", "C"})
    print_summary(results)


if __name__ == "__main__":
    asyncio.run(main())
