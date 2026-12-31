"""Harness entry point: asks the model for a tool call, runs it in the container, repeats until `finish`."""

import json
import os
import time
from typing import Any

import openai
from harbor.agents.base import AgentCapabilities, BaseAgent
from harbor.agents.terminus_2.terminus_2 import Terminus2
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext

from vjpel.computer_use.desktop import find_screen
from vjpel.config import Config
from vjpel.container import Container, ToolResult
from vjpel.llm import LLM, DeadlineReached
from vjpel.tools import Toolbox

SYSTEM_PROMPT = """Bạn làm việc văn phòng trong một máy Linux, chỉ thao tác qua công cụ.
1. Đọc hết đề và mọi tài liệu đề nhắc tới bằng `read_doc` trước khi làm. Quy chế mỗi bài một khác: chép ra ngưỡng tiền, số ngày, mã lý do, thứ tự ưu tiên, ngoại lệ.
2. Ảnh và kết quả cũ sẽ bị lược khỏi hội thoại: đọc xong mỗi ảnh/trang scan, ghi ngay số liệu vào `/tmp/notes.json`.
3. {guide}
4. Đọc theo nghĩa và theo nội dung, không theo từ khóa hay tên file. Dòng bị gạch bỏ coi như không còn hiệu lực, trừ khi đề nói khác. Tài liệu hoặc thư sau có thể sửa tài liệu trước, nhưng phải do người có thẩm quyền.
5. Tính toán bằng Python (tiền và tỷ lệ dùng Decimal), không tính nhẩm; chỉ làm tròn ở chỗ quy định nói. Giữ số 0 ở đầu mã. Lưu script vào `/tmp/*.py` rồi sửa file đó, không viết lại từ đầu. Số lượt gọi có hạn: gộp nhiều việc vào một script, không gọi công cụ chỉ để in lại kết luận.
6. Chỗ mờ, thiếu thì xem lại ảnh phóng to; vẫn không rõ thì ghi đúng như đề quy định, không đoán.
7. Trước khi chốt kết quả, dò lại quy chế từng điều, từng vế câu xem code đã làm đủ chưa, kể cả dữ liệu nằm ngoài danh sách vừa lọc mà quy chế vẫn bắt tính. Gửi thư, duyệt, xóa... không hoàn tác được: chỉ làm một lần, sau khi đã kiểm tra xong toàn bộ kết quả. Chỉ đụng đúng phạm vi đề cho, giữ nguyên file gốc và những phần khác.
8. Mở lại kết quả (trang web, phần mềm, `/app/output/`) để đối chiếu với đề, đạt hết yêu cầu mới gọi `finish`."""


class VjpelAgent(BaseAgent):
    MODEL_CONNECTION = Terminus2.MODEL_CONNECTION
    capabilities = AgentCapabilities(base_url=True)
    config = Config()

    @staticmethod
    def name() -> str:
        return "vjpel"

    def version(self) -> str:
        return "0.1.0"

    async def setup(self, environment: BaseEnvironment) -> None:
        await Container.install(environment)

    @staticmethod
    def trim_history(messages: list[dict[str, Any]], max_chars: int, max_images: int) -> None:
        """Shorten in place, oldest first: images, then scripts and command outputs, then documents, which hold the
        rules of the task. Every message stays, so tool_call_ids remain paired."""
        images = [m for m in messages if m["role"] == "user" and isinstance(m["content"], list)]
        for message in images[: max(0, len(images) - max_images)]:
            message["content"] = "[ảnh cũ đã lược bỏ, gọi lại công cụ nếu cần xem]"

        def size(message: dict[str, Any]) -> int:
            return 0 if isinstance(message.get("content"), list) else len(json.dumps(message, ensure_ascii=False))

        calls = [call for m in messages for call in m.get("tool_calls") or []]
        documents = {call["id"] for call in calls if call["function"]["name"] == "read_doc"}
        # The newest call and its output always stay.
        old = [m for m in messages if m["role"] == "tool" or m.get("tool_calls")][:-2]
        total = sum(map(size, messages))
        for message in sorted(old, key=lambda m: m.get("tool_call_id") in documents):
            if total <= max_chars:
                return
            before = size(message)
            if message["role"] == "tool":
                message["content"] = "[kết quả cũ đã lược bỏ]"
            else:
                message["tool_calls"] = [VjpelAgent.shorten_call(call) for call in message["tool_calls"]]
            total -= before - size(message)

    @staticmethod
    def shorten_call(call: dict[str, Any], keep: int = 500) -> dict[str, Any]:
        """A copy with long arguments cut. The original stays whole in the trajectory."""
        arguments = call["function"]["arguments"]
        if len(arguments) <= 2 * keep:
            return call
        short = json.dumps({"đã lược bớt": arguments[:keep]}, ensure_ascii=False)
        return {**call, "function": {**call["function"], "arguments": short}}

    @staticmethod
    def valid_call(call: dict[str, Any]) -> dict[str, Any]:
        """A copy safe to send back: arguments cut off by max_tokens are not JSON and the gateway may reject them."""
        try:
            json.loads(call["function"]["arguments"] or "{}")
        except json.JSONDecodeError:
            return {**call, "function": {**call["function"], "arguments": "{}"}}
        return call

    def save_trajectory(self, steps: list[dict[str, Any]]) -> None:
        """Required after every step: a run without trajectory.json is invalid."""
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        text = json.dumps({"steps": steps}, ensure_ascii=False, indent=1)
        (self.logs_dir / "trajectory.json").write_text(text, encoding="utf-8")

    async def run(self, instruction: str, environment: BaseEnvironment, context: AgentContext) -> None:
        cfg = self.config
        deadline = time.monotonic() + cfg.time_budget
        connection = self.model_connection
        screen = find_screen(instruction)
        preferred = cfg.screen_model if screen else ""
        llm = LLM(connection.resolved_base_url, connection.api_key, os.environ["VNPTAI_MODELS"], cfg, preferred)
        container = Container(environment, deadline, cfg.shell_timeout, cfg.max_output)
        toolbox = Toolbox(container, cfg.session_path, screen)
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT.format(guide=toolbox.guide)},
            {"role": "user", "content": instruction + await toolbox.documents.preload(instruction)},
        ]
        steps: list[dict[str, Any]] = []
        self.save_trajectory(steps)
        max_history = cfg.max_history
        context.n_input_tokens = context.n_output_tokens = 0

        for _ in range(cfg.max_steps):
            self.trim_history(messages, max_history, cfg.max_images)
            try:
                response = await llm.chat(
                    messages,
                    deadline,
                    tools=toolbox.schemas,
                    tool_choice="required",
                    max_tokens=cfg.max_tokens,
                    # A model that repeats itself needs more randomness to leave the loop.
                    temperature=min(1.0, cfg.temperature + 0.2 * toolbox.repeats),
                )
            except DeadlineReached:
                break
            except openai.BadRequestError:
                # Usually a context overflow: retry with a shorter history, give up when it is already short.
                if max_history < cfg.max_history // 4:
                    raise
                max_history //= 2
                continue

            message = response.choices[0].message.model_dump(exclude_none=True)
            step = {"response_id": response.id, "model": response.model, "message": message, "tool_results": []}
            steps.append(step)
            self.save_trajectory(steps)
            if response.usage:
                context.n_input_tokens += response.usage.prompt_tokens
                context.n_output_tokens += response.usage.completion_tokens

            # Reasoning stays in the trajectory but is not sent back, to save context.
            sendable = {key: value for key, value in message.items() if key != "reasoning_content"}
            if sendable.get("tool_calls"):
                sendable["tool_calls"] = [self.valid_call(call) for call in sendable["tool_calls"]]
            messages.append(sendable)
            calls = message.get("tool_calls") or []
            if not calls:
                reminder = "Hãy gọi một công cụ. Nếu đã xong và đã kiểm tra, gọi finish."
                messages.append({"role": "user", "content": reminder})
                continue

            images: list[str] = []
            done = False
            for call in calls:
                name = call["function"]["name"]
                if name == "finish" and len(calls) > 1:
                    # The model has not seen the other results yet, so it cannot have checked them.
                    result = ToolResult("CHƯA KẾT THÚC: xem kết quả các công cụ khác rồi gọi finish một mình.")
                else:
                    result = await toolbox.call(name, call["function"]["arguments"])
                # Images over the limit would be trimmed before the model ever sees them.
                if result.image_urls and len(images) + len(result.image_urls) > cfg.max_images:
                    limit = f"quá {cfg.max_images} ảnh một lượt"
                    result.text += f"\nCHƯA GỬI ẢNH: {limit}. Lượt sau xem lại, không lặp thao tác."
                else:
                    images.extend(result.image_urls)
                messages.append({"role": "tool", "tool_call_id": call["id"], "content": result.text})
                step["tool_results"].append(result.text)
                done = done or result.done
            # Images go after all tool replies: each tool_call_id must be answered first.
            for url in images:
                messages.append({"role": "user", "content": [{"type": "image_url", "image_url": {"url": url}}]})
            self.save_trajectory(steps)
            if done:
                break
