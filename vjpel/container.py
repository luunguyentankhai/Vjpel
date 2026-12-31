"""The task container as the tools see it: run commands, fetch images, call the uploaded helper scripts."""

import shlex
import time
from dataclasses import dataclass, field
from pathlib import Path

from harbor.environments.base import BaseEnvironment, ExecResult


class CommandError(Exception):
    """A command in the task container failed. The message goes back to the model."""


@dataclass
class ToolResult:
    text: str
    image_urls: list[str] = field(default_factory=list)
    done: bool = False


class Container:
    SOURCE = Path(__file__).with_name("in_container")
    TARGET = "/tmp/vjpel"

    def __init__(self, environment: BaseEnvironment, deadline: float, shell_timeout: int, max_output: int) -> None:
        self.environment = environment
        self.deadline = deadline
        self.shell_timeout = shell_timeout
        self.max_output = max_output

    @classmethod
    async def install(cls, environment: BaseEnvironment) -> None:
        """Upload the helper scripts and openpyxl. Round 2 tasks have no network, so nothing may come from PyPI."""
        await environment.exec(f"mkdir -p {cls.TARGET}", timeout_sec=30)
        for file in sorted(cls.SOURCE.iterdir()):
            if file.is_file():
                await environment.upload_file(file, f"{cls.TARGET}/{file.name}")
        # A failure here is not fatal: only Excel files need the package.
        await environment.exec(
            "pip install -q --no-index --no-deps --break-system-packages --root-user-action=ignore "
            f"{cls.TARGET}/*.whl",
            timeout_sec=60,
        )

    async def exec(self, command: str) -> ExecResult:
        timeout = max(1, min(self.shell_timeout, int(self.deadline - time.monotonic())))
        # `timeout` ends the command inside the container and keeps what it printed. The limit of the environment only
        # stops waiting: the old command would run on and could overwrite the files of the next one.
        command = f"timeout -k 2 {timeout} bash -c {shlex.quote(command)}"
        return await self.environment.exec(command, timeout_sec=timeout + 5)

    async def run(self, command: str) -> str:
        """Return stdout, or raise with everything the command printed."""
        result = await self.exec(command)
        if result.return_code != 0:
            output = f"{result.stderr or ''}{result.stdout or ''}".strip()
            raise CommandError(output or f"exit {result.return_code}")
        return result.stdout or ""

    async def helper(self, script: str, *args: object) -> str:
        """Run one of the scripts in in_container/."""
        return await self.run(shlex.join(["python3", f"{self.TARGET}/{script}", *map(str, args)]))

    async def image(self, command: str) -> str:
        """Run a command that writes a PNG to stdout and return it as a data URL."""
        encoded = (await self.run(f"set -o pipefail; {command} | base64 -w0")).strip()
        if not encoded:
            raise CommandError("ảnh rỗng")
        return f"data:image/png;base64,{encoded}"

    def clip(self, text: str) -> str:
        """Keep the head and the tail of a long output."""
        if len(text) <= self.max_output:
            return text
        half = self.max_output // 2
        return f"{text[:half]}\n...[cắt {len(text) - self.max_output} ký tự]...\n{text[-half:]}"
