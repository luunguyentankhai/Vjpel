"""Internal web sites of a task, called with the session cookie file of the task."""

import json
from typing import Any

from vjpel.container import Container, ToolResult


class WebTools:
    PROMPT = (  # {helper} and {session} are filled in by __init__
        "Bài web/hộp thư: dùng `web_get`/`web_post` (tự gửi cookie phiên). "
        "Tệp đính kèm (`/files/...`, `/attachments/...`) là URL trên web server: tải bằng `web_get` rồi đọc bằng "
        "`read_doc`. Trang dài bị cắt thì dùng Python đọc bảng theo dòng LẤY BẢNG, hoặc đọc bản gốc ở dòng RAW. "
        "Trang SPA có mục SCRIPTS (như `app.js`): tải file JS và tìm `/api/` trong 1 bước thay vì đoán endpoint. "
        "Nhiều mục/nhiều trang: gom vào 1 script Python. Không bóc HTML bằng regex, dùng sẵn: "
        "`import sys; sys.path.insert(0, '{helper}'); from web_helper import WebClient; "
        "web = WebClient('{session}'); bang = web.tables(url)`. `bang[i][j][k]` là chữ ở bảng i, dòng j (dòng 0 là "
        "tiêu đề), ô k. `web.get(url)` là chữ của cả trang, có mục FORMS. Gửi form: "
        "`web.request('POST', url, dict_du_lieu, 'form')`, trả về chữ của trang kết quả."
    )

    def __init__(self, container: Container, session_path: str) -> None:
        self.container = container
        self.session_path = session_path
        self.guide = self.PROMPT.format(helper=container.TARGET, session=session_path)

    async def web_get(self, url: str) -> ToolResult:
        return await self._request(url, "GET", {}, "form", {})

    async def web_post(
        self,
        url: str,
        data: dict[str, Any] | None = None,
        method: str = "POST",
        content_type: str = "form",
        files: dict[str, Any] | None = None,
    ) -> ToolResult:
        return await self._request(url, method, data or {}, content_type, files or {})

    async def _request(self, url: str, method: str, data: Any, content_type: str, files: dict[str, Any]) -> ToolResult:
        payload, uploads = json.dumps(data, ensure_ascii=False), json.dumps(files, ensure_ascii=False)
        output = await self.container.helper(
            "web_helper.py", self.session_path, method.upper(), url, payload, content_type, uploads
        )
        return ToolResult(self.container.clip(output))
