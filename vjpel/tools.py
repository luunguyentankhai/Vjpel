"""Tools the model can call. To add one: write a method, then register it in Toolbox.handlers and SCHEMAS."""

import json
import shlex
import time
from dataclasses import dataclass
from typing import Any

from harbor.environments.base import BaseEnvironment

from vjpel.computer_use.desktop import (
    action_gui,
    action_x11,
    screenshot_gui,
    screenshot_x11,
)


@dataclass
class ToolResult:
    text: str
    image_url: str | None = None
    done: bool = False


def schema(name: str, description: str, **params: str) -> dict[str, Any]:
    """Declare a tool whose parameters are all required strings."""
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": {key: {"type": "string", "description": text} for key, text in params.items()},
                "required": list(params),
            },
        },
    }


SCHEMAS = [
    schema("run_shell", "Chạy một lệnh bash trong container của bài thi.", command="lệnh bash"),
    schema("computer_screenshot", "Chụp ảnh desktop hiện tại."),
    schema(
        "computer_action",
        "Thực hiện một action UI. action là JSON object dạng chuỗi, ví dụ "
        '\'{"action":"click","x":100,"y":200}\'.',
        action="JSON action cần thực hiện",
    ),
    schema(
        "view_image",
        "Xem một file ảnh trong container. PDF scan: đổi sang ảnh bằng pdftoppm trước.",
        path="đường dẫn ảnh",
    ),
    schema("finish", "Kết thúc bài. Chỉ gọi khi đã mở lại kết quả và kiểm tra đủ.", summary="đã làm và đã kiểm những gì"),
]


def clip(text: str, limit: int) -> str:
    """Keep the head and the tail of a long output."""
    if len(text) <= limit:
        return text
    half = limit // 2
    return f"{text[:half]}\n...[cắt {len(text) - limit} ký tự]...\n{text[-half:]}"


class Toolbox:
    def __init__(
        self,
        environment: BaseEnvironment,
        deadline: float,
        shell_timeout: int,
        max_output: int,
        desktop_backend: str | None = None,
    ) -> None:
        self.environment = environment
        self.deadline = deadline
        self.shell_timeout = shell_timeout
        self.max_output = max_output
        if desktop_backend not in {None, "x11", "gui"}:
            raise ValueError(f"Desktop backend không hỗ trợ: {desktop_backend!r}")
        self.desktop_backend = desktop_backend
        self.handlers = {"run_shell": self.run_shell, "view_image": self.view_image, "finish": self.finish}

    async def call(self, name: str, arguments: str) -> ToolResult:
        """Run one tool call. Errors go back to the model as text so that it can correct itself."""
        handler = self.handlers.get(name)
        if handler is None:
            return ToolResult(f"LỖI: không có công cụ {name!r}")
        try:
            return await handler(**json.loads(arguments))
        except Exception as error:
            return ToolResult(clip(f"LỖI: {type(error).__name__}: {error}", self.max_output))

    def _timeout(self) -> int:
        return max(1, min(self.shell_timeout, int(self.deadline - time.monotonic())))

    async def run_shell(self, command: str) -> ToolResult:
        result = await self.environment.exec(command, timeout_sec=self._timeout())
        output = f"{result.stdout or ''}{result.stderr or ''}"
        return ToolResult(f"[exit {result.return_code}]\n{clip(output, self.max_output)}")

    async def view_image(self, path: str) -> ToolResult:
        # Shrinks large images: the gateway charges about 1 token per 1024 pixels.
        command = f"set -o pipefail; convert {shlex.quote(path)} -resize '1600x1600>' png:- 2>/dev/null | base64 -w0"
        result = await self.environment.exec(command, timeout_sec=self._timeout())
        if result.return_code != 0 or not result.stdout:
            return ToolResult(f"LỖI: không đọc được ảnh {path}")
        return ToolResult(f"Ảnh {path} ở tin nhắn kế tiếp.", image_url=f"data:image/png;base64,{result.stdout.strip()}")

    async def finish(self, summary: str) -> ToolResult:
        return ToolResult("Đã ghi nhận.", done=True)
