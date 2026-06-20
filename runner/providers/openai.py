import asyncio
import os
import random
import time

import openai

from prompts.schema import Category, Prompt
from runner.models import RawResponse


def _make_client() -> openai.AsyncOpenAI:
    return openai.AsyncOpenAI(api_key=os.environ.get("OPENAI_API_KEY", ""))


async def call(prompt: Prompt, search: bool = False) -> RawResponse:
    async def _attempt() -> RawResponse:
        t0 = time.monotonic()
        client = _make_client()
        kwargs: dict = dict(
            model=os.environ.get("OPENAI_MODEL", "gpt-4o"),
            messages=[{"role": "user", "content": prompt.text}],
        )
        if prompt.category in (Category.A, Category.B):
            kwargs["response_format"] = {"type": "json_object"}

        response = await client.chat.completions.create(**kwargs)
        latency_ms = (time.monotonic() - t0) * 1000
        choice = response.choices[0]

        return RawResponse(
            provider="openai",
            prompt_id=prompt.prompt_id,
            content=choice.message.content or "",
            input_tokens=response.usage.prompt_tokens if response.usage else 0,
            output_tokens=response.usage.completion_tokens if response.usage else 0,
            finish_reason=choice.finish_reason or "stop",
            latency_ms=latency_ms,
        )

    return await _with_retry(_attempt)


async def _with_retry(coro_fn, max_retries: int = 3) -> RawResponse:
    for attempt in range(max_retries + 1):
        try:
            return await coro_fn()
        except openai.RateLimitError:
            if attempt == max_retries:
                raise
            await asyncio.sleep((2 ** attempt) + random.uniform(0, 1))
    raise RuntimeError("unreachable")
