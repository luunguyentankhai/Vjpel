"""Web & document tools for VjpelAgent (cookie /app/.session, HTTP attachments, PDF/XLSX/DOCX)."""

import base64
import json
import shlex
from pathlib import Path
from typing import Any

from harbor.environments.base import BaseEnvironment

HELPER_SRC = Path(__file__).with_name("web_helper.py")
HELPER_DST = "/tmp/_wh.py"
SCHEMAS_PATH = Path(__file__).with_name("web_schemas.json")

WEB_PROMPT = (
    "Bài web/hộp thư: dùng `web_get`/`web_post` (tự gửi cookie `/app/.session`). "
    "Tệp đính kèm trên web/thư (`/files/...`, `/attachments/...`) là URL HTTP trên web server — "
    "tải bằng `web_get` rồi đọc bằng `read_doc`/`view_image`. "
    "Nếu trang là SPA có mục SCRIPTS (như `app.js`), tải file JS và grep `/api/` trong 1 bước thay vì đoán endpoint. "
    "Sau khi xem mỗi ảnh chứng từ/PDF scan, ghi ngay dữ liệu trích xuất vào `/tmp/notes.json` để không phải xem lại ảnh cũ. "
    "Với bài nhiều mục/nhiều trang, gom nhiều lần đọc API/trang vào 1 script Python trong `run_shell` để không bị lặp bước."
)

WEB_SCHEMAS: list[dict[str, Any]] = json.loads(SCHEMAS_PATH.read_text(encoding="utf-8"))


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
