"""
End-to-end benchmark orchestration: Extract → Verify → Score → persist → emit metrics.

This is the shared engine behind scripts/run_baseline.py and scripts/run_integrated.py.
It ties together Units C–G:
  - runner.extract.extract_with_raw   (Phase 1)
  - runner.verify.verify_manifest      (Phase 2)
  - scoring.rubric.score               (rubric + 2× hallucination penalty)
  - storage.dynamo.write_result        (persistence)
  - instrumentation.metrics.*          (non-blocking telemetry)

Per-(prompt, provider) failures are isolated so one bad call never aborts the run.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid
from pathlib import Path
from typing import Optional, Sequence

from prompts.schema import Category, Prompt
from runner.extract import extract_with_raw
from runner.verify import verify_manifest
from scoring.models import BenchmarkResult
from scoring.rubric import score
from storage.dynamo import ensure_table, write_result
from instrumentation.metrics import (
    emit_cost,
    emit_error_rate,
    emit_throughput,
    fire_and_forget,
)

logger = logging.getLogger(__name__)

_DEFAULT_PROVIDERS = ("anthropic", "openai", "gemini")
_PROMPTS_FILE = Path(__file__).resolve().parent.parent / "prompts" / "v1.json"

# Provider → the env var holding its API key. A provider is only runnable if its key
# is present; otherwise it is skipped gracefully (same pattern as Category C / VOYGR).
_PROVIDER_KEY_ENV = {
    "anthropic": "ANTHROPIC_API_KEY",
    "openai": "OPENAI_API_KEY",
    "gemini": "GEMINI_API_KEY",
}


def _parse_providers_env() -> Optional[list[str]]:
    """Parse the optional PROVIDERS env var (comma-separated). None if unset/blank."""
    raw = os.environ.get("PROVIDERS", "").strip()
    if not raw:
        return None
    return [p.strip().lower() for p in raw.split(",") if p.strip()]


def resolve_providers(requested: Optional[Sequence[str]] = None) -> list[str]:
    """Decide which providers to actually run.

    Precedence for the candidate set:
      1. explicit ``requested`` argument, else
      2. the ``PROVIDERS`` env var (comma-separated), else
      3. all three providers (unchanged default).

    Each candidate is then filtered by API-key presence: any provider whose key env
    var is missing/blank is logged and skipped rather than failing the run — mirroring
    the Category C behaviour when ``VOYGR_API_KEY`` is absent. Unknown names are warned
    about and dropped. Order is preserved and de-duplicated.
    """
    if requested is not None:
        candidates = [p.strip().lower() for p in requested]
    else:
        candidates = _parse_providers_env() or list(_DEFAULT_PROVIDERS)

    selected: list[str] = []
    for name in candidates:
        if name not in _PROVIDER_KEY_ENV:
            logger.warning(
                "Unknown provider %r — skipping. Known providers: %s",
                name, ", ".join(_PROVIDER_KEY_ENV),
            )
            continue
        if not os.environ.get(_PROVIDER_KEY_ENV[name], "").strip():
            logger.warning(
                "%s is absent — skipping provider %r (it will not be benchmarked).",
                _PROVIDER_KEY_ENV[name], name,
            )
            continue
        if name not in selected:
            selected.append(name)
    return selected


def load_prompts(categories: set[str], path: Path = _PROMPTS_FILE) -> list[Prompt]:
    """Load v1.json and keep only the requested categories."""
    raw = json.loads(path.read_text())
    prompts = [Prompt(**p) for p in raw]
    return [p for p in prompts if p.category.value in categories]


async def _run_one(prompt: Prompt, provider: str, run_id: str) -> BenchmarkResult | None:
    try:
        manifest, raw = await extract_with_raw(prompt, provider)
        verification = await verify_manifest(manifest)
        result = score(manifest, verification, raw, prompt, run_id=run_id)
        await write_result(result)

        # Non-blocking telemetry — never gates the run.
        fire_and_forget(emit_cost(provider, result.cost_usd))
        fire_and_forget(
            emit_throughput(len(manifest.entities), category=manifest.category)
        )
        return result
    except Exception as exc:
        logger.error(
            "pipeline failed for prompt=%s provider=%s: %s",
            prompt.prompt_id, provider, exc,
        )
        fire_and_forget(emit_error_rate(provider))
        return None


async def run_benchmark(
    categories: set[str],
    providers: Optional[Sequence[str]] = None,
    run_id: str | None = None,
) -> list[BenchmarkResult]:
    """Run every (prompt × provider) pair for the given categories concurrently.

    ``providers=None`` (the default) selects all three providers, then drops any whose
    API key is absent. Pass an explicit sequence, or set the ``PROVIDERS`` env var, to
    run a subset. See ``resolve_providers``.
    """
    run_id = run_id or str(uuid.uuid4())

    selected = resolve_providers(providers)
    if not selected:
        logger.warning(
            "No runnable providers — set at least one of %s in your environment.",
            ", ".join(_PROVIDER_KEY_ENV.values()),
        )
        return []

    prompts = load_prompts(categories)
    if not prompts:
        logger.warning("No prompts found for categories %s", sorted(categories))
        return []

    await ensure_table()

    logger.info(
        "Run %s — %d prompts × %d providers %s (categories %s)",
        run_id, len(prompts), len(selected), selected, sorted(categories),
    )

    tasks = [
        _run_one(prompt, provider, run_id)
        for prompt in prompts
        for provider in selected
    ]
    results = await asyncio.gather(*tasks)
    return [r for r in results if r is not None]


def print_summary(results: list[BenchmarkResult]) -> None:
    """Human-readable run recap for the console."""
    if not results:
        print("No results — check provider API keys and service health.")
        return

    print(f"\n{'provider':<12} {'cat':<4} {'prompt':<14} {'total':>6} {'flaws':>6} {'cost$':>9}")
    print("-" * 60)
    for r in sorted(results, key=lambda r: (r.provider, r.category, r.prompt_id)):
        print(
            f"{r.provider:<12} {r.category:<4} {r.prompt_id:<14} "
            f"{r.total_score:>6.1f} {r.fatally_flawed_count:>6} {r.cost_usd:>9.5f}"
        )

    total_cost = sum(r.cost_usd for r in results)
    avg_score = sum(r.total_score for r in results) / len(results)
    caught = sum(r.voygr_caught_count for r in results)
    print("-" * 60)
    print(
        f"{len(results)} results · avg score {avg_score:.1f}/100 · "
        f"VOYGR caught {caught} · total cost ${total_cost:.4f}"
    )
