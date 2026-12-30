"""Offline check of the harness loop with a fake model and a fake container. Run: make check"""

import asyncio
import json
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from harbor.environments.base import ExecResult
from harbor.models.agent.context import AgentContext
from openai.types.chat import ChatCompletion

from vjpel.agent import VjpelAgent, trim_history
from vjpel.llm import LLM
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
    print("OK")
