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
        # Rotate across available models on 429 before sleeping a full window.
        fallback_order = [model] + [m for m in ("v-swift", "v-pro", "v-flash") if m in self.models and m != model]

        for attempt in range(self.max_retries + 1):
            await self.limiter.acquire(deadline)
            remaining = deadline - time.monotonic()
            if remaining < 10:
                raise DeadlineReached
            chosen = fallback_order[attempt % len(fallback_order)]
            call_params = dict(params)
            if thinking and chosen == "v-pro":
                call_params["reasoning_effort"] = "medium"
            elif thinking:
                call_params["extra_body"] = {"chat_template_kwargs": {"enable_thinking": True}}
            try:
                return await self.client.chat.completions.create(
                    model=self.models[chosen], messages=messages, timeout=min(self.timeout, remaining), **call_params
                )
            except (openai.RateLimitError, openai.APIConnectionError, openai.InternalServerError) as error:
                if isinstance(error, openai.RateLimitError):
                    wait = 2 if attempt + 1 < len(fallback_order) else 30
                else:
                    wait = 5
                if time.monotonic() + wait > deadline:
                    if isinstance(error, openai.APITimeoutError):
                        raise DeadlineReached from error
                    raise
                if attempt == self.max_retries:
                    raise
                await asyncio.sleep(wait)
        raise AssertionError("unreachable")
