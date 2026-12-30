"""Tools the model can call. To add one: write a method, then register it in Toolbox.handlers and SCHEMAS."""

import json
import shlex
import time
from dataclasses import dataclass, field
from functools import partial
from typing import Any

from harbor.environments.base import BaseEnvironment

from vjpel.web_tools import WEB_SCHEMAS, register_web_tools


@dataclass
class ToolResult:
    text: str
    image_urls: list[str] = field(default_factory=list)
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
    *WEB_SCHEMAS,
    schema(
        "view_image",
        "Xem một file ảnh trong container. PDF scan: đổi sang ảnh bằng pdftoppm hoặc read_doc trước.",
        path="đường dẫn ảnh",
    ),
    schema(
        "read_pdf",
        "Đọc PDF. Trang có chữ trả về chữ, trang scan trả về ảnh (tối đa 3 ảnh mỗi lượt).",
        path="đường dẫn PDF",
        pages='trang cần đọc: "" là tất cả, "3", hoặc "2-5"',
        mode='"auto"; dùng "image" khi chữ trích ra bị lỗi, thiếu, hoặc trang có dấu, chữ viết tay',
    ),
    schema(
        "read_excel",
        "Đọc file .xlsx kèm địa chỉ ô, công thức, ô gộp, dòng ẩn. Sau đó sửa hoặc tạo file bằng Python openpyxl.",
        path="đường dẫn file .xlsx",
        sheet='tên sheet, "" là tất cả',
        start_row='dòng bắt đầu, thường là "1"',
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
    def __init__(self, environment: BaseEnvironment, deadline: float, shell_timeout: int, max_output: int) -> None:
        self.environment = environment
        self.deadline = deadline
        self.shell_timeout = shell_timeout
        self.max_output = max_output
        from vjpel.documents import read_excel, read_pdf  # here because documents.py imports this module

        self.handlers = {
            "run_shell": self.run_shell,
            "view_image": self.view_image,
            "read_pdf": partial(read_pdf, self),
            "read_excel": partial(read_excel, self),
            "finish": self.finish,
        }
        register_web_tools(self, clip, ToolResult)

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
        # Shrinks large images when ImageMagick convert is available; falls back to raw base64.
        q = shlex.quote(path)
        command = f"(convert {q} -resize '2000x2000>' png:- 2>/dev/null || cat {q}) | base64 -w0"
        result = await self.environment.exec(command, timeout_sec=self._timeout())
        if result.return_code != 0 or not result.stdout:
            return ToolResult(f"LỖI: không đọc được ảnh {path}")
        return ToolResult(f"Ảnh {path} ở tin nhắn kế tiếp.", image_urls=[f"data:image/png;base64,{result.stdout.strip()}"])

    async def finish(self, summary: str) -> ToolResult:
        return ToolResult("Đã ghi nhận.", done=True)
