import base64
import json
import re
import shlex
from typing import Any

from harbor.environments.base import BaseEnvironment

_GUI_URL = "http://gui.local:8000"
_GUI_TOKEN_PATH = "/app/.gui_token"
_ACTIONS = {"click", "double_click", "drag", "type", "key", "scroll", "wait"}


def _error_detail(result: Any) -> str:
    return (result.stderr or result.stdout or "không có chi tiết lỗi").strip()


async def _exec(environment: BaseEnvironment, command: str, timeout_sec: int, purpose: str) -> str:
    result = await environment.exec(command, timeout_sec=max(1, timeout_sec))
    if result.return_code != 0:
        raise RuntimeError(f"{purpose}: {_error_detail(result)}")
    return result.stdout or ""


async def screenshot_x11(environment: BaseEnvironment, timeout_sec: int) -> str:
    """Chụp màn hình X11 hiện tại và trả về PNG data URL."""
    command = (
        'tmp="$(mktemp /tmp/vjpel-screen-XXXXXX.png)" && '
        'trap \'rm -f "$tmp"\' EXIT && '
        'DISPLAY=:99 import -window root "$tmp" && '
        'base64 -w0 "$tmp"'
    )
    encoded = await _exec(environment, command, timeout_sec, "Không chụp được màn hình X11")
    if not encoded.strip():
        raise RuntimeError("Không chụp được màn hình X11: ảnh rỗng")
    return f"data:image/png;base64,{encoded.strip()}"


async def screenshot_gui(environment: BaseEnvironment, timeout_sec: int) -> str:
    """Lấy PNG từ API screenshot của desktop Chromium và trả về PNG data URL."""
    command = (
        'set -o pipefail; '
        f'token="$(cat {shlex.quote(_GUI_TOKEN_PATH)})" && '
        f'curl -fsS -H "Authorization: Bearer $token" {shlex.quote(_GUI_URL + "/v1/screenshot")} '
        '| base64 -w0'
    )
    encoded = await _exec(environment, command, timeout_sec, "Không lấy được screenshot từ gui.local")
    if not encoded.strip():
        raise RuntimeError("Không lấy được screenshot từ gui.local: ảnh rỗng")
    return f"data:image/png;base64,{encoded.strip()}"


async def _gui_request(
    environment: BaseEnvironment,
    method: str,
    path: str,
    timeout_sec: int,
    payload: dict[str, Any] | None = None,
) -> str:
    """Gửi request được task cho phép tới gui.local, dùng token trong container."""
    if method not in {"GET", "POST"}:
        raise ValueError(f"HTTP method không hỗ trợ: {method}")
    url = _GUI_URL + path
    parts = [
        "set -o pipefail;",
        f'token="$(cat {shlex.quote(_GUI_TOKEN_PATH)})" &&',
        f"curl -fsS -X {method} -H \"Authorization: Bearer $token\"",
    ]
    if payload is not None:
        body = base64.b64encode(json.dumps(payload, ensure_ascii=False).encode("utf-8")).decode("ascii")
        parts.append('-H "Content-Type: application/json"')
        parts.append(f"--data-binary \"$(printf '%s' {shlex.quote(body)} | base64 -d)\"")
    parts.append(shlex.quote(url))
    return await _exec(environment, " ".join(parts), timeout_sec, f"Request {method} {path} thất bại")


