"""Harness settings."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Config:
    model: str = "v-swift"
    thinking: bool = False
    temperature: float = 0.2
    max_tokens: int = 8192
    max_steps: int = 40
    time_budget: float = 540  # seconds; the task is killed at 600
    shell_timeout: int = 90
    max_output: int = 12_000  # characters kept from one tool output
    max_history: int = 90_000  # characters; v-swift and v-pro have a 64K token context
    max_images: int = 3
