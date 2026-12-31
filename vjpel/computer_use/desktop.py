"""Screen tasks: screenshots, mouse and keyboard.

The model always sees the action protocol in schemas.json. Each `Screen` class translates it for one kind of desktop,
so supporting another desktop API means adding one class and one line in `find_screen`.
"""

import json
import re
import shlex
from typing import Any, Protocol

from vjpel.container import CommandError, Container, ToolResult

Action = dict[str, Any]


class Screen(Protocol):
    def screenshot_command(self) -> str:
        """Shell command that writes a PNG of the screen to stdout."""

    def action_command(self, action: Action) -> str:
        """Shell command that performs one action, and fails when the action is invalid."""

    def is_bypass(self, command: str) -> bool:
        """Whether a shell command of the model goes around `computer_action`."""


class HttpScreen:
    """Desktop behind an HTTP API: GET <base>/screenshot, POST <base>/action. The API validates the actions itself."""

    def __init__(self, base_url: str, token_path: str) -> None:
        self.base_url = base_url
        self.token_path = token_path

    def _curl(self, endpoint: str, *options: str) -> str:
        token = f'-H "Authorization: Bearer $(cat {shlex.quote(self.token_path)})"'
        return " ".join(["curl -sS --fail-with-body", token, *options, shlex.quote(f"{self.base_url}/{endpoint}")])

    def screenshot_command(self) -> str:
        return self._curl("screenshot")

    def action_command(self, action: Action) -> str:
        body = shlex.quote(json.dumps(action, ensure_ascii=False))
        return self._curl("action", "-H 'Content-Type: application/json'", f"--data-binary {body}")

    def is_bypass(self, command: str) -> bool:
        host = re.escape(self.base_url.split("/")[2].split(":")[0])
        places = rf"{host}|{re.escape(self.token_path)}|/etc/hosts"
        return bool(re.search(rf"{places}|\b(curl|wget|urllib|import requests|requests\.\w+\()", command))


class X11Screen:
    """X display inside the task container, driven with ImageMagick and xdotool."""

    BUTTONS = {"left": 1, "middle": 2, "right": 3}
    # Names used by the action protocol -> X keysyms. Other keys (letters, F1...) have the same name.
    KEYSYMS = {
        "enter": "Return",
        "return": "Return",
        "escape": "Escape",
        "space": "space",
        "win": "super",
        "tab": "Tab",
        "esc": "Escape",
        "backspace": "BackSpace",
        "delete": "Delete",
        "insert": "Insert",
        "up": "Up",
        "down": "Down",
        "left": "Left",
        "right": "Right",
        "home": "Home",
        "end": "End",
        "pageup": "Prior",
        "pagedown": "Next",
        **{f"f{n}": f"F{n}" for n in range(1, 13)},
    }

    def __init__(self, display: str) -> None:
        self.display = display

    def screenshot_command(self) -> str:
        return f"DISPLAY={self.display} import -window root png:-"

    def action_command(self, action: Action) -> str:
        kind = action["type"]
        if kind == "wait":
            return f"sleep {min(10.0, max(0.0, float(action['seconds'])))}"
        return f"DISPLAY={self.display} xdotool {self._xdotool(kind, action)}"

    def is_bypass(self, command: str) -> bool:
        return bool(re.search(r"\bxdotool\b|\bimport -window\b|\bscrot\b", command))

    def _xdotool(self, kind: str, action: Action) -> str:
        if kind == "type":
            # Not faster: a short delay loses Vietnamese accents.
            return f"type --clearmodifiers --delay 20 -- {shlex.quote(action['text'])}"
        if kind == "key":
            keys = "+".join(self.KEYSYMS.get(key.lower(), key) for key in action["keys"])
            return f"key --clearmodifiers {shlex.quote(keys)}"

        if kind not in ("click", "double_click", "drag", "scroll"):
            raise ValueError(f"không có thao tác {kind!r}")
        move = f"mousemove {int(action['x'])} {int(action['y'])}"
        if kind == "scroll":
            dy = int(action["dy"])
            if not dy:
                raise ValueError("dy phải khác 0")
            return f"{move} click --repeat {abs(dy)} {5 if dy > 0 else 4}"
        button = self.BUTTONS[action.get("button", "left")]
        if kind == "drag":
            target = f"{int(action['to_x'])} {int(action['to_y'])}"
            return f"{move} mousedown {button} mousemove --sync {target} mouseup {button}"
        return f"{move} click --repeat {2 if kind == 'double_click' else 1} --delay 80 {button}"


def find_screen(instruction: str) -> Screen | None:
    """Read the desktop's address from the task text. None means that the task has no screen."""
    token = re.search(r"/[\w./-]*token\b", instruction)
    url = re.search(r"https?://[\w.-]+(?::\d+)?", instruction)
    if token and url:
        return HttpScreen(f"{url.group()}/v1", token.group())
    display = re.search(r"DISPLAY=(:\d+)", instruction)
    return X11Screen(display.group(1)) if display else None


class DesktopTools:
    PROMPT = (
        "Bài thao tác trên màn hình: chỉ dùng ảnh chụp, chuột và bàn phím qua `computer_action`, không tìm đường "
        "vòng vào dữ liệu phía sau. Lần đầu gọi với `actions` là [] để xem màn hình. Lần nào cũng nhận ảnh sau thao "
        "tác, không cần chụp lại. Tài liệu có liên kết trên phần mềm thì mở và đọc ngay trên màn hình. "
        "Gộp các thao tác chắc chắn (bấm vào ô, ctrl+a, gõ chữ, tab) vào một lần gọi. "
        "Không chụp hay bấm chuột bằng `run_shell` (curl, xdotool, import): ảnh đã đổi thang tọa độ nên sẽ bấm lệch. "
        "Trước khi bấm Lưu/Duyệt/Từ chối, nhìn ảnh để chắc đúng bản ghi và chữ tiếng Việt đủ dấu."
    )
    SETTLE_SECONDS = 0.7  # time for the app to redraw before the screenshot
    # Side of the square image sent to the model. Some models answer in pixels, others on a 0-1000 scale whatever the
    # image size; on a 1000x1000 image both mean the same point.
    SCALE = 1000

    def __init__(self, container: Container, screen: Screen) -> None:
        self.container = container
        self.screen = screen
        self.size: tuple[int, int] | None = None  # real width and height, read once
        self.last_image = ""

    async def look(self, mark: list[int] | None = None) -> str:
        """Screenshot as a data URL, with a red circle around `mark` if given.

        Dates are left out of the PNG, so equal screens give equal images."""
        if self.size is None:
            command = f"set -o pipefail; {self.screen.screenshot_command()} | identify -format '%w %h' -"
            width, height = (await self.container.run(command)).split()
            self.size = int(width), int(height)
        circle = ""
        if mark:
            x, y = mark
            circle = f"-fill none -stroke red -strokewidth 3 -draw 'circle {x},{y} {x + 10},{y}' "
        resize = f"-resize '{self.SCALE}x{self.SCALE}!'"
        square = f"convert - {resize} {circle}-define png:exclude-chunks=date,time png:-"
        return await self.container.image(f"{self.screen.screenshot_command()} | {square}")

    def to_pixels(self, action: Action) -> Action:
        """Turn the points of the model ("at", "to") into the pixel fields that a Screen takes."""
        action = dict(action)
        for field, names in (("at", ("x", "y")), ("to", ("to_x", "to_y"))):
            if field in action:
                point = action.pop(field)
                for name, value, side in zip(names, point, self.size, strict=True):
                    if not 0 <= value <= self.SCALE:
                        raise ValueError(f"{field}={point} nằm ngoài ảnh 0-{self.SCALE}")
                    action[name] = min(side - 1, round(value * side / self.SCALE))
        return action

    async def computer_action(self, actions: list[Action]) -> ToolResult:
        """Run the actions in order, stop at the first error, and return one screenshot. No actions: only look."""
        report, point = [], None
        if self.size is None:
            self.last_image = await self.look()
        for number, action in enumerate(actions, 1):
            try:
                await self.container.run(self.screen.action_command(self.to_pixels(action)))
            except (CommandError, KeyError, TypeError, ValueError) as error:
                report.append(f"{number}. LỖI {type(error).__name__}: {error}. Các thao tác sau chưa chạy.")
                break
            report.append(f"{number}. {action['type']}: xong")
            point = action.get("at", point)
        if actions:
            await self.container.run(f"sleep {self.SETTLE_SECONDS}")
        previous, image = self.last_image, await self.look()
        self.last_image = image
        if actions and image == previous:
            report.append("MÀN HÌNH KHÔNG ĐỔI: thao tác chưa có tác dụng, đừng lặp lại y hệt.")
            if point:
                report.append(f"Vòng đỏ trên ảnh là chỗ vừa bấm {point}. Nếu lệch khỏi nút thì chỉnh tọa độ.")
                image = await self.look(point)
        return ToolResult("\n".join([*report, "Ảnh màn hình hiện tại ở tin nhắn kế tiếp."]), [image])
