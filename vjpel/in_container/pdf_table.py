"""Runs INSIDE the task container: the table of a long PDF as CSV, one line per table row, wrapped cells joined.

python3 pdf_table.py FILE.pdf OUT.csv     prints the number of rows, 0 when the file has no table that fits
"""

import csv
import re
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass
from xml.etree import ElementTree as ET

XHTML = "{http://www.w3.org/1999/xhtml}"
MIN_ROWS = 15  # with fewer rows the spaces between words can look like columns
MIN_COLUMNS = 3
GUTTER = 3  # points of empty space between two columns
MAX_CROSSING = 0.02  # part of the rows that may cross such a space


@dataclass
class Word:
    left: float
    top: float
    right: float
    bottom: float
    text: str


def pages(path: str) -> list[list[Word]]:
    xml = subprocess.run(["pdftotext", "-bbox", path, "-"], check=True, capture_output=True).stdout.decode("utf-8", "replace")
    xml = re.sub(r"[\x00-\x08\x0b-\x1f\ufffe\uffff]", "", xml)  # some fonts give such characters, XML refuses them
    names = ("xMin", "yMin", "xMax", "yMax")
    result: list[list[Word]] = []
    for page in ET.fromstring(xml).iter(f"{XHTML}page"):
        words: list[Word] = []
        for node in page.iter(f"{XHTML}word"):
            word = Word(*(float(node.get(name)) for name in names), node.text or "")
            last = words[-1] if words else word
            # A letter such as "ặ" taken from a second font comes as a word of its own, right behind the last letter.
            if last is not word and abs(word.left - last.right) < 0.5 and abs(word.bottom - last.bottom) < 4:
                last.text += word.text
                last.right = word.right
                last.top, last.bottom = min(last.top, word.top), max(last.bottom, word.bottom)
            else:
                words.append(word)
        result.append(words)
    return result


def bands(words: list[Word]) -> list[list[Word]]:
    """Words whose heights touch belong to one table row, because rows have padding between them."""
    result: list[list[Word]] = []
    bottom = float("-inf")
    for word in sorted(words, key=lambda w: w.top):
        if word.top > bottom + 1:
            result.append([])
        result[-1].append(word)
        bottom = max(bottom, word.bottom) if len(result[-1]) > 1 else word.bottom
    return result


def columns(rows: list[list[Word]]) -> list[float]:
    """The left edge of each column: the end of a gap that almost no row crosses. Paragraphs do cross them."""
    crossed = Counter(x for row in rows for x in {x for w in row for x in range(int(w.left), int(w.right) + 1)})
    edges, right = [], -GUTTER - 1
    for x in sorted(x for x, count in crossed.items() if count > len(rows) * MAX_CROSSING):
        if x > right + GUTTER:
            edges.append(float(x))
        right = x
    return edges


def cells(row: list[Word], edges: list[float]) -> list[str]:
    found: list[list[Word]] = [[] for _ in edges]
    for word in row:
        found[max(0, sum(edge <= word.left + 0.1 for edge in edges) - 1)].append(word)
    return [" ".join(w.text for w in sorted(cell, key=lambda w: (round(w.top), w.left))) for cell in found]


def table(path: str) -> list[list[str]]:
    rows = [row for page in pages(path) for row in bands(page)]
    kept = [row for row in rows if len(columns([row])) >= MIN_COLUMNS]
    edges = columns(kept)
    if len(kept) < MIN_ROWS or len(edges) < MIN_COLUMNS:
        return []
    found = [cells(row, edges) for row in rows]
    start = next((i for i, values in enumerate(found) if all(values)), 0)  # the header; text above it is no table
    result = [found[start]]
    for values in found[start + 1 :]:
        filled = sum(map(bool, values))
        if values == found[start]:
            continue  # the header again, at the top of each page
        if filled < MIN_COLUMNS and not values[0]:  # the rest of a row that a page break cut
            result[-1] = [f"{old} {new}".strip() for old, new in zip(result[-1], values)]
        elif filled >= MIN_COLUMNS:
            result.append(values)
    # In a report of mostly text, the columns of the page layout look like a table.
    return result if len(result) >= max(MIN_ROWS, len(rows) / 2) else []


def main() -> None:
    rows = table(sys.argv[1])
    if rows:
        with open(sys.argv[2], "w", encoding="utf-8", newline="") as file:
            csv.writer(file).writerows(rows)
    print(len(rows))


if __name__ == "__main__":
    main()
