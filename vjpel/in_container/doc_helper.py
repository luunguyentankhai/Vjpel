"""Runs INSIDE the task container: print an office, mail, archive or text file. argv: path sheet start_row limit"""

import gzip
import re
import subprocess
import sys
import tarfile
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Iterator
from email import policy
from email.parser import BytesParser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))  # when imported by the self-check
from vietnamese import decode, detect  # noqa: E402
from web_helper import PageParser  # noqa: E402

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
# A longer line, such as a JSON file without line breaks, is printed in pieces that end at a separator.
PIECE = re.compile(r".{1,4000}(?:[\s,;>]|$)|.{1,4000}")
MODERN = {  # kinds that LibreOffice converts first
    **dict.fromkeys((".xls", ".xlsb", ".ods"), "xlsx"),
    **dict.fromkeys((".doc", ".rtf", ".odt"), "docx"),
    **dict.fromkeys((".ppt", ".odp"), "pptx"),
}
UNPACKED = Path("/tmp/_unpacked")  # pictures of Word files, attachments of mails


def convert(path: Path, kind: str) -> Path:
    """Let LibreOffice save the file as another kind. Its own profile, so it also runs beside another soffice."""
    folder = Path(tempfile.mkdtemp())
    profile = f"-env:UserInstallation=file://{folder}/profile"
    command = ["soffice", profile, "--headless", "--convert-to", kind, "--outdir", str(folder), str(path)]
    try:
        subprocess.run(command, capture_output=True, timeout=75)
    except (OSError, subprocess.TimeoutExpired) as error:
        sys.exit(f"không đổi được {path.name} sang {kind}: {error}")
    result = folder / f"{path.stem}.{kind}"
    if not result.is_file():
        sys.exit(f"LibreOffice không mở được {path.name} (hỏng, có mật khẩu, hoặc sai đuôi); xem bằng run_shell: file")
    return result


class Printer:
    """Prints numbered lines up to a size limit, then says how to read the rest."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.used = 0

    def line(self, number: int, text: str, resume: str = "") -> None:
        if self.used and self.used + len(text) > self.limit:  # always print one line, so paging moves on
            print(f"...CÒN NỮA: gọi lại read_doc với {resume}start_row={number}")
            if resume:
                print("Bảng lớn: xem cấu trúc là đủ, rồi dùng openpyxl trong run_shell để tính, không đọc hết từng dòng.")
            sys.exit()
        self.used += len(text) + 1
        print(text)


def print_xlsx(path: Path, only: str, start: int, printer: Printer) -> None:
    import openpyxl  # installed by Container.install; the other formats do not need it
    from openpyxl.utils import get_column_letter

    formulas = openpyxl.load_workbook(path)
    values = openpyxl.load_workbook(path, data_only=True)
    used = (s.iter_rows(s.min_row, s.max_row, s.min_column) for s in formulas.worksheets)  # iter_rows() adds cells from A1
    cells = (c for rows in used for row in rows for c in row if c.data_type == "f")
    if any(values[c.parent.title][c.coordinate].value is None for c in cells):  # saved by a program, never calculated
        values = openpyxl.load_workbook(convert(path, "xlsx"), data_only=True)
    if only not in formulas.sheetnames:  # names may begin or end with a space, which models leave out
        only = next((name for name in formulas.sheetnames if name.strip() == only.strip()), only)
    if only and only not in formulas.sheetnames:
        sys.exit(f"không có sheet {only!r}; các sheet: {formulas.sheetnames}")

    print("Các sheet:", " | ".join(f"{s.title} ({s.dimensions}, {s.sheet_state})" for s in formulas.worksheets))
    for sheet in [formulas[only]] if only else formulas.worksheets:
        print(f"\n## {sheet.title}")
        if sheet.merged_cells.ranges:
            print("Ô gộp:", ", ".join(sorted(map(str, sheet.merged_cells.ranges))))
        spans = [(d.min, d.max) for d in sheet.column_dimensions.values() if d.hidden]
        if hidden := [get_column_letter(i) for low, high in sorted(spans) for i in range(low, min(high, sheet.max_column) + 1)]:
            print("Cột ẩn từ:", ", ".join(hidden))
        for row in sheet.iter_rows(min_row=start):
            filled = [c for c in row if c.value is not None or c.comment]
            cells = [cell_text(c, values[sheet.title][c.coordinate].value) for c in filled]
            if cells:
                number = row[0].row
                mark = "(ẩn) " if sheet.row_dimensions[number].hidden else ""
                printer.line(number, mark + " | ".join(cells), f'sheet="{sheet.title}", ')


def cell_text(cell, value) -> str:
    if cell.data_type == "f":
        text = f"{getattr(cell.value, 'text', cell.value)} → {value!r}"
    elif hasattr(value, "isoformat"):
        text = value.isoformat()
    else:
        text = repr(value)
    if cell.font.strike:
        text += " [gạch bỏ]"
    if cell.comment:
        text += f" [ghi chú: {cell.comment.text}]"
    return f"{cell.coordinate}={text}"


class Numbering:
    """The labels that Word writes in front of numbered paragraphs, such as "Điều 2."; they are not in the text."""

    def __init__(self, archive: zipfile.ZipFile) -> None:
        self.numbers: dict[str, tuple[str, dict[int, ET.Element]]] = {}  # numId -> abstract id, level -> definition
        self.restarts: dict[tuple[str, int], int] = {}
        self.styles: dict[str, ET.Element] = {}
        self.counts: dict[tuple[str, int], int] = {}
        names = archive.namelist()
        if "word/numbering.xml" in names:
            root = ET.fromstring(archive.read("word/numbering.xml"))
            levels = {
                a.get(f"{W}abstractNumId"): {int(level.get(f"{W}ilvl")): level for level in a.iter(f"{W}lvl")}
                for a in root.iter(f"{W}abstractNum")
            }
            for num in root.iter(f"{W}num"):
                number, abstract = num.get(f"{W}numId"), num.find(f"{W}abstractNumId").get(f"{W}val")
                self.numbers[number] = (abstract, levels.get(abstract, {}))
                for change in num.iter(f"{W}lvlOverride"):
                    if (start := change.find(f"{W}startOverride")) is not None:
                        self.restarts[number, int(change.get(f"{W}ilvl"))] = int(start.get(f"{W}val"))
        if "word/styles.xml" in names:
            root = ET.fromstring(archive.read("word/styles.xml"))
            self.styles = {style.get(f"{W}styleId"): style for style in root.iter(f"{W}style")}

    @staticmethod
    def value(parent: ET.Element | None, path: str) -> str | None:
        found = parent.find("/".join(W + part for part in path.split("/"))) if parent is not None else None
        return found.get(f"{W}val") if found is not None else None

    def label(self, paragraph: ET.Element) -> str:
        number, level = self.value(paragraph, "pPr/numPr/numId"), self.value(paragraph, "pPr/numPr/ilvl")
        style = self.styles.get(self.value(paragraph, "pPr/pStyle"))
        while style is not None and number is None:
            number, level = self.value(style, "pPr/numPr/numId"), level or self.value(style, "pPr/numPr/ilvl")
            style = self.styles.get(self.value(style, "basedOn"))
        if number not in self.numbers:
            return ""
        abstract, levels = self.numbers[number]
        depth = int(level or 0)
        if depth not in levels:
            return ""
        first = self.restarts.pop((number, depth), None)
        starts = {n: int(self.value(definition, "start") or 1) for n, definition in levels.items()}
        self.counts[abstract, depth] = first or self.counts.get((abstract, depth), starts[depth] - 1) + 1
        for deeper in range(depth + 1, 9):
            self.counts.pop((abstract, deeper), None)

        legal = levels[depth].find(f"{W}isLgl") is not None  # "1.1" also below "Chương I"

        def shown(match: re.Match) -> str:
            n = int(match[1]) - 1
            kind = None if legal else self.value(levels.get(n), "numFmt")
            return self.written(self.counts.get((abstract, n), starts.get(n, 1)), kind)

        if self.value(levels[depth], "numFmt") == "bullet":
            return "- "
        text = re.sub(r"%(\d)", shown, self.value(levels[depth], "lvlText") or "")
        return f"{text} " if text else ""

    @staticmethod
    def written(count: int, kind: str | None) -> str:
        if kind in ("lowerLetter", "upperLetter"):
            text = chr(ord("a") + (count - 1) % 26) * ((count - 1) // 26 + 1)
        elif kind in ("lowerRoman", "upperRoman"):
            text = ""
            for size, sign in zip((100, 90, 50, 40, 10, 9, 5, 4, 1), "c xc l xl x ix v iv i".split()):
                text += sign * (count // size)
                count %= size
        else:
            return str(count)
        return text.upper() if kind.startswith("upper") else text


class Docx:
    """Paragraphs, tables, headers, footers and notes of a Word file, with struck-through text marked."""

    PARTS = r"word/(document|header\d*|footer\d*|footnotes|comments)\.xml"
    EMBED = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"

    def __init__(self, path: Path) -> None:
        self.path = path

    def lines(self) -> Iterator[str]:
        with zipfile.ZipFile(self.path) as archive:
            self.numbering = Numbering(archive)
            for name in sorted(n for n in archive.namelist() if re.fullmatch(self.PARTS, n)):
                root = ET.fromstring(archive.read(name))
                for parent in [*root.iter()]:
                    for child in [c for c in parent if c.tag.endswith("}Fallback")]:
                        parent.remove(child)  # a second copy of a text box, for old versions of Word
                self.pictures = self._pictures(archive, name)
                body = root.find(f"{W}body")
                found = [line for line in self._blocks(root if body is None else body) if line.strip()]
                if found:
                    yield f"--- {Path(name).stem} ---"
                    yield from found

    def _pictures(self, archive: zipfile.ZipFile, part: str) -> dict[str, Path]:
        """Unpack the pictures of one part: relation id -> file."""
        relations = f"word/_rels/{Path(part).name}.rels"
        if relations not in archive.namelist():
            return {}
        links = {r.get("Id"): f"word/{r.get('Target')}" for r in ET.fromstring(archive.read(relations))}
        folder = UNPACKED / self.path.name
        return {
            key: Path(archive.extract(name, folder))
            for key, name in links.items()
            if name.startswith("word/media/") and name in archive.namelist()
        }

    def _blocks(self, parent: ET.Element) -> Iterator[str]:
        for child in parent:
            if child.tag == f"{W}p":
                yield self._text(child)
            elif child.tag == f"{W}tbl":
                for row in child.iter(f"{W}tr"):
                    yield " | ".join(" ".join(self._text(cell).split()) for cell in row.iter(f"{W}tc"))
            else:  # content controls, footnotes and comments wrap paragraphs
                yield from self._blocks(child)

    def _text(self, element: ET.Element) -> str:
        parts = []
        for node in element.iter():
            if node.tag == f"{W}p":
                if parts:
                    parts.append(" ")
                if label := self.numbering.label(node):
                    parts.append(label)
            if node.tag == f"{W}txbxContent":
                parts.append("[khung chữ w:txbxContent] ")  # python-docx and paragraph loops do not see it
            for name in (f"{self.EMBED}embed", f"{self.EMBED}id"):  # DrawingML, VML
                if picture := self.pictures.get(node.get(name)):
                    parts.append(f" [ảnh, xem bằng view_image: {picture}] ")
            if node.tag != f"{W}r":
                continue
            text = "".join(self._piece(piece) for piece in node)
            strike = next((s for tag in ("strike", "dstrike") for s in node.iter(f"{W}{tag}")), None)
            struck = strike is not None and strike.get(f"{W}val") not in ("0", "false")
            parts.append(f"[gạch bỏ: {text}]" if struck and text.strip() else text)
        return "".join(parts)

    def _piece(self, node: ET.Element) -> str:
        if node.tag == f"{W}t":
            return node.text or ""
        return " " if node.tag in (f"{W}tab", f"{W}br") else ""


def slide_lines(path: Path) -> Iterator[str]:
    text = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
    with zipfile.ZipFile(path) as archive:
        slides = {int(m[1]): m[0] for n in archive.namelist() if (m := re.fullmatch(r"ppt/slides/slide(\d+)\.xml", n))}
        for number, name in sorted(slides.items()):
            yield f"--- Trang chiếu {number} ---"
            for paragraph in ET.fromstring(archive.read(name)).iter(f"{text}p"):
                if line := "".join(piece.text or "" for piece in paragraph.iter(f"{text}t")).strip():
                    yield line


def mail_lines(path: Path) -> Iterator[str]:
    message = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
    for name in ("From", "To", "Cc", "Date", "Subject"):
        if message[name]:
            yield f"{name}: {message[name]}"
    if body := message.get_body(("plain", "html")):
        text = decode(body.get_payload(decode=True), str(body["Content-Type"]))
        if body.get_content_subtype() == "html":
            page = PageParser("")
            page.feed(text)
            text = "".join(page.text_parts)
        yield from ("", *(line.rstrip() for line in text.splitlines()))
    for number, part in enumerate(message.iter_attachments(), 1):
        file = UNPACKED / path.name / Path(part.get_filename() or f"tep_{number}").name
        file.parent.mkdir(parents=True, exist_ok=True)
        content = part.get_payload(decode=True)
        file.write_bytes(part.as_bytes() if content is None else content)  # None: a mail inside the mail
        yield f"[tệp đính kèm: {file}]"


def archive_lines(path: Path) -> Iterator[str]:
    yield "Tệp nén. Giải nén bằng run_shell (`unzip` hoặc `tar xf`) vào /tmp rồi đọc từng tệp bằng read_doc. Gồm:"
    if tarfile.is_tarfile(path):
        with tarfile.open(path) as archive:
            yield from (f"{item.name} ({item.size} bytes)" for item in archive if item.isfile())
    else:
        with zipfile.ZipFile(path) as archive:
            yield from (f"{item.filename} ({item.file_size} bytes)" for item in archive.infolist() if not item.is_dir())


def text_lines(path: Path) -> Iterator[str]:
    data = path.read_bytes()
    if path.suffix.lower() == ".gz":
        data = gzip.decompress(data)
    if b"\0" in data[:4096] and not data.startswith((b"\xff\xfe", b"\xfe\xff")):
        sys.exit("file nhị phân, dùng run_shell để xem (unzip, tar, file...)")
    text, encoding = detect(data)
    if not encoding:
        print("[Không rõ bảng mã: \ufffd là chữ không đọc được]")
    elif not encoding.startswith("UTF"):
        print(
            f"[Bảng mã cũ, đoán là {encoding}, đã đổi sang Unicode; \ufffd là byte hỏng. Trong Python: import sys; "
            f"sys.path.insert(0, '{Path(__file__).parent}'); from vietnamese import decode; decode(open(tệp, 'rb').read())]"
        )
    for line in text.splitlines():
        yield from PIECE.findall(line) or [""]


def lines_of(path: Path) -> Iterator[str]:
    suffix = path.suffix.lower()
    if suffix == ".docx":
        return Docx(path).lines()
    if suffix == ".pptx":
        return slide_lines(path)
    if suffix == ".eml":
        return mail_lines(path)
    if suffix == ".zip" or path.name.lower().endswith((".tar", ".tgz", ".tar.gz")):
        return archive_lines(path)
    return text_lines(path)


def main(path: Path, sheet: str, start: int, limit: int) -> None:
    if not path.is_file():
        sys.exit(f"không có file {path}")
    if kind := MODERN.get(path.suffix.lower()):
        path = convert(path, kind)
    printer = Printer(limit)
    if path.suffix.lower() in (".xlsx", ".xlsm"):
        print_xlsx(path, sheet, start, printer)
        return
    for number, line in enumerate(lines_of(path), 1):
        if number >= start:
            printer.line(number, line)


if __name__ == "__main__":
    main(Path(sys.argv[1]), sys.argv[2], int(sys.argv[3]), int(sys.argv[4]))
