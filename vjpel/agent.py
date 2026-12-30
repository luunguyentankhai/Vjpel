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

from vjpel.config import Config
from vjpel.llm import LLM, DeadlineReached
from vjpel.tools import SCHEMAS, Toolbox
from vjpel.computer_use.desktop import detect_desktop_backend
from vjpel.web_tools import WEB_PROMPT, setup_web_tools

SYSTEM_PROMPT = f"""Bạn làm việc văn phòng trong một máy Linux, chỉ thao tác qua công cụ.
1. Đọc hết đề và mọi tài liệu đề nhắc tới trước khi làm. Quy chế mỗi bài một khác. Đọc PDF bằng `read_pdf`, XLSX bằng `read_excel`, DOCX/XML/CSV bằng `read_doc`.
2. PDF scan: `read_pdf` tự trả về ảnh. Chữ trích ra bị lỗi hoặc thiếu thì gọi lại với mode="image".
3. {WEB_PROMPT}
4. Tính toán bằng Python, không tính nhẩm. Giữ số 0 ở đầu mã hóa đơn/phiếu.
5. Bài thao tác trên màn hình: chỉ dùng ảnh chụp, chuột và bàn phím, không tìm đường vòng vào dữ liệu phía sau.
6. Chỉ làm đúng phạm vi đề cho. Việc không hoàn tác được thì kiểm tra lại 2 lần trước khi làm.
7. Mở lại kết quả (cả web lẫn `/app/output/`) để kiểm tra, đạt hết yêu cầu mới gọi `finish`."""


def trim_history(messages: list[dict[str, Any]], max_chars: int, max_images: int) -> None:
    """Drop old images, then old tool outputs, in place. Every message stays, so tool_call_ids remain paired."""
    images = [m for m in messages if m["role"] == "user" and isinstance(m["content"], list)]
    for message in images[: max(0, len(images) - max_images)]:
        message["content"] = "[ảnh cũ đã lược bỏ, gọi view_image nếu cần xem lại]"

    def size(message: dict[str, Any]) -> int:
        return 0 if isinstance(message.get("content"), list) else len(json.dumps(message, ensure_ascii=False))

    total = sum(map(size, messages))
    for message in [m for m in messages if m["role"] == "tool"][:-1]:
        if total <= max_chars:
            return
        before = size(message)
        message["content"] = "[kết quả cũ đã lược bỏ]"
        total -= before - size(message)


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
        await setup_web_tools(environment)

    def save_trajectory(self, steps: list[dict[str, Any]]) -> None:
        """Required after every step: a run without trajectory.json is invalid."""
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        text = json.dumps({"steps": steps}, ensure_ascii=False, indent=1)
        (self.logs_dir / "trajectory.json").write_text(text, encoding="utf-8")

    async def run(self, instruction: str, environment: BaseEnvironment, context: AgentContext) -> None:
        cfg = self.config
        deadline = time.monotonic() + cfg.time_budget
        connection = self.model_connection
        llm = LLM(connection.resolved_base_url, connection.api_key, os.environ["VNPTAI_MODELS"])
        toolbox = Toolbox(
            environment,
            deadline,
            cfg.shell_timeout,
            cfg.max_output,
            desktop_backend=detect_desktop_backend(instruction),
        )
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": instruction},
        ]
        steps: list[dict[str, Any]] = []
        self.save_trajectory(steps)
        max_history = cfg.max_history
        context.n_input_tokens = context.n_output_tokens = 0

        for _ in range(cfg.max_steps):
            trim_history(messages, max_history, cfg.max_images)
            try:
                response = await llm.chat(
                    cfg.model,
                    messages,
                    deadline,
                    thinking=cfg.thinking,
                    tools=SCHEMAS,
                    tool_choice="required",
                    max_tokens=cfg.max_tokens,
                    temperature=cfg.temperature,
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
            messages.append({key: value for key, value in message.items() if key != "reasoning_content"})
            calls = message.get("tool_calls") or []
            if not calls:
                messages.append({"role": "user", "content": "Hãy gọi một công cụ. Nếu đã xong và đã kiểm tra, gọi finish."})
                continue

            images: list[str] = []
            done = False
            for call in calls:
                result = await toolbox.call(call["function"]["name"], call["function"]["arguments"])
                # Images over the limit would be trimmed before the model ever sees them.
                if result.image_urls and len(images) + len(result.image_urls) > cfg.max_images:
                    result.text = f"CHƯA XEM: quá {cfg.max_images} ảnh một lượt. Gọi lại ở lượt sau."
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
