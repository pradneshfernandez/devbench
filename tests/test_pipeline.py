"""
Provider-selection tests for runner/pipeline.py.

resolve_providers() decides which providers to run from (1) an explicit argument,
(2) the PROVIDERS env var, or (3) the default of all three — then drops any whose API
key is absent, mirroring the Category C graceful-skip pattern. All offline; no network.
"""
import pytest

from runner import pipeline
from runner.pipeline import resolve_providers

_ALL_KEYS = {
    "ANTHROPIC_API_KEY": "a",
    "OPENAI_API_KEY": "o",
    "GEMINI_API_KEY": "g",
}


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    """Start each test with no provider keys and no PROVIDERS override."""
    for var in (*_ALL_KEYS, "PROVIDERS"):
        monkeypatch.delenv(var, raising=False)


def _set_keys(monkeypatch, *providers):
    keymap = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY", "gemini": "GEMINI_API_KEY"}
    for p in providers:
        monkeypatch.setenv(keymap[p], "test-key")


# ---------------------------------------------------------------------------
# Default behaviour (no PROVIDERS) — must be unchanged for fully-keyed setups
# ---------------------------------------------------------------------------

def test_all_keys_present_yields_all_three(monkeypatch):
    _set_keys(monkeypatch, "anthropic", "openai", "gemini")
    assert resolve_providers() == ["anthropic", "openai", "gemini"]


def test_no_keys_yields_empty(monkeypatch):
    assert resolve_providers() == []


# ---------------------------------------------------------------------------
# Graceful skip — the Gemini-only case the user needs
# ---------------------------------------------------------------------------

def test_only_gemini_key_runs_only_gemini(monkeypatch):
    _set_keys(monkeypatch, "gemini")
    assert resolve_providers() == ["gemini"]


def test_partial_keys_skips_missing(monkeypatch):
    _set_keys(monkeypatch, "anthropic", "gemini")  # no openai
    assert resolve_providers() == ["anthropic", "gemini"]


# ---------------------------------------------------------------------------
# PROVIDERS env var override
# ---------------------------------------------------------------------------

def test_providers_env_restricts_set(monkeypatch):
    _set_keys(monkeypatch, "anthropic", "openai", "gemini")
    monkeypatch.setenv("PROVIDERS", "gemini")
    assert resolve_providers() == ["gemini"]


def test_providers_env_is_case_and_space_insensitive(monkeypatch):
    _set_keys(monkeypatch, "openai", "gemini")
    monkeypatch.setenv("PROVIDERS", " Gemini , OpenAI ")
    assert resolve_providers() == ["gemini", "openai"]


def test_providers_env_still_filtered_by_key(monkeypatch):
    # Asks for openai+gemini but only gemini key present → openai skipped.
    _set_keys(monkeypatch, "gemini")
    monkeypatch.setenv("PROVIDERS", "openai,gemini")
    assert resolve_providers() == ["gemini"]


# ---------------------------------------------------------------------------
# Explicit argument takes precedence over env
# ---------------------------------------------------------------------------

def test_explicit_argument_wins_over_env(monkeypatch):
    _set_keys(monkeypatch, "anthropic", "gemini")
    monkeypatch.setenv("PROVIDERS", "anthropic")
    assert resolve_providers(["gemini"]) == ["gemini"]


# ---------------------------------------------------------------------------
# Robustness — unknown names and duplicates
# ---------------------------------------------------------------------------

def test_unknown_provider_dropped(monkeypatch):
    _set_keys(monkeypatch, "gemini")
    monkeypatch.setenv("PROVIDERS", "gemini,bard")
    assert resolve_providers() == ["gemini"]


def test_duplicates_collapsed(monkeypatch):
    _set_keys(monkeypatch, "gemini")
    assert resolve_providers(["gemini", "gemini"]) == ["gemini"]


# ---------------------------------------------------------------------------
# run_benchmark returns empty (no crash) when nothing is runnable
# ---------------------------------------------------------------------------

async def test_run_benchmark_no_providers_returns_empty(monkeypatch):
    # No keys set → resolve to nothing → must not touch DynamoDB or raise.
    async def _boom():
        raise AssertionError("ensure_table must not be called when no providers run")

    monkeypatch.setattr(pipeline, "ensure_table", _boom)
    results = await pipeline.run_benchmark(categories={"A", "B"})
    assert results == []
