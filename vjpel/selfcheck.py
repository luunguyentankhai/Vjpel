"""Offline checks with a fake model and a fake container. Run: make check (pytest also collects this file)."""

import asyncio
import contextlib
import inspect
import io
import json
import os
import shlex
import tempfile
import threading
import time
import zipfile
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import openai
from harbor.environments.base import ExecResult
from harbor.models.agent.context import AgentContext
from openai.types.chat import ChatCompletion

from vjpel.agent import VjpelAgent
from vjpel.computer_use.desktop import DesktopTools, HttpScreen, X11Screen, find_screen
from vjpel.config import Config
from vjpel.container import Container
from vjpel.documents import DocumentTools
from vjpel.in_container import doc_helper
from vjpel.in_container.vietnamese import decode
from vjpel.in_container.web_helper import PageParser, WebClient
from vjpel.llm import LLM, DeadlineReached
from vjpel.tools import Toolbox

ROUND_2_MODELS = "x/v-flash,x/v-swift,x/v-pro"  # the order of the round 2 grader
GUI_TASK = "Mở http://desk.example:9000 (token ở /run/desk_token), GET http://desk.example:9000/v1/screenshot"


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
    """Records commands. `outputs` maps a piece of the command to its stdout, or to an exit code when it is an int."""

    def __init__(self, **outputs: str | int) -> None:
        self.outputs = {"base64": "aGk=", "identify": "1280 720", "check_output": "", **outputs}
        self.uploaded: list[str] = []
        self.commands: list[str] = []

    async def upload_file(self, source_path: Path, target_path: str) -> None:
        self.uploaded.append(target_path)

    async def exec(self, command: str, timeout_sec: int | None = None) -> ExecResult:
        if command.startswith("timeout "):  # added by Container.exec
            command = shlex.split(command)[-1]
        self.commands.append(command)
        output = next((out for piece, out in self.outputs.items() if piece in command), "hello")
        if isinstance(output, int):
            return ExecResult(stdout="", stderr="bad request", return_code=output)
        return ExecResult(stdout=output, return_code=0)


def make_toolbox(environment: FakeEnvironment, instruction: str = "") -> Toolbox:
    container = Container(environment, time.monotonic() + 30, 10, 12_000)
    return Toolbox(container, Config.session_path, find_screen(instruction))


def test_loop() -> None:
    replies = [
        reply(1, ("run_shell", '{"thought": "xem", "command": "ls"}'), ("view_image", '{"path": "/a.png"}')),
        reply(2, ("run_shell", "{broken json")),
        reply(3, *[("view_image", '{"path": "/a.png"}')] * 4),
        reply(4),
        reply(5, ("finish", '{"summary": "ok"}')),
    ]
    sent: list[list[dict]] = []
    models: set[str] = set()

    async def fake_chat(self: LLM, messages: list[dict], deadline: float, **params: object) -> ChatCompletion:
        models.add(self.next_model())
        sent.append(json.loads(json.dumps(messages)))
        return replies[len(sent) - 1]

    environment = FakeEnvironment()
    context = AgentContext()
    with (
        tempfile.TemporaryDirectory() as folder,
        patch.object(LLM, "chat", fake_chat),
        patch.object(VjpelAgent, "model_connection", SimpleNamespace(resolved_base_url="http://fake", api_key="fake")),
        patch.dict(os.environ, {"VNPTAI_MODELS": ROUND_2_MODELS}),
    ):
        agent = VjpelAgent(logs_dir=Path(folder), model_name="openai/x/v-flash")
        asyncio.run(agent.setup(environment))
        asyncio.run(agent.run("task", environment, context))
        steps = json.loads((Path(folder) / "trajectory.json").read_text(encoding="utf-8"))["steps"]
        sent_before, sent[:] = sent[:], []
        agent.config = Config(max_steps=4, warning_steps=2)
        asyncio.run(agent.run("task", environment, AgentContext()))
        warnings = [[m["role"] for m in messages if "SẮP HẾT GIỜ" in str(m.get("content"))] for messages in sent]
        assert warnings == [[], [], ["tool"], ["tool"]], "one warning, when 2 steps are left"
        sent[:] = []
        replies[0] = reply(1, *[("run_shell", json.dumps({"command": f"cat {n}"})) for n in range(4)])
        agent.config = Config(max_steps=2, max_history=2_000, max_turn=5_000)
        asyncio.run(agent.run("task", FakeEnvironment(cat="x" * 4_000), AgentContext()))
        outputs = [m["content"] for m in sent[1] if m["role"] == "tool"]
        assert [text.count("x") > 3_000 for text in outputs] == [True, True, False, False], "nothing is cut unseen"
        assert "CHƯA CHẠY" in outputs[2] and "CHƯA CHẠY" in outputs[3]
        sent[:] = []
        cut = reply(1)
        cut.choices[0].finish_reason = "length"
        cut.choices[0].message.reasoning_content = "a" * 9_000 + "KH-104"
        replies[0] = cut
        agent.config = Config(max_steps=2)
        asyncio.run(agent.run("task", FakeEnvironment(), AgentContext()))
        assert sent[1][-2]["content"].endswith("KH-104") and len(sent[1][-2]["content"]) < 2_000
        assert "BỊ CẮT" in sent[1][-1]["content"] and "SẮP HẾT GIỜ" in sent[1][-1]["content"]
        sent[:] = sent_before

    assert {Path(target).suffix for target in environment.uploaded} >= {".py", ".whl"}
    assert [step["response_id"] for step in steps] == ["r1", "r2", "r3", "r4", "r5"]
    assert "hello" in steps[0]["tool_results"][0]
    assert "không phải JSON" in steps[1]["tool_results"][0]
    assert ["CHƯA GỬI ẢNH" in text for text in steps[2]["tool_results"]] == [False, False, False, True]
    assert [m["role"] for m in sent[1]] == ["system", "user", "assistant", "tool", "tool", "user"]
    assert context.n_input_tokens == 50
    assert models == {"x/v-swift"}, "the model is chosen by name, not by its place in the list"


def test_trim_history() -> None:
    messages = [{"role": "user", "content": "task"}]
    messages += [{"role": "tool", "tool_call_id": str(i), "content": "x" * 1000} for i in range(5)]  # no documents
    messages.insert(4, {"role": "assistant", "tool_calls": [{"id": "3", "function": {"name": "a"}}]})
    messages += [{"role": "user", "content": [{"type": "image_url"}]} for _ in range(3)]
    VjpelAgent.trim_history(messages, max_chars=1500, max_images=1)
    assert len(messages) == 10 and messages[0]["content"] == "task"
    assert messages[5]["content"] == messages[6]["content"] == "x" * 1000, "all outputs of the newest turn must stay"
    assert messages[1]["content"] != "x" * 1000
    assert sum(isinstance(m.get("content"), list) for m in messages) == 1


def test_trim_keeps_documents_longest() -> None:
    messages: list[dict] = []
    for number, name in enumerate(["read_doc", "run_shell", "run_shell"]):
        function = {"name": name, "arguments": json.dumps({"command": "y" * 2000})}
        messages.append({"role": "assistant", "tool_calls": [{"id": f"c{number}", "function": function}]})
        messages.append({"role": "tool", "tool_call_id": f"c{number}", "content": "x" * 1000})
    original = messages[2]["tool_calls"][0]
    VjpelAgent.trim_history(messages, max_chars=6000, max_images=1)
    assert messages[1]["content"] == messages[5]["content"] == "x" * 1000, "the document and the newest output stay"
    short = messages[2]["tool_calls"][0]["function"]["arguments"]
    assert len(short) < 600 and json.loads(short), "an old script is cut but stays valid JSON"
    assert len(original["function"]["arguments"]) > 2000, "the trajectory keeps the original"


def test_llm_rotates_models() -> None:
    """Any list of models works: a task keeps its model, and moves to another one while that one rests."""
    llm = LLM("http://x", "k", "other/one, other/two,other/three", Config(model_params={"two": {"effort": "low"}}))
    asked, slept = [], []
    broken: set[str] = set()

    answer = SimpleNamespace(choices=[SimpleNamespace(message="hi")])

    async def create(**params: object) -> SimpleNamespace:
        asked.append((params["model"], params["extra_body"]))
        if params["model"] in broken:
            response = httpx.Response(429, request=httpx.Request("POST", "http://x"))
            raise openai.RateLimitError("limit", response=response, body=None)
        return answer

    async def fake_sleep(seconds: float) -> None:
        slept.append(seconds)

    async def ask(times: int, budget: float) -> None:
        for _ in range(times):
            assert await llm.chat([], time.monotonic() + budget) is answer

    llm.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    with patch("vjpel.llm.asyncio.sleep", fake_sleep), patch.object(LLM, "ready_at", defaultdict(float)):
        asyncio.run(ask(4, 100))
        assert [name for name, _ in asked] == ["other/one"] * 4
        broken.add("other/one")
        asyncio.run(ask(3, 100))
        assert [name for name, _ in asked[4:]] == ["other/one"] + ["other/two"] * 3
        assert asked[5][1] == {"effort": "low"} and asked[0][1] is None
        assert max(slept) == 0, "no waiting while another model is free"
        broken |= {"other/two", "other/three"}
        LLM.ready_at.clear()
        assert LLM("http://x", "k", "other/one,other/two", Config(), "two").next_model() == "other/two"
        assert LLM("http://x", "k", "other/one,other/two", Config(), "absent").next_model() == "other/one"
        assert LLM("http://x", "k", ROUND_2_MODELS, Config(), Config.screen_model).next_model() == "x/v-pro"
        main = LLM("http://x", "k", ROUND_2_MODELS, Config(), Config.main_model)
        for expected_model in ("x/v-swift", "x/v-flash", "x/v-pro"):  # the main one, then the others when it fails
            assert main.next_model() == expected_model
            LLM.ready_at[expected_model] = time.monotonic() + 30
        LLM.ready_at["other/two"] = time.monotonic() + 9
        assert LLM("http://x", "k", "other/one,other/two", Config(), "two").next_model() == "other/one"
        for answered, expected in ((True, DeadlineReached), (False, openai.RateLimitError)):
            llm.answered = answered
            LLM.ready_at.clear()
            try:
                asyncio.run(ask(1, 20))
            except expected:
                continue
            raise AssertionError("no model is ready before the deadline")


def test_schemas_match_handlers() -> None:
    boxes = [make_toolbox(FakeEnvironment()), make_toolbox(FakeEnvironment(), "DISPLAY=:7")]
    assert {name for box in boxes for name in box.handlers} == {s["function"]["name"] for s in Toolbox.SCHEMAS}
    for box in boxes:
        assert len(box.schemas) == len(box.handlers)
        for schema in box.schemas:
            function = schema["function"]
            parameters = inspect.signature(box.handlers[function["name"]]).parameters
            names = list(function["parameters"]["properties"])
            assert names[0] == "thought" and set(names) - set(Toolbox.NOTES) == set(parameters), function["name"]
            assert function["parameters"]["required"][0] == "thought"
    assert "web_get" not in boxes[1].handlers and "computer_action" not in boxes[0].handlers


def test_finish_checks_the_files_once() -> None:
    box = make_toolbox(FakeEnvironment(check_output="a.csv: cột trống"))
    first, second = (asyncio.run(box.call("finish", '{"summary": "ok"}')) for _ in range(2))
    assert "a.csv" in first.text and not first.done and second.done
    screen = make_toolbox(FakeEnvironment(), "Màn hình display `:7`")
    first, second = (asyncio.run(screen.call("finish", "{}")) for _ in range(2))
    assert "TỪNG bản ghi" in first.text and first.image_urls and not first.done and second.done
    broken = make_toolbox(FakeEnvironment(check_output=1))
    assert asyncio.run(broken.call("finish", "{}")).done, "a check that fails does not keep the task open"


def test_wrong_calls_are_understood() -> None:
    box = make_toolbox(FakeEnvironment())
    for arguments in ('{"cmd": "a\nb"}', "```json\n{'command': 'a\\nb',}\n```", '{"arguments": {"command": "a\\nb"}}'):
        assert box.parse("run_shell", arguments) == ({"command": "a\nb"}, []), arguments
    assert box.parse("read_doc", '{"path": "a", "sheet": null, "x": 1}') == ({"path": "a"}, ["x"])
    text = '<tool_call>{"name": "run_shell", "arguments": {"command": "ls"}}</tool_call>'
    assert json.loads(box.calls_in_text(text)[0]["function"]["arguments"]) == {"command": "ls"}
    normalize = DesktopTools.normalize
    assert normalize({"action": "right_click", "x": 5, "y": 6}) == {"type": "click", "button": "right", "at": [5, 6]}
    assert normalize({"type": "key", "keys": "ctrl+s"})["keys"] == ["ctrl+s"]
    assert normalize({"type": "type", "keys": ["9.720.000"]}) == {"type": "type", "text": "9.720.000"}
    assert normalize({"type": "key", "keys": ["ctrl", "a"], "at": [5, 6]}) == {"type": "key", "keys": ["ctrl", "a"]}
    assert normalize({"type": "type", "text": "KH-1", "at": [5, 6]}) == {"type": "type", "text": "KH-1"}
    assert normalize({"type": "key", "keys": ["ctrl", "minus"]})["keys"] == ["ctrl", "-"]
    presses = DesktopTools.presses
    assert [a["keys"] for a in presses({"type": "key", "keys": ["down", "enter"]})] == [["down"], ["enter"]]
    assert len(presses({"type": "key", "keys": ["ctrl", "a"]})) == len(presses({"type": "click", "at": [1, 2]})) == 1
    assert [DesktopTools.point(p) for p in ("[5, 6]", [0, 2, 10, 10], [0.5, 0.25])] == [[5, 6], [5, 6], [500, 250]]


def test_repeated_calls_are_reported() -> None:
    async def ask(*commands: str) -> list[int]:
        box = make_toolbox(FakeEnvironment())
        counts = []
        for number, command in enumerate(commands):
            result = await box.call("run_shell", json.dumps({"thought": f"{number}", "command": command}))
            assert ("LẶP LẠI" in result.text) == (box.repeats > 0)
            counts.append(box.repeats)
        return counts

    assert asyncio.run(ask("ls", "ls", "pwd", "ls", "pwd")) == [0, 1, 0, 2, 1], "a new thought alone changes nothing"

    box = make_toolbox(FakeEnvironment(cat="x" * 400))
    results = [asyncio.run(box.call("run_shell", json.dumps({"command": c}))).text for c in ("cat a", "cat ./a")]
    assert ["LẶP LẠI" in text for text in results] == [False, True], "the same long output from another command"


def test_find_screen() -> None:
    gui = find_screen(GUI_TASK)
    assert isinstance(gui, HttpScreen)
    assert (gui.base_url, gui.token_path) == ("http://desk.example:9000/v1", "/run/desk_token")
    x11 = find_screen("Màn hình ảo (`DISPLAY=:7`), dùng `xdotool`")
    assert isinstance(x11, X11Screen) and x11.display == ":7"
    assert find_screen("Màn hình display `:7`").display == ":7"
    assert find_screen("Trang http://shop.local:8080, cookie ở /app/.session") is None


def test_shell_cannot_go_around_the_screen() -> None:
    def ran(task: str, command: str) -> bool:
        environment = FakeEnvironment()
        asyncio.run(make_toolbox(environment, task).call("run_shell", json.dumps({"command": command})))
        return command in environment.commands

    for command in ("curl http://desk.example:9000/v1/files", "cat /run/desk_token", "echo 1.2.3.4 x >> /etc/hosts"):
        assert not ran(GUI_TASK, command) and ran("", command), command
    assert not ran("DISPLAY=:7", "DISPLAY=:7 xdotool click 1") and ran("DISPLAY=:7", "cat /app/output/answer.json")


def test_desktop_actions() -> None:
    actions = [
        {"type": "click", "at": [500, 1000]},
        {"type": "key", "keys": ["ctrl", "enter"]},
        {"type": "scroll", "at": [0, 500], "dy": -3},
    ]
    environment = FakeEnvironment()
    result = asyncio.run(make_toolbox(environment, GUI_TASK).call("computer_action", json.dumps({"actions": actions})))
    assert len(result.image_urls) == 1 and "LỖI" not in result.text
    sent = [command for command in environment.commands if "/action" in command]
    assert '{"type": "click", "x": 640, "y": 719}' in sent[0], "points become pixels of the real screen"
    assert '{"type": "key", "keys": ["ctrl", "enter"]}' in sent[1] and len(sent) == 3
    assert "MÀN HÌNH KHÔNG ĐỔI" in result.text, "the fake screen never changes"
    assert "circle 0,500 10,500" in environment.commands[-1], "the last point is marked on the picture"

    environment = FakeEnvironment()
    asyncio.run(make_toolbox(environment, "DISPLAY=:7").call("computer_action", json.dumps({"actions": actions})))
    sent = [command for command in environment.commands if "xdotool" in command]
    assert "mousemove 640 719 click --repeat 1 --delay 80 1" in sent[0]
    assert "key --clearmodifiers ctrl+Return" in sent[1]
    assert "mousemove 0 360 click --repeat 3 4" in sent[2]

    x11 = X11Screen(":7")
    assert "ctrl+U0063 " in x11.action_command({"type": "key", "keys": ["Control+C"]})
    assert "key --clearmodifiers Next " in x11.action_command({"type": "key", "keys": ["page_down"]})
    assert "x11_keys.py" in x11.action_command({"type": "type", "text": "Ông"}), "accents need their own keys"

    environment = FakeEnvironment()
    look = asyncio.run(make_toolbox(environment, GUI_TASK).call("computer_action", '{"seen": "NP-1", "actions": "[]"}'))
    assert len(look.image_urls) == 1 and "LỖI" not in look.text, "a list sent as a string is accepted"

    environment = FakeEnvironment(**{"/action": 22})
    result = asyncio.run(make_toolbox(environment, GUI_TASK).call("computer_action", json.dumps({"actions": actions})))
    assert "bad request" in result.text
    assert sum("/action" in command for command in environment.commands) == 1, "stop at the first error"


def test_read_pdf() -> None:
    page = "chữ " * 20
    environment = FakeEnvironment(pdfinfo="Title: x\nPages:  6\n", pdftotext=f"{page}\f\f{page}\f\f\f\f")
    result = asyncio.run(make_toolbox(environment).call("read_doc", '{"path": "/a b.PDF"}'))
    assert len(result.image_urls) == 3 and 'pages="6-6"' in result.text, "text and scanned pages, then paging"
    assert [*DocumentTools.parse_pages("2-", 5)] == [2, 3, 4, 5] and [*DocumentTools.parse_pages("9", 9)] == [9]


def test_preload_reads_named_documents() -> None:
    files = "/app/.session\n/app/files/a.pdf\n/app/files/other.pdf\n/app/files/scan.png\n"
    environment = FakeEnvironment(find=files, pdfinfo="Pages: 1\n", pdftotext="quy chế " * 10)
    text = asyncio.run(make_toolbox(environment).documents.preload("Đọc /app/files/a.pdf và scan.png"))
    assert "=== /app/files/a.pdf ===" in text and "quy chế" in text
    assert "other.pdf ===" not in text and "scan.png ===" not in text, "only named text documents are read"
    assert "/app/files/other.pdf" in text and ".session" not in text, "the list holds every file of the task"
    assert asyncio.run(make_toolbox(FakeEnvironment(find="")).documents.preload("x")) == ""


def test_read_docx_and_text() -> None:
    def printed(path: Path, start: int = 1, limit: int = 1000) -> str:
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.suppress(SystemExit):
            doc_helper.main(path, "", start, limit)
        return output.getvalue()

    run = "<w:r><w:rPr>{}</w:rPr><w:t>{}</w:t></w:r>"
    body = f"<w:p>{run.format('', 'Giá 05')}{run.format('<w:strike/>', 'cũ')}</w:p>"
    table = f"<w:tbl><w:tr><w:tc>{body}</w:tc><w:tc>{body}</w:tc></w:tr></w:tbl>"
    xmlns = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    with tempfile.TemporaryDirectory() as folder:
        docx, text = Path(folder, "a.docx"), Path(folder, "a.csv")
        with zipfile.ZipFile(docx, "w") as archive:
            archive.writestr("word/document.xml", f"<w:document {xmlns}><w:body>{body}{table}</w:body></w:document>")
        text.write_text("\ufeffmã,tiền\n007,1\n008,2\n", encoding="utf-8")
        assert "Giá 05[gạch bỏ: cũ]\nGiá 05[gạch bỏ: cũ] | Giá 05[gạch bỏ: cũ]" in printed(docx)
        assert printed(text, limit=14) == "mã,tiền\n007,1\n...CÒN NỮA: gọi lại read_doc với start_row=3\n"
        assert printed(text, start=3) == "008,2\n"


def test_web_client() -> None:
    class Site(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf" if "files" in self.path else "text/html")
            self.end_headers()
            table = b"<table><tr><td>7</td><td></td></tr></table>"
            self.wfile.write(self.headers["Cookie"].encode() + table + b"<p>" + b"x" * 20_000)

        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(422)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_: object) -> None: ...

    server = HTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    with tempfile.TemporaryDirectory() as folder:
        session = Path(folder, "session")
        session.write_text("session=abc\n")
        client = WebClient(session, Path(folder, "saved"))
        page = client.request("GET", f"{base}/Trần Linh", {}, "form")
        assert page.startswith("RAW: ") and "session=abc" in page and "LẤY BẢNG" in page
        assert client.tables(base) == [[["7", ""]]], "empty cells keep their place"
        for number in (1, 2):
            client.request("GET", f"{base}/files/{number}/a.pdf", {}, "form")
        assert len([*client.download_dir.glob("*.pdf")]) == 2, "same file name in two folders"
        assert "STATUS: 422" in client.request("POST", base, {"a": [1, 2], "b": None}, "form")
        assert "a=1&a=2" in client.request("POST", base, {"a": [1, 2], "b": None}, "form")
    server.shutdown()

    encoded = WebClient.encode_url("http://erp.local:8080/nhan-su/Trần Mỹ Linh?q=a b&r=x%26y")
    assert encoded.endswith("/Tr%E1%BA%A7n%20M%E1%BB%B9%20Linh?q=a%20b&r=x%26y"), "encoded parts stay as they are"
    parser = PageParser("http://shop.local:8080/")
    parser.feed('<script src="/app.js"></script><table><tr><th>Mã</th><th>Khách</th></tr>')
    parser.feed("<tr><td>1<br>2</td><td>A</td></tr></table>")
    assert parser.scripts == ["http://shop.local:8080/app.js"]
    rows = [" ".join(line.split()) for line in "".join(parser.text_parts).splitlines() if line.strip()]
    assert rows == ["Mã | Khách |", "1 2 | A |"]
    assert parser.tables == [[["Mã", "Khách"], ["1 2", "A"]]]

    parser = PageParser("http://shop.local/kho")
    parser.feed("<table><tr><td rowspan=2>A<td colspan=2>1<tr><td>2<td>3</table><form id=f></form><input form=f name=x>")
    parser.close()
    assert parser.tables == [[["A", "1", "1"], ["A", "2", "3"]]], "merged cells are repeated"
    assert parser.forms[0]["fields"][0]["name"] == "x", "a field outside its form"
    assert decode("Hà Nội".encode()) == decode(b"H\xe0 N\xf4\xf2i") == "Hà Nội", "UTF-8, then windows-1258"
    assert decode("C«ng ty Hßa B×nh, Th\xad¬ng m¹i".encode("latin-1")) == "Công ty Hòa Bình, Thương mại", "TCVN3"


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
    print("OK")
