"""Runs INSIDE the task container: print an XLSX, DOCX or text file. argv: path sheet start_row limit"""

import gzip
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Iterator
from pathlib import Path


class Printer:
    """Prints numbered lines up to a size limit, then says how to read the rest."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.used = 0

    def line(self, number: int, text: str, resume: str = "") -> None:
        if self.used and self.used + len(text) > self.limit:  # always print one line, so paging moves on
            print(f"...CÒN NỮA: gọi lại read_doc với {resume}start_row={number}")
            sys.exit()
        self.used += len(text) + 1
        print(text)


def print_xlsx(path: Path, only: str, start: int, printer: Printer) -> None:
    import openpyxl  # installed by Container.install; the other formats do not need it
    from openpyxl.utils import get_column_letter

    formulas = openpyxl.load_workbook(path)
    values = openpyxl.load_workbook(path, data_only=True)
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


class Docx:
    """Paragraphs, tables, headers, footers and notes of a Word file, with struck-through text marked."""

    W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    PARTS = r"word/(document|header\d*|footer\d*|footnotes|comments)\.xml"

    def __init__(self, path: Path) -> None:
        self.path = path

    def lines(self) -> Iterator[str]:
        with zipfile.ZipFile(self.path) as archive:
            for name in sorted(n for n in archive.namelist() if re.fullmatch(self.PARTS, n)):
                root = ET.fromstring(archive.read(name))
                body = root.find(f"{self.W}body")
                found = [line for line in self._blocks(root if body is None else body) if line.strip()]
                if found:
                    yield f"--- {Path(name).stem} ---"
                    yield from found

    def _blocks(self, parent: ET.Element) -> Iterator[str]:
        for child in parent:
            if child.tag == f"{self.W}p":
                yield self._text(child)
            elif child.tag == f"{self.W}tbl":
                for row in child.iter(f"{self.W}tr"):
                    yield " | ".join(" ".join(self._text(cell).split()) for cell in row.iter(f"{self.W}tc"))
            else:  # content controls, footnotes and comments wrap paragraphs
                yield from self._blocks(child)

    def _text(self, element: ET.Element) -> str:
        parts = []
        for node in element.iter():
            if node.tag == f"{self.W}p" and parts:
                parts.append(" ")
            if node.tag != f"{self.W}r":
                continue
            text = "".join(self._piece(piece) for piece in node)
            strike = next((s for tag in ("strike", "dstrike") for s in node.iter(f"{self.W}{tag}")), None)
            struck = strike is not None and strike.get(f"{self.W}val") not in ("0", "false")
            parts.append(f"[gạch bỏ: {text}]" if struck and text.strip() else text)
        return "".join(parts)

    def _piece(self, node: ET.Element) -> str:
        if node.tag == f"{self.W}t":
            return node.text or ""
        return " " if node.tag in (f"{self.W}tab", f"{self.W}br") else ""


def text_lines(path: Path) -> list[str]:
    data = path.read_bytes()
    if path.suffix.lower() == ".gz":
        data = gzip.decompress(data)
    if b"\0" in data[:4096] and not data.startswith((b"\xff\xfe", b"\xfe\xff")):
        sys.exit("file nhị phân, dùng run_shell để xem (unzip, tar, file...)")
    encoding = "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    return data.decode(encoding, errors="replace").splitlines()


def main(path: Path, sheet: str, start: int, limit: int) -> None:
    if not path.is_file():
        sys.exit(f"không có file {path}")
    printer = Printer(limit)
    suffix = path.suffix.lower()
    if suffix in (".xlsx", ".xlsm"):
        print_xlsx(path, sheet.strip(), start, printer)
        return
    for number, line in enumerate(Docx(path).lines() if suffix == ".docx" else text_lines(path), 1):
        if number >= start:
            printer.line(number, line)


if __name__ == "__main__":
    main(Path(sys.argv[1]), sys.argv[2], int(sys.argv[3]), int(sys.argv[4]))
