"""Harness settings. Addresses, keys and model names come from the task text and the environment, not from here."""

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Config:
    # Extra request fields per model, e.g. {"v-pro": {"reasoning_effort": "medium"}} to turn reasoning on.
    model_params: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Model for all other tasks. Named here because round 2 lists the models in another order than round 1.
    main_model: str = "v-swift"
    # Model for tasks with a screen, used whenever it is not resting. The most precise one in our click test: largest
    # error 2 of 1000, against 10 and 22. Ignored when the gateway has no such model.
    screen_model: str = "v-pro"
    temperature: float = 0.2
    max_tokens: int = 8192
    requests_per_minute: int = 20  # round 1: per team key, over all models; round 2: 30 per task
    request_timeout: float = 120
    max_retries: int = 8  # per model
    model_cooldown: float = 30  # seconds a model rests after an error
    max_steps: int = 65
    time_budget: float = 540  # seconds; the task is killed at 600
    # Seconds or steps left when the model is told to save its result.
    warning_time: float = 120
    warning_steps: int = 15
    shell_timeout: int = 90
    max_output: int = 12_000  # characters kept from one tool output
    # Characters. Bounded by the tokens/minute shared by parallel tasks, not only by the 64K token context.
    max_history: int = 40_000
    max_turn: int = 20_000  # characters of results in one turn; further calls of that turn wait for the next one
    max_images: int = 3
    session_path: str = "/app/.session"  # cookie of the task's web sites
