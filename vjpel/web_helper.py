#!/usr/bin/env python3
"""Zero-dependency stdlib helper uploaded into task containers at /tmp/_wh.py.

Supports:
  python3 /tmp/_wh.py web_get <url>
  python3 /tmp/_wh.py web_download <url> [save_to]
  python3 /tmp/_wh.py web_post <url> <payload_b64> [method] [content_type]
  python3 /tmp/_wh.py read_doc <path> [page_start] [page_end]
"""
from __future__ import annotations

import base64
import json
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from html.parser import HTMLParser
from pathlib import Path


def load_session_cookie() -> str:
    """Read /app/.session cookie string (e.g. 'session=...')."""
    p = Path("/app/.session")
    if not p.is_file():
        return ""
    raw = p.read_text(encoding="utf-8", errors="replace").strip()
    if not raw:
        return ""
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    if not lines:
        return ""
    if "\t" in lines[0]:
        parts = []
        for ln in lines:
            cols = ln.split("\t")
            if len(cols) >= 7:
                parts.append(f"{cols[5]}={cols[6]}")
        return "; ".join(parts)
    first = lines[0]
    if first.lower().startswith("cookie:"):
        first = first.split(":", 1)[1].strip()
    return first


class CookieRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Preserve Cookie header across 301/302/303/307/308 redirects."""

    def __init__(self, cookie: str):
        super().__init__()
        self._cookie = cookie

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None and self._cookie:
            new_req.add_header("Cookie", self._cookie)
        return new_req


class PageParser(HTMLParser):
    """Compact structured HTML extractor: text, tables, forms, links."""

    SKIP_TAGS = {"script", "style", "noscript", "svg"}
    BLOCK_TAGS = {"p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "br", "tr", "section", "article", "header", "footer", "pre"}

    def __init__(self, base_url: str):
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.skip_depth = 0
        self.in_title = False
        self.title_parts: list[str] = []
        self.text_parts: list[str] = []

        self.links: list[tuple[str, str]] = []
        self._cur_href: str | None = None
        self._cur_link_text: list[str] = []

        self.tables: list[list[list[str]]] = []
        self._in_table = 0
        self._cur_table: list[list[str]] = []
        self._cur_row: list[str] | None = None
        self._cur_cell: list[str] | None = None

        self.forms: list[dict] = []
        self._cur_form: dict | None = None
        self._cur_select: dict | None = None
        self._cur_option: dict | None = None
        self._cur_textarea: dict | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]):
        t = tag.lower()
        ad = {k.lower(): (v if v is not None else "") for k, v in attrs}

        if t in self.SKIP_TAGS:
            self.skip_depth += 1
            return
        if self.skip_depth > 0:
            return

        if t == "title":
            self.in_title = True
        if t in self.BLOCK_TAGS:
            self.text_parts.append("\n")

        if t == "a" and "href" in ad:
            self._cur_href = urllib.parse.urljoin(self.base_url, ad["href"])
            self._cur_link_text = []

        if t == "table":
            self._in_table += 1
            if self._in_table == 1:
                self._cur_table = []
        elif t == "tr" and self._in_table == 1:
            self._cur_row = []
        elif t in ("td", "th") and self._in_table == 1 and self._cur_row is not None:
            self._cur_cell = []

        if t == "form":
            action = urllib.parse.urljoin(self.base_url, ad.get("action", ""))
            method = (ad.get("method") or "GET").upper()
            self._cur_form = {"action": action, "method": method, "fields": []}
        elif self._cur_form is not None:
            if t == "input":
                self._cur_form["fields"].append({
                    "tag": "input",
                    "type": ad.get("type", "text"),
                    "name": ad.get("name", ""),
                    "value": ad.get("value", ""),
                    "checked": "checked" in ad,
                    "required": "required" in ad,
                    "placeholder": ad.get("placeholder", ""),
                })
            elif t == "select":
                self._cur_select = {
                    "tag": "select",
                    "name": ad.get("name", ""),
                    "multiple": "multiple" in ad,
                    "options": [],
                }
            elif t == "option" and self._cur_select is not None:
                self._cur_option = {
                    "value": ad.get("value", ""),
                    "selected": "selected" in ad,
                    "label_parts": [],
                }
            elif t == "textarea":
                self._cur_textarea = {
                    "tag": "textarea",
                    "name": ad.get("name", ""),
                    "value_parts": [],
                }
            elif t == "button":
                if ad.get("name") or ad.get("value"):
                    self._cur_form["fields"].append({
                        "tag": "button",
                        "type": ad.get("type", "submit"),
                        "name": ad.get("name", ""),
                        "value": ad.get("value", ""),
                    })

    def handle_endtag(self, tag: str):
        t = tag.lower()
        if t in self.SKIP_TAGS:
            self.skip_depth = max(0, self.skip_depth - 1)
            return
        if self.skip_depth > 0:
            return

        if t == "title":
            self.in_title = False

        if t == "a" and self._cur_href is not None:
            txt = " ".join("".join(self._cur_link_text).split())
            self.links.append((txt, self._cur_href))
            self._cur_href = None
            self._cur_link_text = []

        if t in ("td", "th") and self._in_table == 1 and self._cur_cell is not None and self._cur_row is not None:
            self._cur_row.append(" ".join("".join(self._cur_cell).split()))
            self._cur_cell = None
        elif t == "tr" and self._in_table == 1 and self._cur_row is not None:
            if any(c for c in self._cur_row):
                self._cur_table.append(self._cur_row)
            self._cur_row = None
        elif t == "table" and self._in_table > 0:
            if self._in_table == 1 and self._cur_table:
                self.tables.append(self._cur_table)
                self._cur_table = []
            self._in_table -= 1

        if t == "option" and self._cur_option is not None and self._cur_select is not None:
            label = " ".join("".join(self._cur_option["label_parts"]).split())
            val = self._cur_option["value"] if self._cur_option["value"] != "" else label
            self._cur_select["options"].append({
                "value": val,
                "label": label,
                "selected": self._cur_option["selected"],
            })
            self._cur_option = None
        elif t == "select" and self._cur_select is not None and self._cur_form is not None:
            self._cur_form["fields"].append(self._cur_select)
            self._cur_select = None
        elif t == "textarea" and self._cur_textarea is not None and self._cur_form is not None:
            self._cur_form["fields"].append({
                "tag": "textarea",
                "name": self._cur_textarea["name"],
                "value": "".join(self._cur_textarea["value_parts"]).strip(),
            })
            self._cur_textarea = None
        elif t == "form" and self._cur_form is not None:
            self.forms.append(self._cur_form)
            self._cur_form = None

    def handle_data(self, data: str):
        if self.skip_depth > 0:
            return
        if self.in_title:
            self.title_parts.append(data)
        if self._cur_href is not None:
            self._cur_link_text.append(data)
        if self._cur_cell is not None:
            self._cur_cell.append(data)
        if self._cur_option is not None:
            self._cur_option["label_parts"].append(data)
        if self._cur_textarea is not None:
            self._cur_textarea["value_parts"].append(data)
        self.text_parts.append(data)


def format_http_response(status: int, final_url: str, content_type: str, body_bytes: bytes) -> str:
    text = body_bytes.decode("utf-8", errors="replace")
    out = [f"STATUS: {status}", f"URL: {final_url}", f"CONTENT-TYPE: {content_type}"]

    ct_low = content_type.lower()
    if "json" in ct_low:
        try:
            obj = json.loads(text)
            out.append("\n--- JSON ---")
            out.append(json.dumps(obj, ensure_ascii=False, indent=2))
        except Exception:
            out.append(text)
        return "\n".join(out)

    if "html" not in ct_low and not text.lstrip().lower().startswith(("<!doctype", "<html")):
        out.append("\n--- BODY ---")
        out.append(text)
        return "\n".join(out)

    parser = PageParser(final_url)
    parser.feed(text)
    title = " ".join("".join(parser.title_parts).split())
    if title:
        out.append(f"TITLE: {title}")

    lines = [" ".join(ln.split()) for ln in "".join(parser.text_parts).splitlines()]
    lines = [ln for ln in lines if ln]
    out.append("\n--- PAGE TEXT ---")
    out.append("\n".join(lines))

    if parser.forms:
        out.append(f"\n--- FORMS ({len(parser.forms)}) ---")
        for i, f in enumerate(parser.forms, 1):
            out.append(f"Form #{i}: {f['method']} {f['action']}")
            for fld in f["fields"]:
                tag = fld["tag"]
                if tag == "select":
                    opts = ", ".join(
                        f"{o['value']!r} ({o['label']}){'*' if o['selected'] else ''}"
                        for o in fld["options"][:30]
                    )
                    if len(fld["options"]) > 30:
                        opts += f" ... (+{len(fld['options']) - 30} more)"
                    out.append(f"  - select name={fld['name']!r}: [{opts}]")
                elif tag == "textarea":
                    out.append(f"  - textarea name={fld['name']!r} value={fld['value']!r}")
                else:
                    extra = ""
                    if fld.get("checked"):
                        extra += " [checked]"
                    if fld.get("required"):
                        extra += " [required]"
                    out.append(f"  - {tag}[{fld.get('type','')}] name={fld['name']!r} value={fld['value']!r}{extra}")

    seen = set()
    uniq_links = []
    for txt, href in parser.links:
        key = (txt, href)
        if key not in seen and href != final_url:
            seen.add(key)
            uniq_links.append((txt, href))
    if uniq_links:
        out.append(f"\n--- LINKS ({len(uniq_links)}) ---")
        for txt, href in uniq_links[:40]:
            out.append(f"  [{txt or '(no text)'}] -> {href}")
        if len(uniq_links) > 40:
            out.append(f"  ... (+{len(uniq_links) - 40} more links)")

    return "\n".join(out)


def _is_binary_response(content_type: str, url: str) -> bool:
    ct = content_type.lower()
    if any(t in ct for t in ("application/pdf", "image/", "application/zip", "application/octet-stream", "officedocument", "ms-excel")):
        return True
    path_low = urllib.parse.urlparse(url).path.lower()
    return path_low.endswith((".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".xlsx", ".xls", ".docx", ".zip"))


def do_web_request(url: str, method: str = "GET", payload_b64: str = "", content_type: str = "form", save_to: str = "") -> None:
    cookie = load_session_cookie()
    opener = urllib.request.build_opener(CookieRedirectHandler(cookie))
    headers = {"User-Agent": "Mozilla/5.0 (compatible; VjpelHarness/1.0)"}
    if cookie:
        headers["Cookie"] = cookie

    data_bytes = None
    if payload_b64:
        raw_payload = base64.b64decode(payload_b64).decode("utf-8")
        if content_type == "json":
            data_bytes = raw_payload.encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        else:
            obj = json.loads(raw_payload)
            pairs = []
            for k, v in obj.items():
                if isinstance(v, list):
                    for item in v:
                        pairs.append((k, str(item)))
                elif v is not None:
                    pairs.append((k, str(v)))
            data_bytes = urllib.parse.urlencode(pairs).encode("utf-8")
            headers["Content-Type"] = "application/x-www-form-urlencoded; charset=utf-8"

    req = urllib.request.Request(url, data=data_bytes, headers=headers, method=method.upper())
    try:
        with opener.open(req, timeout=30) as resp:
            status = resp.status
            final_url = resp.geturl()
            ct = resp.headers.get("Content-Type", "")
            body = resp.read(20_000_000)
    except urllib.error.HTTPError as e:
        status = e.code
        final_url = e.geturl()
        ct = e.headers.get("Content-Type", "") if e.headers else ""
        body = e.read(500_000) if e.fp else b""

    if save_to or (status == 200 and _is_binary_response(ct, final_url)):
        if save_to:
            dst = Path(save_to)
            dst.parent.mkdir(parents=True, exist_ok=True)
        else:
            dl_dir = Path("/tmp/_web_downloads")
            dl_dir.mkdir(parents=True, exist_ok=True)
            fname = Path(urllib.parse.urlparse(final_url).path).name or "download.bin"
            dst = dl_dir / fname
        dst.write_bytes(body)
        print(
            f"STATUS: {status}\nURL: {final_url}\nCONTENT-TYPE: {ct}\n"
            f"SAVED FILE: {dst} ({len(body)} bytes)\n"
            f"Hãy dùng read_doc hoặc view_image với đường dẫn {dst} để đọc nội dung."
        )
        return

    print(format_http_response(status, final_url, ct, body))


def read_xlsx_stdlib(path: Path) -> str:
    """Read all sheets of an .xlsx file using pure Python stdlib."""
    out = [f"XLSX: {path}"]
    with zipfile.ZipFile(path, "r") as zf:
        shared: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in root.iter():
                if si.tag.endswith("}si") or si.tag == "si":
                    texts = [t.text or "" for t in si.iter() if t.tag.endswith("}t") or t.tag == "t"]
                    shared.append("".join(texts))

        rels: dict[str, str] = {}
        if "xl/_rels/workbook.xml.rels" in zf.namelist():
            rroot = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
            for rel in rroot.iter():
                if rel.tag.endswith("}Relationship") or rel.tag == "Relationship":
                    rels[rel.attrib.get("Id", "")] = rel.attrib.get("Target", "")

        sheets: list[tuple[str, str]] = []
        if "xl/workbook.xml" in zf.namelist():
            wroot = ET.fromstring(zf.read("xl/workbook.xml"))
            for sh in wroot.iter():
                if sh.tag.endswith("}sheet") or sh.tag == "sheet":
                    name = sh.attrib.get("name", "Sheet")
                    rid = ""
                    for k, v in sh.attrib.items():
                        if k.endswith("}id") or k == "r:id":
                            rid = v
                    target = rels.get(rid, "")
                    if target and not target.startswith("xl/"):
                        target = "xl/" + target.lstrip("/")
                    sheets.append((name, target))

        for name, target in sheets:
            if target not in zf.namelist():
                continue
            out.append(f"\n=== SHEET: {name} ===")
            sroot = ET.fromstring(zf.read(target))
            for row in sroot.iter():
                if not (row.tag.endswith("}row") or row.tag == "row"):
                    continue
                rnum = row.attrib.get("r", "")
                cells = []
                for c in row:
                    if not (c.tag.endswith("}c") or c.tag == "c"):
                        continue
                    ref = c.attrib.get("r", "")
                    ctype = c.attrib.get("t", "")
                    val = ""
                    for child in c:
                        if child.tag.endswith("}v") or child.tag == "v":
                            raw = child.text or ""
                            if ctype == "s":
                                idx = int(raw)
                                val = shared[idx] if 0 <= idx < len(shared) else raw
                            else:
                                val = raw
                        elif child.tag.endswith("}is") or child.tag == "is":
                            val = "".join(t.text or "" for t in child.iter() if t.tag.endswith("}t") or t.tag == "t")
                    if val != "":
                        cells.append(f"{ref}={val}")
                if cells:
                    out.append(f"Row {rnum}: " + " | ".join(cells))
    return "\n".join(out)


def read_docx_stdlib(path: Path) -> str:
    """Read paragraphs and tables from a .docx file using pure Python stdlib."""
    out = [f"DOCX: {path}"]
    with zipfile.ZipFile(path, "r") as zf:
        if "word/document.xml" not in zf.namelist():
            return f"DOCX: {path} (missing word/document.xml)"
        root = ET.fromstring(zf.read("word/document.xml"))
        ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        body = root.find(f"{ns}body")
        if body is None:
            return "\n".join(out)
        for child in body:
            if child.tag == f"{ns}p":
                txt = "".join(t.text or "" for t in child.iter(f"{ns}t"))
                if txt.strip():
                    out.append(txt)
            elif child.tag == f"{ns}tbl":
                out.append("--- TABLE ---")
                for tr in child.findall(f".//{ns}tr"):
                    row_cells = []
                    for tc in tr.findall(f".//{ns}tc"):
                        ct = " ".join("".join(t.text or "" for t in tc.iter(f"{ns}t")).split())
                        row_cells.append(ct)
                    out.append(" | ".join(row_cells))
    return "\n".join(out)


def do_read_doc(path_str: str, page_start: int | None = None, page_end: int | None = None) -> None:
    p = Path(path_str)
    if not p.is_file():
        print(f"ERROR: File not found: {path_str}")
        sys.exit(1)

    ext = p.suffix.lower()
    if ext == ".pdf":
        cmd = ["pdftotext", "-layout"]
        if page_start is not None:
            cmd += ["-f", str(page_start)]
        if page_end is not None:
            cmd += ["-l", str(page_end)]
        cmd += [str(p), "-"]
        res = subprocess.run(cmd, capture_output=True, text=True)
        txt = (res.stdout or "").strip()
        if len(txt) >= 50:
            print(f"PDF TEXT ({path_str}):\n{txt}")
        else:
            out_dir = Path("/tmp/_pdf_pages")
            out_dir.mkdir(parents=True, exist_ok=True)
            safe_stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(p.resolve()).strip("/"))
            prefix = out_dir / safe_stem
            pcmd = ["pdftoppm", "-png", "-r", "150"]
            if page_start is not None:
                pcmd += ["-f", str(page_start)]
            if page_end is not None:
                pcmd += ["-l", str(page_end)]
            pcmd += [str(p), str(prefix)]
            subprocess.run(pcmd, check=False, capture_output=True)
            pngs = sorted(str(x) for x in out_dir.glob(f"{safe_stem}-*.png"))
            print(f"SCANNED PDF ({path_str}): trích text chỉ được {len(txt)} ký tự.")
            if txt:
                print(f"Text ít ỏi đọc được:\n{txt}\n")
            print(f"Đã render {len(pngs)} trang ảnh PNG (hãy dùng công cụ view_image để đọc):")
            for img in pngs:
                print(f"  {img}")
    elif ext == ".xlsx":
        print(read_xlsx_stdlib(p))
    elif ext == ".docx":
        print(read_docx_stdlib(p))
    else:
        print(p.read_text(encoding="utf-8", errors="replace"))


def main():
    if len(sys.argv) < 3:
        print("Usage: _wh.py <web_get|web_download|web_post|read_doc> ...", file=sys.stderr)
        sys.exit(2)
    cmd = sys.argv[1]
    if cmd == "web_get":
        do_web_request(sys.argv[2], method="GET")
    elif cmd == "web_download":
        save_to = sys.argv[3] if len(sys.argv) > 3 else ""
        do_web_request(sys.argv[2], method="GET", save_to=save_to)
    elif cmd == "web_post":
        url = sys.argv[2]
        payload_b64 = sys.argv[3] if len(sys.argv) > 3 else ""
        method = sys.argv[4] if len(sys.argv) > 4 else "POST"
        ct = sys.argv[5] if len(sys.argv) > 5 else "form"
        do_web_request(url, method=method, payload_b64=payload_b64, content_type=ct)
    elif cmd == "read_doc":
        ps = int(sys.argv[3]) if len(sys.argv) > 3 and sys.argv[3] else None
        pe = int(sys.argv[4]) if len(sys.argv) > 4 and sys.argv[4] else None
        do_read_doc(sys.argv[2], ps, pe)
    else:
        print(f"Unknown command: {cmd}", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
