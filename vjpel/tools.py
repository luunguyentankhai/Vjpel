"""The tools one task offers to the model.

To add one: write the method, list it in Toolbox, describe it in schemas.json."""

import json
from collections import deque
from pathlib import Path
from typing import Any

from vjpel.computer_use.desktop import DesktopTools, Screen
from vjpel.container import Container, ToolResult
from vjpel.documents import DocumentTools
from vjpel.web_tools import WebTools


class Toolbox:
    FILE = json.loads(Path(__file__).with_name("schemas.json").read_text(encoding="utf-8"))
    SCHEMAS: list[dict[str, Any]] = FILE["tools"]
    # Arguments that every tool takes. A forced tool call leaves no room for text, so without `thought` the model
    # never reasons and repeats its last step. It is for the model only: `parse` removes it.
    COMMON: dict[str, Any] = FILE["common"]
    LOOP_WINDOW = 8  # recent calls compared to find a loop, also one that alternates between a few calls

    def __init__(self, container: Container, session_path: str, screen: Screen | None = None) -> None:
        """Tasks with a screen get no web tools: the rules require doing them through the screen."""
        self.container = container
        self.screen = screen
        self.documents = DocumentTools(container)
        tools = [self.run_shell, self.documents.read_doc, self.documents.view_image]
        if screen:
            self.guide = DesktopTools.PROMPT
            desktop = DesktopTools(container, screen)
            tools += [desktop.computer_action]
        else:
            web = WebTools(container, session_path)
            self.guide = web.guide
            tools += [web.web_get, web.web_post]
        self.handlers = {tool.__name__: tool for tool in [*tools, self.finish]}
        self.repeats = 0  # how many recent calls were the same as the last one, with the same result
        self._recent: deque[tuple[str, dict[str, Any], str, list[str]]] = deque(maxlen=self.LOOP_WINDOW)
        self.schemas = [self.with_common(s) for s in self.SCHEMAS if s["function"]["name"] in self.handlers]

    @classmethod
    def with_common(cls, schema: dict[str, Any]) -> dict[str, Any]:
        function = schema["function"]
        parameters = function["parameters"]
        # First in the list, because models write the arguments in this order.
        properties = {**cls.COMMON, **parameters["properties"]}
        required = [*cls.COMMON, *parameters.get("required", [])]
        parameters = {**parameters, "properties": properties, "required": required}
        return {**schema, "function": {**function, "parameters": parameters}}

    async def call(self, name: str, arguments: str) -> ToolResult:
        """Run one tool call. Errors go back to the model as text so that it can correct itself."""
        handler = self.handlers.get(name)
        if handler is None:
            return ToolResult(f"LỖI: không có công cụ {name!r}, chỉ có {', '.join(self.handlers)}")
        values: dict[str, Any] = {}
        try:
            values = self.parse(name, arguments)
            result = await handler(**values)
        except Exception as error:
            result = ToolResult(self.container.clip(f"LỖI: {type(error).__name__}: {error}"))
        current = (name, values, result.text, list(result.image_urls))
        self.repeats = self._recent.count(current)
        self._recent.append(current)
        if self.repeats:
            advice = "Phải làm cách khác hoặc sang việc tiếp theo."
            result.text += f"\nLẶP LẠI {self.repeats} lần y hệt, kết quả không đổi. {advice}"
        return result

    def parse(self, name: str, arguments: str) -> dict[str, Any]:
        """Decode the arguments. Models often send a list or an object as a JSON string inside the JSON."""
        function = next(s["function"] for s in self.schemas if s["function"]["name"] == name)
        properties = function["parameters"]["properties"]
        values = json.loads(arguments or "{}")
        for key in self.COMMON:
            values.pop(key, None)
        for key, value in values.items():
            if isinstance(value, str) and properties.get(key, {}).get("type") in ("array", "object"):
                values[key] = json.loads(value)
        return values

    async def run_shell(self, command: str) -> ToolResult:
        if self.screen and self.screen.is_bypass(command):
            return ToolResult("KHÔNG CHẠY: bài này phải làm trên màn hình, dùng `computer_action`.")
        result = await self.container.exec(command)
        output = f"{result.stdout or ''}{result.stderr or ''}"
        return ToolResult(f"[exit {result.return_code}]\n{self.container.clip(output)}")

    async def finish(self, summary: str = "") -> ToolResult:
        return ToolResult("Đã ghi nhận.", done=True)
