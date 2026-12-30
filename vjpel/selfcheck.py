"""Offline check of the harness loop with a fake model and a fake container. Run: make check"""

import asyncio
import json
import os
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from harbor.environments.base import ExecResult
from harbor.models.agent.context import AgentContext
from openai.types.chat import ChatCompletion

from vjpel.agent import VjpelAgent, trim_history
from vjpel.computer_use.desktop import action_gui, detect_desktop_backend
from vjpel.llm import LLM
from vjpel.tools import Toolbox
from vjpel.web_helper import PageParser, WebClient
from vjpel.web_tools import WEB_SCHEMAS


def reply(step: int, *calls: tuple[str, str]) -> ChatCompletion:
    tool_calls = [
        {"id": f"c{step}-{i}", "type": "function", "function": {"name": name, "arguments": arguments}}
        for i, (name, arguments) in enumerate(calls)
    ]
    message = {"role": "assistant", "content": None, "tool_calls": tool_calls or None}
    return ChatCompletion.model_validate(
        {
            "id": f"r{step}",
            "object": "chat.completion",
            "created": 0,
            "model": "fake",
            "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 1, "total_tokens": 11},
        }
    )


class FakeEnvironment:
    def __init__(self) -> None:
        self.uploaded: list[tuple[Path, str]] = []

    async def upload_file(self, source_path: Path, target_path: str) -> None:
        self.uploaded.append((Path(source_path), target_path))

    async def exec(self, command: str, timeout_sec: int | None = None) -> ExecResult:
        if "base64" in command:
            return ExecResult(stdout="aGk=", return_code=0)
        if "_wh.py web_get" in command:
            return ExecResult(stdout="STATUS: 200\nURL: http://shop.local:8080/admin", return_code=0)
        if "_wh.py web_post" in command:
            return ExecResult(stdout="STATUS: 200\nOK", return_code=0)
        if "_wh.py read_doc" in command:
            return ExecResult(stdout="PDF TEXT (/app/files/a.pdf):\nQuy che", return_code=0)
        return ExecResult(stdout="hello", return_code=0)


async def check_loop() -> None:
    replies = [
        reply(1, ("run_shell", '{"command": "ls"}'), ("view_image", '{"path": "/a.png"}')),
        reply(2, ("run_shell", "{broken json")),
        reply(3, ("web_get", '{"url": "http://shop.local:8080/admin"}'), ("web_post", '{"url": "http://shop.local:8080/a", "data": {"k": "v"}}'), ("read_doc", '{"path": "/app/files/a.pdf"}')),
        reply(4),
        reply(5, ("finish", '{"summary": "ok"}')),
    ]
    sent: list[list[dict]] = []

    async def fake_chat(self: LLM, model: str, messages: list[dict], deadline: float, **params: object) -> ChatCompletion:
        sent.append(json.loads(json.dumps(messages)))
        return replies[len(sent) - 1]

    connection = SimpleNamespace(resolved_base_url="http://fake", api_key="fake")
    env = FakeEnvironment()
    with (
        tempfile.TemporaryDirectory() as folder,
        patch.object(LLM, "chat", fake_chat),
        patch.object(VjpelAgent, "model_connection", connection),
        patch.dict(os.environ, {"VNPTAI_MODELS": "x/v-swift,x/v-pro"}),
    ):
        agent = VjpelAgent(logs_dir=Path(folder), model_name="openai/x/v-swift")
        context = AgentContext()
        await agent.setup(env)
        await agent.run("task", env, context)
        steps = json.loads((Path(folder) / "trajectory.json").read_text(encoding="utf-8"))["steps"]

    assert len(env.uploaded) == 1 and env.uploaded[0][1] == "/tmp/_wh.py"
    assert [s["response_id"] for s in steps] == ["r1", "r2", "r3", "r4", "r5"]
    assert "hello" in steps[0]["tool_results"][0]
    assert "JSONDecodeError" in steps[1]["tool_results"][0]
    assert "STATUS: 200" in steps[2]["tool_results"][0]
    assert "STATUS: 200" in steps[2]["tool_results"][1]
    assert "Quy che" in steps[2]["tool_results"][2]
    assert [m["role"] for m in sent[1]] == ["system", "user", "assistant", "tool", "tool", "user"]
    assert context.n_input_tokens == 50


def check_trim() -> None:
    messages = [{"role": "user", "content": "task"}]
    messages += [{"role": "tool", "tool_call_id": str(i), "content": "x" * 1000} for i in range(5)]
    messages += [{"role": "user", "content": [{"type": "image_url"}]} for _ in range(3)]
    trim_history(messages, max_chars=2500, max_images=1)
    assert len(messages) == 9 and messages[0]["content"] == "task"
    assert messages[5]["content"] == "x" * 1000, "the newest tool output must stay"
    assert messages[1]["content"] != "x" * 1000
    assert sum(isinstance(m["content"], list) for m in messages) == 1


async def check_computer_tools() -> None:
    assert detect_desktop_backend("Use DISPLAY=:99 with xdotool") == "x11"
    assert detect_desktop_backend("Call http://gui.local:8000/v1/screenshot") == "gui"
    assert detect_desktop_backend("A regular file task") is None

    environment = FakeEnvironment()
    action = {"action": "click", "x": 12, "y": 34}
    for backend in ("x11", "gui"):
        screenshot = AsyncMock(return_value=f"data:image/png;base64,{backend}")
        perform_action = AsyncMock(return_value=f"action ran on {backend}")
        with (
            patch("vjpel.tools.screenshot_x11", new=screenshot if backend == "x11" else AsyncMock()),
            patch("vjpel.tools.screenshot_gui", new=screenshot if backend == "gui" else AsyncMock()),
            patch("vjpel.tools.action_x11", new=perform_action if backend == "x11" else AsyncMock()),
            patch("vjpel.tools.action_gui", new=perform_action if backend == "gui" else AsyncMock()),
        ):
            toolbox = Toolbox(environment, time.monotonic() + 30, 10, 1000, desktop_backend=backend)
            for screenshot_arguments in (
                "{}",
                '{"action":"screenshot"}',
                '{"action":"{\\"action\\":\\"screenshot\\"}"}',
                '{"action":"Please take a screenshot now"}',
                '{"x":12,"y":34}',
            ):
                image_result = await toolbox.call("computer_screenshot", screenshot_arguments)
                assert image_result.image_urls == [f"data:image/png;base64,{backend}"]

            action_results = [
                await toolbox.call("computer_action", json.dumps({"action": json.dumps(action)})),
                await toolbox.call("computer_action", json.dumps(action)),
                await toolbox.call("computer_action", json.dumps({"action": "click", "x": 12, "y": 34})),
                await toolbox.call("computer_action", json.dumps({"x": 12, "y": 34})),
            ]

        assert all(result.text == f"action ran on {backend}" for result in action_results)
        assert screenshot.await_count == 5
        assert perform_action.await_count == 4
        assert perform_action.await_args.args[1] == action

    invalid_screenshot = await Toolbox(
        environment, time.monotonic() + 30, 10, 1000, desktop_backend="x11"
    ).call("computer_screenshot", '{"action":"click"}')
    assert "chỉ chụp màn hình" in invalid_screenshot.text

    invalid_screenshot_coordinates = await Toolbox(
        environment, time.monotonic() + 30, 10, 1000, desktop_backend="x11"
    ).call("computer_screenshot", '{"x":"left","y":20}')
    assert "không dùng tọa độ x" in invalid_screenshot_coordinates.text

    invalid_action_name = await Toolbox(
        environment, time.monotonic() + 30, 10, 1000, desktop_backend="x11"
    ).call("computer_action", '{"action":"hover","x":12,"y":34}')
    assert "action không hỗ trợ" in invalid_action_name.text

    no_desktop = Toolbox(environment, time.monotonic() + 30, 10, 1000)
    assert "không khai báo desktop backend" in (await no_desktop.computer_screenshot()).text
    assert "không khai báo desktop backend" in (
        await no_desktop.computer_action(json.dumps(action))
    ).text
    invalid_json = await Toolbox(
        environment, time.monotonic() + 30, 10, 1000, desktop_backend="x11"
    ).call("computer_action", '{"action":')
    assert "JSONDecodeError" in invalid_json.text

    with patch("vjpel.computer_use.desktop._gui_request", new=AsyncMock(return_value="ok")) as request:
        await action_gui(environment, action, 10)
    assert request.await_args.args[1:] == ("POST", "/v1/action", 10, {"type": "click", "x": 12, "y": 34})


def check_web_helper() -> None:
    names = [s["function"]["name"] for s in WEB_SCHEMAS]
    assert names == ["web_get", "web_post", "read_doc"]
    encoded = WebClient.encode_url("http://erp.local:8080/admin/nhan-su/Trần Mỹ Linh?q=a b")
    assert " " not in encoded and "%20" in encoded and "Tr%E1%BA%A7n" in encoded
    parser = PageParser("http://shop.local:8080/")
    parser.feed('<html><head><script src="/static/app.js"></script></head><body><a href="/x">X</a></body></html>')
    assert parser.scripts == ["http://shop.local:8080/static/app.js"]


if __name__ == "__main__":
    check_trim()
    check_web_helper()
    asyncio.run(check_loop())
    asyncio.run(check_computer_tools())
    print("OK")
