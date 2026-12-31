"""The tools one task offers to the model.

To add one: write the method, list it in Toolbox, describe it in schemas.json."""

import ast
import json
import re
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
    # never reasons and repeats its last step.
    COMMON: dict[str, Any] = FILE["common"]
    # Arguments that the model writes for itself. They stay in the conversation, `parse` removes them.
    NOTES = (*COMMON, "seen")
    # Other names that models use for the tools and their arguments.
    TOOL_NAMES = {
        **dict.fromkeys(("bash", "shell", "run", "execute", "run_command", "execute_command"), "run_shell"),
        "read_file": "read_doc",
    }
    ARGUMENT_NAMES = {
        **dict.fromkeys(("file_path", "filepath", "file", "filename"), "path"),
        **dict.fromkeys(("body", "payload"), "data"),
        "cmd": "command",
        "page": "pages",
    }
    WRAPPERS = ("arguments", "parameters", "input")  # keys that hold the arguments of a call
    LOOP_WINDOW = 8  # recent calls compared to find a loop, also one that alternates between a few calls

    def __init__(self, container: Container, session_path: str, screen: Screen | None = None) -> None:
        """Tasks with a screen get no web tools: the rules require doing them through the screen."""
        self.container = container
        self.screen = screen
        self.desktop = DesktopTools(container, screen) if screen else None
        self.documents = DocumentTools(container)
        tools = [self.run_shell, self.documents.read_doc, self.documents.view_image]
        if self.desktop:
            self.guide = DesktopTools.PROMPT
            tools += [self.desktop.computer_action]
        else:
            web = WebTools(container, session_path)
            self.guide = web.guide
            tools += [web.web_get, web.web_post]
        self.handlers = {tool.__name__: tool for tool in [*tools, self.finish]}
        self.checked = False  # whether `finish` has looked at the result files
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
        name = name.split(".")[-1].strip()  # functions.run_shell
        name = self.TOOL_NAMES.get(name, name)
        handler = self.handlers.get(name)
        if handler is None:
            return ToolResult(f"LỖI: không có công cụ {name!r}, chỉ có {', '.join(self.handlers)}")
        values: dict[str, Any] = {}
        try:
            values, unknown = self.parse(name, arguments)
            result = await handler(**values)
            if unknown:
                result.text += f"\nBỎ QUA tham số không có: {', '.join(unknown)}"
        except Exception as error:
            result = ToolResult(self.container.clip(f"LỖI: {type(error).__name__}: {error}"))
        current = (name, values, result.text, list(result.image_urls))
        # A long output seen before counts too: weak models print the same file again with another command.
        self.repeats = sum(old == current or len(result.text) > 300 and old[2:] == current[2:] for old in self._recent)
        self._recent.append(current)
        if self.repeats:
            advice = "Đã biết kết quả này rồi: phải làm cách khác hoặc sang việc tiếp theo."
            result.text += f"\nLẶP LẠI {self.repeats} lần, kết quả không đổi. {advice}"
        return result

    @staticmethod
    def decode(arguments: str) -> dict[str, Any]:
        """The arguments as a dict, also from JSON with small mistakes."""
        text = re.sub(r"^\s*```\w*\s*|\s*```\s*$", "", arguments) or "{}"
        escaped = re.sub(r"\\(.)", lambda m: m[0] if m[1] in '"\\/bfnrtu' else "\\" + m[0], text)  # \d -> \\d
        # Line breaks inside strings; also a bad escape; also single quotes, True, a comma at the end.
        lenient = json.JSONDecoder(strict=False).decode
        for load, source in ((lenient, text), (lenient, escaped), (ast.literal_eval, text)):
            try:
                values = load(source)
                break
            except (ValueError, SyntaxError):
                continue
        else:
            raise ValueError("đối số không phải JSON hợp lệ. Nếu bị cắt vì quá dài thì ghi file thành nhiều phần ngắn")
        if isinstance(values, str):
            return Toolbox.decode(values)
        if not isinstance(values, dict):
            raise ValueError("đối số phải là một object JSON")
        return values

    def calls_in_text(self, text: str) -> list[dict[str, Any]]:
        """Tool calls that a model wrote as text, between <tool_call> tags or in a code fence."""
        calls = []
        for match in re.finditer(r"<tool_call>(.*?)</tool_call>|```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL):
            try:
                call = self.decode(match[1] or match[2])
            except ValueError:
                continue
            arguments = next((call[key] for key in self.WRAPPERS if key in call), None)
            if call.get("name") in self.handlers and arguments is not None:
                function = {"name": call["name"], "arguments": json.dumps(arguments, ensure_ascii=False)}
                calls.append({"id": "", "type": "function", "function": function})
        return calls

    def parse(self, name: str, arguments: str) -> tuple[dict[str, Any], list[str]]:
        """The arguments for a tool, and the names of those that it does not have. Models often send a list or an
        object as a JSON string inside the JSON."""
        function = next(s["function"] for s in self.schemas if s["function"]["name"] == name)
        properties = function["parameters"]["properties"]
        values = self.decode(arguments)
        for key in self.NOTES:
            values.pop(key, None)
        if len(values) == 1 and (wrapper := next(iter(values))) in self.WRAPPERS:
            values = self.decode(json.dumps(values[wrapper]))
        if "actions" in properties and "actions" not in values and values:
            values = {"actions": [values]}  # one action without the list
        values = {
            key if key in properties else self.ARGUMENT_NAMES.get(key, key): value
            for key, value in values.items()
            if value is not None
        }
        unknown = [key for key in values if key not in properties]
        for key in unknown:
            del values[key]
        for key, value in values.items():
            if isinstance(value, str) and properties.get(key, {}).get("type") in ("array", "object"):
                values[key] = json.loads(value)
        return values, unknown

    async def run_shell(self, command: str) -> ToolResult:
        if self.screen and self.screen.is_bypass(command):
            return ToolResult(
                "KHÔNG CHẠY: bài này phải làm trên màn hình, dùng `computer_action`. Mọi lệnh tải trang (curl, urllib, "
                "requests...) đều bị chặn, đừng thử lại. Đọc số liệu trên ảnh rồi ghi ngay vào `/tmp/notes.json`."
            )
        result = await self.container.exec(command)
        output = f"{result.stdout or ''}{result.stderr or ''}"
        text = f"[exit {result.return_code}]\n{self.container.clip(output)}"
        if result.return_code in (124, 137):  # from `timeout` in Container.exec
            text += (
                "\nQUÁ GIỜ: lệnh đã bị dừng giữa chừng, file nó ghi có thể dở dang. Việc dài thì chạy song song "
                "(ThreadPoolExecutor), lưu dần kết quả, hoặc chạy nền bằng `nohup ... > /tmp/log 2>&1 &`."
            )
        return ToolResult(text)

    async def finish(self, summary: str = "") -> ToolResult:
        if not self.checked:  # once only: the task may want such a file
            self.checked = True
            found, images = "", []
            try:
                found = (await self.container.helper("check_output.py", "/app/output")).strip()
                images = [await self.desktop.look()] if self.desktop else []
            except Exception:  # a check that fails must not keep the task from ending
                pass
            advice = []
            if found:
                advice.append(f"File kết quả có chỗ đáng ngờ:\n{found}\nSửa lại, hoặc nếu đề muốn vậy thì bỏ qua.")
            if images:  # models report work that they never did on the screen
                advice.append(
                    "Bài màn hình được chấm theo dữ liệu trên phần mềm, ghi trong file báo cáo thôi là CHƯA làm. Ảnh hiện "
                    "tại ở tin nhắn kế tiếp. Mở lại danh sách, xem TỪNG bản ghi phải xử lý đã đổi trạng thái hoặc đã lưu "
                    "chưa; cái nào chưa thì mở ra làm nốt, rồi sửa file báo cáo cho khớp."
                )
            if advice:
                return ToolResult("\n".join(["CHƯA KẾT THÚC.", *advice, "Đúng hết rồi thì gọi finish lần nữa."]), images)
        return ToolResult("Đã ghi nhận.", done=True)
