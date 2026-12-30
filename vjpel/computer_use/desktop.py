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


