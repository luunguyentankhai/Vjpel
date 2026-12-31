"""Gateway client: model rotation, shared rate limit, retries."""

import asyncio
import time
from collections import defaultdict, deque
from typing import Any

import httpx
import openai
from openai import AsyncOpenAI
from openai.types.chat import ChatCompletion

from vjpel.config import Config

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
    """Uses all models of the gateway, because each one has its own tokens/minute limit. A task keeps its model until
    that one fails: a new model at every step rewrites the work of the one before."""

    # Shared by all tasks of this process, because the limits belong to the team key.
    limiter = RateLimiter(Config.requests_per_minute)
    # When each model may be asked again after an error.
    ready_at: defaultdict[str, float] = defaultdict(float)

    def __init__(self, base_url: str, api_key: str, model_names: str, config: Config, preferred: str = "") -> None:
        """`model_names` is comma-separated, any number of models in any order. `preferred` is used whenever it is
        ready, with or without the part before the slash."""
        self.models = [name.strip() for name in model_names.split(",") if name.strip()]
        self.model = self.models[0]
        self.preferred = next((m for m in self.models if preferred in (m, m.split("/")[-1])), None)
        self.config = config
        self.answered = False
        self.client = AsyncOpenAI(base_url=base_url, api_key=api_key, max_retries=0)

    def next_model(self) -> str:
        """The current model, or the one that is ready first while the current one rests."""
        if self.preferred and self.ready_at[self.preferred] <= time.monotonic():
            self.model = self.preferred
        if self.ready_at[self.model] > time.monotonic():
            self.model = min(self.models, key=lambda name: self.ready_at[name])
        return self.model

    async def chat(self, messages: list[dict[str, Any]], deadline: float, **params: Any) -> ChatCompletion:
        """Ask the current model. `deadline` is a time.monotonic() value. Gateway errors that survive the
        retries are raised unchanged, because track2 reruns a task only when it sees the original openai class names."""
        retries = self.config.max_retries * len(self.models)
        while True:
            await self.limiter.acquire(deadline)
            now = time.monotonic()
            model = self.next_model()
            start = max(now, self.ready_at[model])
            if deadline - start < 10:
                raise DeadlineReached
            await asyncio.sleep(start - now)
            try:
                response = await self.client.chat.completions.create(
                    model=model,
                    messages=messages,
                    timeout=min(self.config.request_timeout, deadline - start),
                    extra_body=self.config.model_params.get(model.split("/")[-1]),
                    **params,
                )
                if not response.choices or response.choices[0].message is None:
                    raise openai.APIConnectionError(message="empty answer", request=httpx.Request("POST", str(self.client.base_url)))
                self.answered = True
                return response
            except (
                openai.RateLimitError,
                openai.APIConnectionError,
                openai.InternalServerError,
                openai.NotFoundError,
                openai.PermissionDeniedError,
            ) as error:
                gone = isinstance(error, (openai.NotFoundError, openai.PermissionDeniedError))  # not for this key
                rest = self.config.model_cooldown
                self.ready_at[model] = time.monotonic() + (10 * rest if gone else rest)
                if gone and self.ready_at[self.next_model()] > time.monotonic() + rest:
                    raise  # the other models are gone as well
                if self.ready_at[self.next_model()] + 10 > deadline:
                    # A gateway error makes track2 start the task again, which would throw away the work done so far.
                    if self.answered or isinstance(error, openai.APITimeoutError):
                        raise DeadlineReached from error
                    raise
                if retries == 0:
                    raise
                retries -= 1
