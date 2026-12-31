"""Runs INSIDE the task container before the task ends: prints clear faults of the files in a folder, one per line."""

import csv
import json
import re
import sys
import zipfile
from collections.abc import Iterator
from pathlib import Path
from xml.etree import ElementTree as ET

MAX_FAULTS = 10


def csv_faults(path: Path) -> Iterator[str]:
    with path.open(encoding="utf-8-sig", newline="") as file:
        header, *rows = [row for row in csv.reader(file) if row] or [[]]
    for i, name in enumerate(header):
        if rows and not any(row[i].strip() for row in rows if i < len(row)):
            yield f"cột {name!r} trống ở mọi dòng"
    if bad := sum(len(row) != len(header) for row in rows):
        yield f"{bad} dòng có số cột khác dòng tiêu đề"


def office_faults(path: Path) -> Iterator[str]:
    with zipfile.ZipFile(path) as archive:
        for name in archive.namelist():
            if name.endswith((".xml", ".rels")):
                text = "".join(ET.fromstring(archive.read(name)).itertext())
                for blank in sorted(set(re.findall(r"\{\{[^{}]{1,40}\}\}", text))):
                    yield f"còn chỗ trống {blank} trong {name}"


def faults(path: Path) -> Iterator[str]:
    suffix = path.suffix.lower()
    try:
        if not path.stat().st_size:
            yield "file rỗng"
        elif suffix == ".csv":
            yield from csv_faults(path)
        elif suffix == ".json":
            json.loads(path.read_text(encoding="utf-8-sig"))
        elif suffix in (".docx", ".xlsx", ".pptx"):
            yield from office_faults(path)
    except (ValueError, csv.Error, zipfile.BadZipFile, ET.ParseError) as error:
        yield f"file hỏng: {type(error).__name__}: {error}"


if __name__ == "__main__":
    files = sorted(p for p in Path(sys.argv[1]).rglob("*") if p.is_file())
    print("\n".join([f"{path}: {fault}" for path in files for fault in faults(path)][:MAX_FAULTS]))
