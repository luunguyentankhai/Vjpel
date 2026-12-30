import base64
import json
import re
import shlex
from typing import Any

from harbor.environments.base import BaseEnvironment

_GUI_URL = "http://gui.local:8000"
_GUI_TOKEN_PATH = "/app/.gui_token"
_ACTIONS = {"click", "double_click", "drag", "type", "key", "scroll", "wait"}


def detect_desktop_backend(instruction: str) -> str | None:
    """Chọn backend theo giao thức desktop được nêu trong instruction."""
    text = instruction.casefold()

    uses_gui_api = (
        "gui.local:8000" in text
        or "/v1/screenshot" in text
        or "/v1/action" in text
    )
    uses_x11 = (
        "display=:99" in text
        or "xdotool" in text
        or "xvfb :99" in text
    )

    if uses_gui_api and uses_x11:
        raise ValueError("Instruction có dấu hiệu của cả GUI API và X11.")
    if uses_gui_api:
        return "gui"
    if uses_x11:
        return "x11"
    return None


def _error_detail(result: Any) -> str:
    return (result.stderr or result.stdout or "không có chi tiết lỗi").strip()


async def _exec(environment: BaseEnvironment, command: str, timeout_sec: int, purpose: str) -> str:
    result = await environment.exec(command, timeout_sec=max(1, timeout_sec))
    if result.return_code != 0:
        raise RuntimeError(f"{purpose}: {_error_detail(result)}")
    return result.stdout or ""


def _validate_action(action: dict[str, Any]) -> str:
    if not isinstance(action, dict):
        raise ValueError("action phải là một JSON object")
    name = action.get("action")
    if name not in _ACTIONS:
        raise ValueError(f"action không hỗ trợ: {name!r}")
    return name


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
        f"curl -sS -X {method} -H \"Authorization: Bearer $token\"",
    ]
    if payload is not None:
        body = base64.b64encode(json.dumps(payload, ensure_ascii=False).encode("utf-8")).decode("ascii")
        parts.append('-H "Content-Type: application/json"')
        parts.append(f"--data-binary \"$(printf '%s' {shlex.quote(body)} | base64 -d)\"")
    parts.append("-w '\\n__HTTP_STATUS__:%{http_code}'")
    parts.append(shlex.quote(url))
    response = await _exec(environment, " ".join(parts), timeout_sec, f"Request {method} {path} thất bại")
    body, marker, status_text = response.rpartition("\n__HTTP_STATUS__:")
    if not marker:
        raise RuntimeError(f"Request {method} {path}: không đọc được HTTP status")
    if not status_text.startswith("2"):
        detail = body.strip() or "không có response body"
        raise RuntimeError(f"Request {method} {path} trả HTTP {status_text}: {detail}")
    return body


async def action_gui(
    environment: BaseEnvironment, action: dict[str, Any], timeout_sec: int
) -> str:
    """Gửi một action JSON theo protocol của desktop Chromium task."""
    _validate_action(action)
    # GUI API calls its discriminator `type`; the internal/tool protocol uses `action`.
    payload = {"type": action["action"], **{key: value for key, value in action.items() if key != "action"}}
    response = await _gui_request(environment, "POST", "/v1/action", timeout_sec, payload)
    return response.strip() or "Đã gửi action tới gui.local."


def _number(action: dict[str, Any], field: str) -> int:
    value = action.get(field)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"action.{field} phải là số")
    return int(value)


async def action_x11(
    environment: BaseEnvironment, action: dict[str, Any], timeout_sec: int
) -> str:
    """Chuyển action chuẩn nội bộ thành lệnh xdotool trên DISPLAY=:99.

    Payload tọa độ: click/double_click {x,y[,button]}, 
    drag {from_x,from_y,to_x,to_y},
    scroll {x,y,direction,amount}. 
    type dùng {text}; key dùng {key}; wait dùng {ms}.
    """
    name = _validate_action(action)
    button = action.get("button", "left")
    buttons = {"left": 1, "middle": 2, "right": 3}

    if name in {"click", "double_click"}:
        x, y = _number(action, "x"), _number(action, "y")
        if button not in buttons:
            raise ValueError("button phải là left, middle hoặc right")
        count = 2 if name == "double_click" else 1
        command = f"DISPLAY=:99 xdotool mousemove {x} {y} click --repeat {count} {buttons[button]}"

    elif name == "drag":
        x1, y1 = _number(action, "from_x"), _number(action, "from_y")
        x2, y2 = _number(action, "to_x"), _number(action, "to_y")
        if button not in buttons:
            raise ValueError("button phải là left, middle hoặc right")
        command = (
            f"DISPLAY=:99 xdotool mousemove {x1} {y1} mousedown {buttons[button]} "
            f"mousemove --sync {x2} {y2} mouseup {buttons[button]}"
        )

    elif name == "type":
        text = action.get("text")
        if not isinstance(text, str):
            raise ValueError("action.text phải là chuỗi")
        command = f"DISPLAY=:99 xdotool type --clearmodifiers --delay 1 -- {shlex.quote(text)}"

    elif name == "key":
        key = action.get("key")
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_+.-]+", key):
            raise ValueError("action.key chứa ký tự không hợp lệ")
        command = f"DISPLAY=:99 xdotool key {shlex.quote(key)}"
        
    elif name == "scroll":
        x, y = _number(action, "x"), _number(action, "y")
        direction = action.get("direction")
        button_id = {"up": 4, "down": 5, "left": 6, "right": 7}.get(direction)
        amount = _number(action, "amount")
        if button_id is None or not 1 <= amount <= 20:
            raise ValueError("scroll cần direction up/down/left/right và amount từ 1 đến 20")
        command = f"DISPLAY=:99 xdotool mousemove {x} {y} click --repeat {amount} {button_id}"
    else:  # wait
        milliseconds = _number(action, "ms")
        if not 0 <= milliseconds <= min(timeout_sec, 30) * 1000:
            raise ValueError("wait.ms vượt giới hạn cho phép")
        command = f"sleep {milliseconds / 1000:.3f}"

    output = await _exec(environment, command, timeout_sec, f"Action X11 {name} thất bại")
    return output.strip() or f"Đã thực hiện action X11: {name}."
