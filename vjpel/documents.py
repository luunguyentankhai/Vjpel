"""Reading files: text, office documents, PDFs (text and scans) and images."""

import re
import shlex
from pathlib import Path

from vjpel.container import CommandError, Container, ToolResult


class DocumentTools:
    MAX_PAGE_IMAGES = 3  # same as Config.max_images: more would be trimmed before the model sees them
    MIN_TEXT = 20  # non-blank characters; a PDF page with fewer is treated as a scan
    BIG_PICTURE = 8  # square inches, a twelfth of an A4 page: more than a logo, a stamp or a signature
    SHORT_TEXT = 300  # a page with a big picture and less text than this is a scan with a typed header
    IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff"}
    PRELOAD_SUFFIXES = {".pdf", ".docx", ".xlsx", ".csv", ".txt", ".xml", ".log"}
    MAX_PRELOAD = 12_000  # characters added to the task, which is sent again with every model call

    def __init__(self, container: Container) -> None:
        self.container = container

    async def view_image(self, path: str, pages: str = "") -> ToolResult:
        wanted, note = range(1, 2), ""
        if Path(path).suffix.lower() in (".tif", ".tiff"):  # the only picture format with pages
            total = len((await self.container.run(f"identify {shlex.quote(path)}")).splitlines())
            wanted = self.parse_pages(pages, total)
            note = f" Có {total} trang, đây là trang {wanted[0]}-{wanted[: self.MAX_PAGE_IMAGES][-1]}."
            if len(wanted) > self.MAX_PAGE_IMAGES:
                note += f' CÒN NỮA: gọi read_doc với pages="{wanted[self.MAX_PAGE_IMAGES]}-{wanted[-1]}"'
        images = [
            await self.container.image(
                f"convert {shlex.quote(f'{path}[{page - 1}]')} -auto-orient -resize '2000x2000>' png:-"
            )
            for page in wanted[: self.MAX_PAGE_IMAGES]
        ]
        return ToolResult(f"Ảnh {path} ở tin nhắn kế tiếp.{note}", image_urls=images)

    async def read_doc(
        self, path: str, pages: str = "", sheet: str = "", start_row: int | str = 1, as_image: bool | str = False
    ) -> ToolResult:
        suffix = Path(path).suffix.lower()
        if suffix == ".pdf":
            return await self._read_pdf(path, str(pages), str(as_image).lower() == "true")
        if suffix in self.IMAGE_SUFFIXES:
            return await self.view_image(path, str(pages))
        # Leave room for the header lines so that clip() never cuts the middle of a table.
        limit = self.container.max_output - 2000
        output = await self.container.helper("doc_helper.py", path, sheet, int(start_row or 1), limit)
        return ToolResult(self.container.clip(output))

    async def preload(self, instruction: str) -> str:
        """The file list and the text of the documents named in the task, to save the model calls that only read.
        Scans and long files are left for the model to open."""
        listing = await self.container.run("find /app -type f -not -path '*/output/*' | sort | head -200")
        paths, parts, size = listing.splitlines(), [], 0
        for path in map(Path, paths):
            if path.suffix.lower() not in self.PRELOAD_SUFFIXES or path.name not in instruction:
                continue
            try:
                result = await self.read_doc(str(path))
            except Exception:  # also timeouts and broken files; the model can still open it and see the error itself
                continue
            if result.image_urls or "CÒN NỮA" in result.text or size + len(result.text) > self.MAX_PRELOAD:
                continue
            size += len(result.text)
            parts.append(f"=== {path} ===\n{result.text}")
        files = "\n".join(path for path in paths if path.startswith("/app/files/"))
        if not files and not parts:
            return ""
        return "\n\n".join(["\n\n[Máy đã liệt kê và đọc sẵn, không cần đọc lại]\nFile hiện có:\n" + files, *parts])

    @staticmethod
    def parse_pages(pages: str, total: int) -> range:
        """'' = the whole file, '3' = one page, '2-5' = a span, '2-' = from page 2 to the end."""
        first, dash, last = re.sub(r"[^\d-]", "", pages).partition("-")  # "all" = the whole file
        start = int(first or 1)
        end = int(last) if last else (start if first and not dash else total)
        if not 1 <= start <= min(end, total):
            raise ValueError(f"trang {pages!r} không hợp lệ, file có {total} trang")
        return range(start, min(end, total) + 1)

    async def _pictures(self, quoted: str, pages: range) -> dict[int, float]:
        """Page -> area in square inches of its largest picture."""
        output = await self.container.run(f"pdfimages -list -f {pages[0]} -l {pages[-1]} {quoted} || true")
        areas: dict[int, float] = {}
        for row in map(str.split, output.splitlines()[2:]):
            page, width, height, x_ppi, y_ppi = (int(row[i]) for i in (0, 3, 4, 12, 13))
            areas[page] = max(areas.get(page, 0), width / max(x_ppi, 1) * height / max(y_ppi, 1))
        return areas

    async def _read_pdf(self, path: str, pages: str, as_image: bool) -> ToolResult:
        quoted = shlex.quote(path)
        try:
            info = await self.container.run(f"pdfinfo {quoted}")
        except CommandError as error:
            if "password" in str(error):
                raise CommandError(f"PDF có mật khẩu. Biết mật khẩu thì dùng run_shell: pdftotext -upw 'MẬT KHẨU' {quoted} -")
            raise
        total = next(int(line.split()[1]) for line in info.splitlines() if line.startswith("Pages:"))
        wanted = self.parse_pages(pages, total)
        texts, pictures = [""] * len(wanted), {}
        if not as_image:
            pictures = await self._pictures(quoted, wanted)
            command = f"pdftotext -f {wanted[0]} -l {wanted[-1]} -layout {quoted} -"
            texts = (await self.container.run(command)).split("\f")  # every page ends with a form feed

        parts, images, size = [f"{path}: {total} trang"], [], 0
        for page, text in zip(wanted, texts):
            length = len("".join(text.split()))
            covered = pictures.get(page, 0) > self.BIG_PICTURE
            scanned = length < self.MIN_TEXT or covered and length < self.SHORT_TEXT
            if scanned:
                full = len(images) >= self.MAX_PAGE_IMAGES
            else:
                full = size > 0 and size + len(text) > self.container.max_output - 1000
            if full:
                parts.append(f'...CÒN NỮA: ghi lại số liệu đã đọc, rồi gọi read_doc với pages="{page}-{wanted[-1]}"')
                if not scanned:
                    saved = f"/tmp/_text/{Path(path).name}.txt"
                    await self.container.run(f"mkdir -p /tmp/_text && pdftotext -layout {quoted} {shlex.quote(saved)}")
                    parts.append(f"Toàn văn {total} trang đã lưu ở {saved}, không cần đọc lại từng trang.")
                    table = saved.removesuffix(".txt") + ".csv"
                    try:
                        rows = int(await self.container.helper("pdf_table.py", path, table))
                    except (CommandError, ValueError):  # the text above is still there
                        rows = 0
                    if rows:
                        parts.append(
                            f"BẢNG đã tách sẵn ô, đã nối ô bị xuống dòng: {table} ({rows} dòng, đọc bằng csv.reader). Dùng "
                            "file này để tính, đối chiếu vài dòng với toàn văn; chữ bị ngắt giữa chừng có thể dư dấu cách. "
                            "Đoạn văn, ghi chú ngoài bảng thì đọc ở toàn văn."
                        )
                break
            if scanned:
                command = f"pdftoppm -f {page} -l {page} -singlefile -png -scale-to 1600 {quoted}"
                images.append(await self.container.image(command))
                parts.append(f"--- Trang {page}: xem ở ảnh thứ {len(images)} bên dưới ---\n{text.strip()}".rstrip())
            else:
                size += len(text)
                note = " (có ảnh lớn, xem thêm bằng as_image=true)" if covered else ""
                parts.append(f"--- Trang {page}{note} ---\n{text.rstrip()}")
        return ToolResult(self.container.clip("\n".join(parts)), image_urls=images)
