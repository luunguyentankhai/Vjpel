"""Tools for Excel files and (scanned) PDFs. Each function takes the Toolbox and runs commands in the task container."""

import shlex
from pathlib import Path

from vjpel.tools import ToolResult, Toolbox, clip

MAX_PAGE_IMAGES = 3  # same as Config.max_images: more would be trimmed before the model sees them
MIN_TEXT = 20  # non-blank characters; a page with fewer is treated as a scan
EXCEL_DUMP = (Path(__file__).parent / "excel_dump.py").read_text(encoding="utf-8")
ENSURE_OPENPYXL = (
    "python3 -c 'import openpyxl' 2>/dev/null || pip install -q --disable-pip-version-check "
    "--break-system-packages openpyxl==3.1.5 >&2"
)


async def run(box: Toolbox, command: str) -> str:
    result = await box.environment.exec(command, timeout_sec=box._timeout())
    if result.return_code != 0:
        raise RuntimeError(f"{result.stderr or ''}{result.stdout or ''}".strip() or f"exit {result.return_code}")
    return result.stdout or ""


async def read_excel(box: Toolbox, path: str, sheet: str, start_row: str) -> ToolResult:
    # Leave room for the header lines so that clip() never cuts the middle of the table.
    args = " ".join(shlex.quote(a) for a in (path, sheet, str(int(start_row or 1)), str(box.max_output - 2000)))
    output = await run(box, f"({ENSURE_OPENPYXL}) && python3 -c {shlex.quote(EXCEL_DUMP)} {args}")
    return ToolResult(clip(output, box.max_output))


def parse_pages(pages: str, total: int) -> range:
    """'' = from page 1 to the end, '3' = one page, '2-5' = a span."""
    first, _, last = pages.strip().partition("-")
    start = int(first or 1)
    end = int(last) if last else (start if first and "-" not in pages else total)
    if not 1 <= start <= min(end, total):
        raise ValueError(f"trang {pages!r} không hợp lệ, file có {total} trang")
    return range(start, min(end, total) + 1)


async def read_pdf(box: Toolbox, path: str, pages: str, mode: str) -> ToolResult:
    quoted = shlex.quote(path)
    info = await run(box, f"pdfinfo {quoted}")
    total = next(int(line.split()[1]) for line in info.splitlines() if line.startswith("Pages:"))
    parts, images, size = [f"{path}: {total} trang"], [], 0
    for page in parse_pages(pages, total):
        text = "" if mode == "image" else await run(box, f"pdftotext -f {page} -l {page} -layout {quoted} -")
        scanned = len("".join(text.split())) < MIN_TEXT
        full = len(images) >= MAX_PAGE_IMAGES if scanned else size > 0 and size + len(text) > box.max_output - 1000
        if full:
            parts.append(f'...CÒN NỮA: ghi lại số liệu đã đọc, rồi gọi read_pdf với pages="{page}-{total}"')
            break
        if scanned:
            image = await run(
                box,
                f'd=$(mktemp -d) && pdftoppm -f {page} -l {page} -singlefile -png -scale-to 1600 {quoted} "$d/p" '
                '&& base64 -w0 "$d/p.png"; status=$?; rm -rf "$d"; exit $status',
            )
            images.append(f"data:image/png;base64,{image.strip()}")
            parts.append(f"--- Trang {page}: ảnh scan, xem ở ảnh thứ {len(images)} bên dưới ---")
        else:
            size += len(text)
            parts.append(f"--- Trang {page} ---\n{text.rstrip()}")
    return ToolResult(clip("\n".join(parts), box.max_output), image_urls=images)
