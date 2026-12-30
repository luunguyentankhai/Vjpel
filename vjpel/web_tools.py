"""Web & document tools for VjpelAgent (cookie /app/.session, HTTP attachments, PDF/XLSX/DOCX)."""

import base64
import json
import shlex
from pathlib import Path
from typing import Any

from harbor.environments.base import BaseEnvironment

HELPER_SRC = Path(__file__).with_name("web_helper.py")
HELPER_DST = "/tmp/_wh.py"

WEB_PROMPT = (
    "Bài web/hộp thư: dùng `web_get`/`web_post` (tự gửi cookie `/app/.session`). "
    "Tệp đính kèm trên web/thư (`/files/...`, `/attachments/...`) là URL HTTP trên web server — "
    "tải bằng `web_get` rồi đọc bằng `read_doc`/`view_image`. "
    "Với trang nhiều phân trang, có thể gom dữ liệu bằng 1 script Python trong `run_shell`."
)

WEB_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "web_get",
            "description": (
                "Gửi HTTP GET tới URL nội bộ (tự đính kèm cookie /app/.session). "
                "Trang HTML trả về text gọn, form và link; file nhị phân (PDF/ảnh/XLSX/ZIP) tự lưu về /tmp/_web_downloads/."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "URL đầy đủ, ví dụ http://shop.local:8080/admin"},
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_post",
            "description": "Gửi HTTP POST/PUT/DELETE tới URL nội bộ (tự đính kèm cookie /app/.session) để nộp form hoặc gọi API.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "URL action của form hoặc API"},
                    "data": {"type": "object", "description": "Dict key-value của các trường form hoặc JSON body"},
                    "method": {"type": "string", "description": "HTTP method (mặc định POST)"},
                    "content_type": {"type": "string", "description": "'form' (mặc định) hoặc 'json'"},
                },
                "required": ["url", "data"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_doc",
            "description": "Đọc tài liệu (.pdf, .xlsx, .docx, .xml, .csv, .txt). Nếu PDF là bản quét, tự render ra ảnh PNG để dùng view_image.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Đường dẫn tuyệt đối tới file trong container"},
                    "page_start": {"type": "integer", "description": "Trang bắt đầu (tùy chọn cho PDF dài)"},
                    "page_end": {"type": "integer", "description": "Trang kết thúc (tùy chọn cho PDF dài)"},
                },
                "required": ["path"],
            },
        },
    },
]


async def setup_web_tools(environment: BaseEnvironment) -> None:
    """Upload the stdlib helper into the task container."""
    await environment.upload_file(HELPER_SRC, HELPER_DST)


def register_web_tools(toolbox: Any, clip_fn: Any, result_cls: Any) -> None:
    """Register web_get, web_post, and read_doc handlers onto a Toolbox instance."""

    async def web_get(url: str) -> Any:
        cmd = f"python3 {HELPER_DST} web_get {shlex.quote(str(url))}"
        result = await toolbox.environment.exec(cmd, timeout_sec=toolbox._timeout())
        output = f"{result.stdout or ''}{result.stderr or ''}".strip() or f"[exit {result.return_code}]"
        return result_cls(clip_fn(output, toolbox.max_output))

    async def web_post(url: str, data: dict[str, Any] | str, method: str = "POST", content_type: str = "form") -> Any:
        if isinstance(data, str):
            data = json.loads(data)
        payload_b64 = base64.b64encode(json.dumps(data, ensure_ascii=False).encode("utf-8")).decode("ascii")
        cmd = (
            f"python3 {HELPER_DST} web_post {shlex.quote(str(url))} "
            f"{shlex.quote(payload_b64)} {shlex.quote(str(method))} {shlex.quote(str(content_type))}"
        )
        result = await toolbox.environment.exec(cmd, timeout_sec=toolbox._timeout())
        output = f"{result.stdout or ''}{result.stderr or ''}".strip() or f"[exit {result.return_code}]"
        return result_cls(clip_fn(output, toolbox.max_output))

    async def read_doc(path: str, page_start: int | None = None, page_end: int | None = None) -> Any:
        ps = str(page_start) if page_start is not None else ""
        pe = str(page_end) if page_end is not None else ""
        cmd = f"python3 {HELPER_DST} read_doc {shlex.quote(str(path))} {shlex.quote(ps)} {shlex.quote(pe)}"
        result = await toolbox.environment.exec(cmd, timeout_sec=toolbox._timeout())
        output = f"{result.stdout or ''}{result.stderr or ''}".strip() or f"[exit {result.return_code}]"
        return result_cls(clip_fn(output, toolbox.max_output))

    toolbox.handlers.update({"web_get": web_get, "web_post": web_post, "read_doc": read_doc})
