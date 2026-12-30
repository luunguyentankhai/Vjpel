"""Tools the model can call. To add one: write a method, then register it in Toolbox.handlers and SCHEMAS."""

import json
import shlex
import time
from dataclasses import dataclass, field
from functools import partial
from typing import Any

from harbor.environments.base import BaseEnvironment

from vjpel.computer_use.desktop import (
    action_gui,
    action_x11,
    screenshot_gui,
    screenshot_x11,
)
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
    schema("computer_screenshot", "Chụp ảnh desktop hiện tại."),
    schema(
        "computer_action",
        "Thực hiện một action UI. action là JSON object dạng chuỗi, ví dụ "
        '\'{"action":"click","x":100,"y":200}\'.',
        action="JSON action cần thực hiện",
    ),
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
        from vjpel.documents import read_excel, read_pdf  # here because documents.py imports this module

        self.handlers = {
            "run_shell": self.run_shell,
            "view_image": self.view_image,
            "read_pdf": partial(read_pdf, self),
            "read_excel": partial(read_excel, self),
            "computer_screenshot": self.computer_screenshot,
            "computer_action": self.computer_action,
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

    async def computer_screenshot(self, action: Any = None, **arguments: Any) -> ToolResult:
        """Accept common redundant screenshot arguments without masking other mistakes."""
        if action is not None:
            if isinstance(action, str):
                if action != "screenshot":
                    try:
                        decoded = json.loads(action)
                    except json.JSONDecodeError:
                        decoded = None
                    if decoded != {"action": "screenshot"}:
                        description = action.casefold()
                        if not any(word in description for word in ("screenshot", "screen capture", "chụp màn hình")):
                            raise ValueError(
                                'computer_screenshot chỉ chụp màn hình; hãy dùng computer_action cho click/type/key.'
                            )
            else:
                raise ValueError('computer_screenshot nhận action là chuỗi "screenshot" hoặc JSON tương ứng.')

        unexpected = set(arguments) - {"x", "y"}
        if unexpected:
            names = ", ".join(sorted(unexpected))
            raise ValueError(f"computer_screenshot không hỗ trợ tham số: {names}.")
        for coordinate in ("x", "y"):
            value = arguments.get(coordinate)
            if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))):
                raise ValueError(f"computer_screenshot không dùng tọa độ {coordinate}; hãy truyền số vào computer_action.")

        if self.desktop_backend is None:
            return ToolResult("LỖI: task này không khai báo desktop backend.")

        timeout_sec = self._timeout()
        if self.desktop_backend == "x11":
            image_url = await screenshot_x11(self.environment, timeout_sec)
        else:
            image_url = await screenshot_gui(self.environment, timeout_sec)

        return ToolResult(
            f"Đã chụp màn hình bằng backend {self.desktop_backend}.",
            image_urls=[image_url],
        )

    async def computer_action(self, action: Any = None, **arguments: Any) -> ToolResult:
        if self.desktop_backend is None:
            return ToolResult("LỖI: task này không khai báo desktop backend.")

        if isinstance(action, dict):
            action_data = dict(action)
            action_data.update(arguments)
        elif isinstance(action, str):
            try:
                action_data = json.loads(action)
            except json.JSONDecodeError:
                action_data = {"action": action, **arguments}
            else:
                if isinstance(action_data, str):
                    try:
                        action_data = json.loads(action_data)
                    except json.JSONDecodeError as error:
                        raise ValueError("action chứa JSON lồng không hợp lệ") from error
                if not isinstance(action_data, dict):
                    raise ValueError("action phải là JSON object hoặc tên thao tác như click")
                if arguments:
                    action_data.update(arguments)
        elif action is None and "type" in arguments:
            action_data = dict(arguments)
            action_data["action"] = action_data.pop("type")
        elif action is None and {"x", "y"}.issubset(arguments):
            action_data = {"action": "click", **arguments}
        else:
            raise ValueError("computer_action cần action hoặc cặp tọa độ x/y để click")

        if "type" in action_data and "action" not in action_data:
            action_data["action"] = action_data.pop("type")
        if not isinstance(action_data.get("action"), str):
            raise ValueError("action.action phải là tên thao tác như click, type hoặc key")

        timeout_sec = self._timeout()
        if self.desktop_backend == "x11":
            result = await action_x11(self.environment, action_data, timeout_sec)
        else:
            result = await action_gui(self.environment, action_data, timeout_sec)

        return ToolResult(result)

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
