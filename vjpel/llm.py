"""Gateway client: model names, shared rate limit, retries."""

import asyncio
import time
from collections import deque
from typing import Any

import openai
from openai import AsyncOpenAI
from openai.types.chat import ChatCompletion

MINUTE = 60.0


class DeadlineReached(Exception):
    """Not enough time left in the task for another model call."""


class RateLimiter:
    """Sliding window over the last minute. All parallel tasks run in one process, so they share one instance."""

    def __init__(self, per_minute: int) -> None:
        self.per_minute = per_minute
        self._sent: deque[float] = deque()

    async def acquire(self, deadline: float) -> None:
        while True:
            now = time.monotonic()
            while self._sent and now - self._sent[0] >= MINUTE:
                self._sent.popleft()
            if len(self._sent) < self.per_minute:
                self._sent.append(now)
                return
            wait = MINUTE - (now - self._sent[0])
            if now + wait > deadline:
                raise DeadlineReached
            await asyncio.sleep(wait)


class LLM:
    # The team key allows 20 requests/minute over all models.
    # ponytail: counts requests only; the 200k tokens/minute limit is handled by waiting on 429.
    limiter = RateLimiter(per_minute=20)

    def __init__(self, base_url: str, api_key: str, model_names: str, timeout: float = 120, max_retries: int = 4) -> None:
        # Look models up by short name ("v-swift"), never by position: the order can change in round 2.
        self.models = {name.strip().split("/")[-1]: name.strip() for name in model_names.split(",") if name.strip()}
        self.timeout = timeout
        self.max_retries = max_retries
        self.client = AsyncOpenAI(base_url=base_url, api_key=api_key, max_retries=0)

    async def chat(
        self,
        model: str,
        messages: list[dict[str, Any]],
        deadline: float,
        *,
        thinking: bool = False,
        **params: Any,
    ) -> ChatCompletion:
        """Call one model. `deadline` is a time.monotonic() value. Gateway errors that survive the retries are
        raised unchanged, because track2 reruns a task only when it sees the original openai class names."""
        if thinking and model == "v-pro":
            params["reasoning_effort"] = "medium"
        elif thinking:
            params["extra_body"] = {"chat_template_kwargs": {"enable_thinking": True}}

        for attempt in range(self.max_retries + 1):
            await self.limiter.acquire(deadline)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise DeadlineReached
            try:
                return await self.client.chat.completions.create(
                    model=self.models[model], messages=messages, timeout=min(self.timeout, remaining), **params
                )
            except (openai.RateLimitError, openai.APIConnectionError, openai.InternalServerError) as error:
                wait = 30 if isinstance(error, openai.RateLimitError) else 5
                if attempt == self.max_retries or time.monotonic() + wait > deadline:
                    raise
                await asyncio.sleep(wait)
        raise AssertionError("unreachable")
