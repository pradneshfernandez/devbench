---
paths:
  - "runner/providers/**/*.py"
  - "runner/extract.py"
---

# Provider-specific rules

## Gemini (runner/providers/gemini.py)

Gemini 2.5 Flash has a token truncation bug (googleapis/python-genai #2062): internal
thinking consumes output tokens, truncating responses mid-sentence. Documented in
VOYGR's Section 4.7.

- NEVER set `max_output_tokens`. Let the model use its default maximum.
- Handle `finish_reason = "MAX_TOKENS"` — log a warning, return the partial response,
  do not raise an exception.
- Handle `RECITATION` finish reason — retry once without grounding tools.

## Claude (runner/providers/anthropic.py)

Claude wraps JSON in prose by default. Always include a system prompt instructing it
to return only valid JSON with no preamble or explanation.

Use the `anthropic` SDK, not raw HTTP.

## OpenAI (runner/providers/openai.py)

Use `response_format={"type": "json_object"}` for categories A and B. This enforces
structured output at the API level and eliminates extraction failures.

Use the `openai` SDK, not raw HTTP.

## All providers

- Each provider file must implement: `async def call(prompt: Prompt, search: bool) -> RawResponse`
- Rate limit errors: exponential backoff with jitter, max 3 retries, then raise
- All calls go through `runner/extract.py` — do not call provider clients directly
  from anywhere else in the codebase
