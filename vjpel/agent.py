"""Harness entry point: asks the model for a tool call, runs it in the container, repeats until `finish`."""

import json
import os
import re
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
            advice = "gọi lại công cụ nếu cần xem" if max_images else "model này không xem được ảnh, hãy làm cách khác"
            message["content"] = f"[ảnh đã lược bỏ, {advice}]"

        def size(message: dict[str, Any]) -> int:
            return 0 if isinstance(message.get("content"), list) else len(json.dumps(message, ensure_ascii=False))

        calls = [call for m in messages for call in m.get("tool_calls") or []]
        documents = {call["id"] for call in calls if call["function"]["name"] == "read_doc"}
        # The newest calls and all their outputs stay: the model has not seen them yet.
        newest = max((i for i, m in enumerate(messages) if m.get("tool_calls")), default=0)
        old = [m for m in messages[:newest] if m["role"] == "tool" or m.get("tool_calls")]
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
        """A copy safe to send back: the gateway may reject arguments that are not a JSON object, such as those cut off
        by max_tokens."""
        try:
            arguments = json.dumps(Toolbox.decode(call["function"]["arguments"]), ensure_ascii=False)
        except ValueError:
            arguments = "{}"
        return {**call, "function": {**call["function"], "arguments": arguments}}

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
        preferred = cfg.screen_model if screen else cfg.main_model
        llm = LLM(connection.resolved_base_url, connection.api_key, os.environ["VNPTAI_MODELS"], cfg, preferred)
        container = Container(environment, deadline, cfg.shell_timeout, cfg.max_output)
        toolbox = Toolbox(container, cfg.session_path, screen)
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT.format(guide=toolbox.guide)},
            {"role": "user", "content": instruction + await toolbox.documents.preload(instruction)},
        ]
        steps: list[dict[str, Any]] = []
        self.save_trajectory(steps)
        max_history, max_images, tool_choice = cfg.max_history, cfg.max_images, "required"
        used_ids: set[str] = set()
        warned = False
        context.n_input_tokens = context.n_output_tokens = 0

        for steps_left in reversed(range(cfg.max_steps)):
            self.trim_history(messages, max_history, max_images)
            try:
                response = await llm.chat(
                    messages,
                    deadline,
                    tools=toolbox.schemas,
                    tool_choice=tool_choice,
                    max_tokens=cfg.max_tokens,
                    # A model that repeats itself needs more randomness to leave the loop.
                    temperature=min(1.0, cfg.temperature + 0.2 * toolbox.repeats),
                )
            except DeadlineReached:
                break
            except openai.BadRequestError as error:
                if "tool_choice" in str(error) and tool_choice != "auto":
                    tool_choice = "auto"
                    continue
                if re.search("image|vision|multimodal", str(error), re.IGNORECASE) and max_images:
                    max_images -= 1  # too many for this model, or it takes none
                    continue
                # Usually a context overflow: retry with a shorter history, give up when it is already short.
                if max_history < cfg.max_history // 4:
                    raise
                max_history //= 2
                continue

            message = response.choices[0].message.model_dump(exclude_none=True)
            calls = message.get("tool_calls") or toolbox.calls_in_text(message.get("content") or "")
            for i, call in enumerate(calls):
                if not call.get("id") or call["id"] in used_ids:  # some gateways repeat them, others refuse that
                    call["id"] = f"{len(steps):05}{i:04}"
                used_ids.add(call["id"])
            if calls:
                message["tool_calls"] = calls
            step = {"response_id": response.id, "model": response.model, "message": message, "tool_results": []}
            steps.append(step)
            self.save_trajectory(steps)
            if response.usage:
                context.n_input_tokens += response.usage.prompt_tokens
                context.n_output_tokens += response.usage.completion_tokens

            # Reasoning stays in the trajectory but is not sent back, to save context; and some gateways refuse fields
            # that others add.
            sendable = {key: message[key] for key in ("role", "content", "tool_calls") if key in message}
            if sendable.get("tool_calls"):
                sendable["tool_calls"] = [self.valid_call(call) for call in sendable["tool_calls"]]
            messages.append(sendable)
            if not calls:
                reminder = "Hãy gọi một công cụ. Nếu đã xong và đã kiểm tra, gọi finish."
                if response.choices[0].finish_reason == "length":
                    # Without its last thoughts the model starts the same long reasoning again.
                    thoughts = message.get("reasoning_content") or message.get("reasoning") or message.get("content") or ""
                    sendable["content"] = f"[suy nghĩ dở] ...{thoughts[-1500:]}"
                    reminder = (
                        "BỊ CẮT vì suy nghĩ quá dài, chưa có gì được làm. Không giải mã, tính hay lập bảng trong đầu: gọi "
                        "`run_shell` ngay với một script Python ngắn làm bước kế tiếp, in kết quả ra xem rồi làm tiếp."
                    )
                sendable.setdefault("content", "")  # some gateways refuse a message with nothing in it
                messages.append({"role": "user", "content": reminder})

            images: list[str] = []
            done, size = False, 0
            for call in calls:
                name = call["function"]["name"]
                if name == "finish" and len(calls) > 1:
                    # The model has not seen the other results yet, so it cannot have checked them.
                    result = ToolResult("CHƯA KẾT THÚC: xem kết quả các công cụ khác rồi gọi finish một mình.")
                elif size > cfg.max_turn:
                    result = ToolResult("CHƯA CHẠY: lượt này đã có quá nhiều kết quả. Xem xong rồi gọi lại ở lượt sau.")
                else:
                    result = await toolbox.call(name, call["function"]["arguments"])
                size += len(result.text)
                # Images over the limit would be trimmed before the model ever sees them.
                if result.image_urls and len(images) + len(result.image_urls) > max(1, max_images):
                    limit = f"quá {max_images} ảnh một lượt"
                    result.text += f"\nCHƯA GỬI ẢNH: {limit}. Lượt sau xem lại, không lặp thao tác."
                else:
                    images.extend(result.image_urls)
                messages.append({"role": "tool", "tool_call_id": call["id"], "content": result.text})
                step["tool_results"].append(result.text)
                done = done or result.done
            seconds_left = deadline - time.monotonic()
            if not warned and (seconds_left < cfg.warning_time or steps_left <= cfg.warning_steps):
                warned = True
                left = f"SẮP HẾT GIỜ, còn khoảng {seconds_left:.0f} giây và {steps_left} lượt gọi"
                messages[-1]["content"] += f"\n{left}: ghi ngay kết quả đang có đúng chỗ đề yêu cầu rồi mới kiểm tra tiếp."
            # Images go after all tool replies: each tool_call_id must be answered first.
            for url in images:
                messages.append({"role": "user", "content": [{"type": "image_url", "image_url": {"url": url}}]})
            self.save_trajectory(steps)
            if done:
                break
