import asyncio
import logging
import os
import random
import time

from google import genai
from google.genai import types

from prompts.schema import Prompt
from runner.models import RawResponse

logger = logging.getLogger(__name__)

_DEFAULT_MODEL = "gemini-2.5-flash"


def _make_client() -> genai.Client:
    return genai.Client(api_key=os.environ.get("GEMINI_API_KEY", ""))


def _make_config(search: bool) -> types.GenerateContentConfig | None:
    if not search:
        return None
    return types.GenerateContentConfig(
        tools=[types.Tool(google_search=types.GoogleSearch())]
    )


async def call(prompt: Prompt, search: bool = False) -> RawResponse:
    raw = await _call_once(prompt, search=search)

    # RECITATION: retry once without grounding tools
    if raw.finish_reason == "RECITATION":
        logger.warning(
            "prompt=%s Gemini RECITATION — retrying without grounding", prompt.prompt_id
        )
        raw = await _call_once(prompt, search=False)

    return raw


async def _call_once(prompt: Prompt, search: bool) -> RawResponse:
    async def _attempt() -> RawResponse:
        t0 = time.monotonic()
        client = _make_client()
        model = os.environ.get("GEMINI_MODEL", _DEFAULT_MODEL)
        config = _make_config(search)

        response = await client.aio.models.generate_content(
            model=model,
            contents=prompt.text,
            config=config,
        )
        latency_ms = (time.monotonic() - t0) * 1000

        candidate = response.candidates[0] if response.candidates else None
        finish_reason = "stop"
        content = ""

        if candidate:
            finish_reason = candidate.finish_reason.name if candidate.finish_reason else "stop"
            try:
                content = response.text
            except (ValueError, AttributeError):
                content = "".join(
                    part.text
                    for part in candidate.content.parts
                    if hasattr(part, "text")
                )

        if finish_reason == "MAX_TOKENS":
            logger.warning(
                "prompt=%s Gemini MAX_TOKENS — returning partial response", prompt.prompt_id
            )

        usage = getattr(response, "usage_metadata", None)
        return RawResponse(
            provider="gemini",
            prompt_id=prompt.prompt_id,
            content=content,
            input_tokens=getattr(usage, "prompt_token_count", 0) or 0,
            output_tokens=getattr(usage, "candidates_token_count", 0) or 0,
            finish_reason=finish_reason,
            latency_ms=latency_ms,
        )

    return await _with_retry(_attempt)


async def _with_retry(coro_fn, max_retries: int = 3) -> RawResponse:
    from google.api_core.exceptions import ResourceExhausted

    for attempt in range(max_retries + 1):
        try:
            return await coro_fn()
        except ResourceExhausted:
            if attempt == max_retries:
                raise
            await asyncio.sleep((2 ** attempt) + random.uniform(0, 1))
    raise RuntimeError("unreachable")
