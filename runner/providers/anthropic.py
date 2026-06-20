import asyncio
import os
import random
import time

import anthropic

from prompts.schema import Prompt
from runner.models import RawResponse

_SYSTEM_PROMPT = (
    "You are a geospatial data API. Return ONLY valid JSON — no preamble, "
    "explanation, or markdown fences. No text before or after the JSON."
)

_SEARCH_TOOL = {"type": "web_search_20250305", "name": "web_search"}


def _make_client() -> anthropic.AsyncAnthropic:
    return anthropic.AsyncAnthropic(api_key=os.environ.get("ANTHROPIC_API_KEY", ""))


async def call(prompt: Prompt, search: bool = False) -> RawResponse:
    async def _attempt() -> RawResponse:
        t0 = time.monotonic()
        client = _make_client()
        kwargs: dict = dict(
            model=os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-4-6"),
            max_tokens=4096,
            system=_SYSTEM_PROMPT,
            messages=[{"role": "user", "content": prompt.text}],
        )
        if search:
            kwargs["tools"] = [_SEARCH_TOOL]

        response = await client.messages.create(**kwargs)
        latency_ms = (time.monotonic() - t0) * 1000

        content = "".join(
            block.text for block in response.content if hasattr(block, "text")
        )
        return RawResponse(
            provider="anthropic",
            prompt_id=prompt.prompt_id,
            content=content,
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
            finish_reason=response.stop_reason or "stop",
            latency_ms=latency_ms,
        )

    return await _with_retry(_attempt)


async def _with_retry(coro_fn, max_retries: int = 3) -> RawResponse:
    for attempt in range(max_retries + 1):
        try:
            return await coro_fn()
        except anthropic.RateLimitError:
            if attempt == max_retries:
                raise
            await asyncio.sleep((2 ** attempt) + random.uniform(0, 1))
    raise RuntimeError("unreachable")
