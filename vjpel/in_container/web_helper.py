"""Runs INSIDE the task container: one HTTP request with the task's session cookie, answered as compact text.

argv: session_path method url payload_json content_type(form|json) files_json
Scripts written by the model may import WebClient to read the tables of many pages.
"""

import json
import mimetypes
import re
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid
from html.parser import HTMLParser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))  # when imported by the self-check
from vietnamese import decode  # noqa: E402


class Redirects(urllib.request.HTTPRedirectHandler):
    """Learns the cookies set by a redirect, as a login does, before following it."""

    def __init__(self, client: "WebClient") -> None:
        self.client = client

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self.client.learn_cookies(req.full_url, headers)
        request = super().redirect_request(req, fp, code, msg, headers, newurl)
        if request is not None:
            request.add_header("Cookie", self.client.cookies(newurl))
        return request


class Table:
    """The rows of one table. Merged cells are repeated, so a value stays under its own header."""

    def __init__(self) -> None:
        self.rows: list[list[str]] = []
        self.cell: tuple[int, int, int] | None = None  # the open cell: start in text_parts, rowspan, colspan
        self.below: dict[int, tuple[int, str]] = {}  # column -> rows still covered by a cell above, its text

    def fill(self) -> list[str]:
        """Add the cells that hang down into this place, and return them."""
        row, added = self.rows[-1], []
        while len(row) in self.below:
            left, text = self.below.pop(len(row))
            if left > 1:
                self.below[len(row)] = (left - 1, text)
            row.append(text)
            added.append(text)
        return added


class PageParser(HTMLParser):
    """Compact structured HTML extractor: text (table cells split by |), forms, links, scripts."""

    SKIP_TAGS = {"script", "style", "noscript", "svg"}
    BLOCK_TAGS = set("p div li h1 h2 h3 h4 h5 h6 br tr section article header footer pre".split())

    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.page_url = self.base_url = base_url
        self.skip_depth = 0
        self.in_title = False
        self.title_parts: list[str] = []
        self.text_parts: list[str] = []

        self.links: list[tuple[str, str]] = []
        self.scripts: list[str] = []
        self._cur_href: str | None = None
        self._cur_link_text: list[str] = []

        self.tables: list[list[list[str]]] = []  # table, row, cell; a nested table is also listed on its own
        self._open_tables: list[Table] = []

        self.forms: list[dict] = []
        self._loose_fields: list[tuple[str, dict]] = []  # form id, field
        self._cur_form: dict | None = None
        self._cur_select: dict | None = None
        self._cur_option: dict | None = None
        self._cur_textarea: dict | None = None

    def _end_cell(self) -> None:
        table = self._open_tables[-1] if self._open_tables else None
        if table and table.cell:
            start, rowspan, colspan = table.cell
            text = " ".join("".join(self.text_parts[start:]).split())
            for _ in range(colspan):
                if rowspan > 1:
                    table.below[len(table.rows[-1])] = (rowspan - 1, text)
                table.rows[-1].append(text)
            self.text_parts.append(" | " * colspan)
            table.cell = None

    def _end_row(self) -> None:
        self._end_cell()
        if self._open_tables and self._open_tables[-1].rows:
            self.text_parts += [f"{text} | " for text in self._open_tables[-1].fill()]

    def _add_field(self, form_id: str, field: dict) -> None:
        if form_id:
            self._loose_fields.append((form_id, field))
        elif self._cur_form is not None:
            self._cur_form["fields"].append(field)

    def close(self) -> None:
        super().close()
        if self._cur_form is not None:
            self.forms.append(self._cur_form)
        for form_id, field in self._loose_fields:
            for form in self.forms:
                if form["id"] == form_id:
                    form["fields"].append(field)

    def handle_starttag(self, t: str, attrs: list[tuple[str, str | None]]) -> None:
        ad = {k: (v if v is not None else "") for k, v in attrs}

        if t == "script" and ad.get("src"):
            self.scripts.append(urllib.parse.urljoin(self.base_url, ad["src"]))

        if t in self.SKIP_TAGS:
            self.skip_depth += 1
            return
        if self.skip_depth > 0:
            return

        if t == "title":
            self.in_title = True
        if t == "base" and ad.get("href"):
            self.base_url = urllib.parse.urljoin(self.base_url, ad["href"])
        if t == "meta" and ad.get("http-equiv", "").lower() == "refresh":
            if target := re.search(r"url\s*=\s*['\"]?([^'\"]+)", ad.get("content", ""), re.IGNORECASE):
                self.links.append(("TRANG TỰ CHUYỂN TỚI", urllib.parse.urljoin(self.base_url, target[1])))

        table = self._open_tables[-1] if self._open_tables else None
        if t == "tr":
            self._end_row()  # </td> and </tr> are optional in HTML
        elif t in ("td", "th"):
            self._end_cell()
        if t in self.BLOCK_TAGS:
            in_cell = any(outer.cell for outer in self._open_tables)
            self.text_parts.append(" " if in_cell and t != "tr" else "\n")  # one table row = one line
        if t == "table":
            self._open_tables.append(Table())
            self.tables.append(self._open_tables[-1].rows)
        elif t == "tr" and table:
            table.rows.append([])
        elif t in ("td", "th") and table:
            if not table.rows:
                table.rows.append([])
            self.text_parts += [f"{text} | " for text in table.fill()]
            spans = [int(ad[name]) if ad.get(name, "").isdecimal() else 1 for name in ("rowspan", "colspan")]
            table.cell = (len(self.text_parts), *(max(1, min(span, 1000)) for span in spans))

        if t == "a" and "href" in ad:
            self._cur_href = urllib.parse.urljoin(self.base_url, ad["href"])
            self._cur_link_text = []

        owner = ad.get("form", "")
        if t == "form":
            action = urllib.parse.urljoin(self.base_url, ad["action"]) if ad.get("action") else self.page_url
            method = (ad.get("method") or "GET").upper()
            upload = "multipart" in ad.get("enctype", "").lower()
            self._cur_form = {"id": ad.get("id"), "action": action, "method": method, "upload": upload, "fields": []}
        elif t == "input":
            self._add_field(owner, {
                "tag": "input",
                "type": ad.get("type", "text"),
                "name": ad.get("name", ""),
                "value": ad.get("value", "on" if ad.get("type") in ("checkbox", "radio") else ""),
                "checked": "checked" in ad,
                "required": "required" in ad,
            })
        elif t == "select":
            self._cur_select = {
                "tag": "select",
                "name": ad.get("name", ""),
                "options": [],
                "owner": owner,
            }
        elif t == "option" and self._cur_select is not None:
            self._end_option()  # </option> is optional in HTML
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
                "owner": owner,
            }
        elif t == "button" and (ad.get("name") or ad.get("value")):
            self._add_field(owner, {
                "tag": "button",
                "type": ad.get("type", "submit"),
                "name": ad.get("name", ""),
                "value": ad.get("value", ""),
            })

    def _end_option(self) -> None:
        if self._cur_option is None or self._cur_select is None:
            return
        label = " ".join("".join(self._cur_option["label_parts"]).split())
        val = self._cur_option["value"] if self._cur_option["value"] != "" else label
        self._cur_select["options"].append({
            "value": val,
            "label": label,
            "selected": self._cur_option["selected"],
        })
        self._cur_option = None

    def handle_endtag(self, t: str) -> None:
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

        if t in ("td", "th"):
            self._end_cell()
        elif t in ("tr", "table"):
            self._end_row()
            if t == "table" and self._open_tables:
                self._open_tables.pop()

        if t in ("option", "select"):
            self._end_option()
        if t == "select" and self._cur_select is not None:
            self._add_field(self._cur_select["owner"], self._cur_select)
            self._cur_select = None
        elif t == "textarea" and self._cur_textarea is not None:
            self._add_field(self._cur_textarea["owner"], {
                "tag": "textarea",
                "name": self._cur_textarea["name"],
                "value": "".join(self._cur_textarea["value_parts"]).strip(),
            })
            self._cur_textarea = None
        elif t == "form" and self._cur_form is not None:
            self.forms.append(self._cur_form)
            self._cur_form = None

    def handle_data(self, data: str) -> None:
        if self.skip_depth > 0:
            return
        if self.in_title:
            self.title_parts.append(data)
        if self._cur_href is not None:
            self._cur_link_text.append(data)
        if self._cur_option is not None:
            self._cur_option["label_parts"].append(data)
        if self._cur_textarea is not None:
            self._cur_textarea["value_parts"].append(data)
        self.text_parts.append(data)


class WebClient:
    """HTTP client: session cookie, UTF-8 URL encoding, HTML summary, files and long pages saved to disk."""

    BINARY_CONTENT_TYPES = (
        "application/pdf",
        "image/",
        "application/zip",
        "application/octet-stream",
        "officedocument",
        "ms-excel",
    )
    BINARY_EXTS = (".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".xlsx", ".xls", ".docx", ".zip")
    LONG_PAGE = 10_000  # bytes; the harness may cut the text of a longer page, so its source is saved too

    def __init__(self, session_path: str | Path, download_dir: Path = Path("/tmp/_web_downloads")) -> None:
        self.session_path = Path(session_path)
        self.download_dir = download_dir
        self.cookie_file = download_dir / "cookies.json"  # host -> name -> value; every request is a new process

    def load_session_cookie(self) -> str:
        """Read the cookie file: 'name=value', 'Cookie: name=value' or the Netscape format."""
        if not self.session_path.is_file():
            return ""
        raw = self.session_path.read_text(encoding="utf-8", errors="replace").strip()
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

    def learned_cookies(self) -> dict[str, dict[str, str | None]]:
        return json.loads(self.cookie_file.read_text(encoding="utf-8")) if self.cookie_file.is_file() else {}

    def learn_cookies(self, url: str, headers) -> None:
        """Remember the Set-Cookie headers of an answer. ponytail: Path, Domain and Secure are ignored."""
        known = self.learned_cookies()
        host = known.setdefault(urllib.parse.urlsplit(url).hostname, {})
        before = dict(host)
        for line in headers.get_all("Set-Cookie") or []:
            name, _, value = line.split(";")[0].strip().partition("=")
            deleted = re.search(r"^[^=]*=;|max-age=(0|-)|expires=[^;]*\b19\d\d\b", line, re.IGNORECASE)
            host[name] = None if deleted else value
        if host != before:
            self.download_dir.mkdir(parents=True, exist_ok=True)
            draft = self.cookie_file.with_suffix(f".{threading.get_ident()}")
            draft.write_text(json.dumps(known), encoding="utf-8")
            draft.replace(self.cookie_file)

    def cookies(self, url: str) -> str:
        """The session cookie of the task, updated with what this host has set since."""
        session = self.load_session_cookie()
        learned = self.learned_cookies().get(urllib.parse.urlsplit(url).hostname)
        if not learned:
            return session
        pairs = dict(pair.strip().split("=", 1) for pair in session.split(";") if "=" in pair) | learned
        return "; ".join(f"{name}={value}" for name, value in pairs.items() if value is not None)

    @staticmethod
    def multipart(fields: dict, files: dict[str, str | list[str]]) -> tuple[bytes, str]:
        """Body and content type of a form with files, given as field name -> path or list of paths."""
        boundary, parts = uuid.uuid4().hex, []
        for name, value in fields.items():
            for item in value if isinstance(value, list) else [value]:
                parts.append(f'Content-Disposition: form-data; name="{name}"\r\n\r\n{item}'.encode())
        for name, value in files.items():
            for path in map(Path, value if isinstance(value, list) else [value]):
                kind = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
                head = f'Content-Disposition: form-data; name="{name}"; filename="{path.name}"\r\nContent-Type: {kind}'
                parts.append(f"{head}\r\n\r\n".encode() + path.read_bytes())
        body = b"".join(b"--%s\r\n%s\r\n" % (boundary.encode(), part) for part in parts)
        return body + f"--{boundary}--\r\n".encode(), f"multipart/form-data; boundary={boundary}"

    @staticmethod
    def encode_url(url: str) -> str:
        """Percent-encode spaces and non-ASCII characters in URL path/query while keeping already-encoded sequences."""
        parts = urllib.parse.urlsplit(url)
        path = urllib.parse.quote(parts.path, safe="/:@!$&'()*+,;=-._~%")
        query = urllib.parse.quote(parts.query, safe="=&/:@!$'()*+,;?-._~%")
        fragment = urllib.parse.quote(parts.fragment, safe="%")
        return urllib.parse.urlunsplit((parts.scheme, parts.netloc, path, query, fragment))

    @classmethod
    def is_binary_response(cls, content_type: str, url: str) -> bool:
        ct = content_type.lower()
        if any(t in ct for t in cls.BINARY_CONTENT_TYPES):
            return True
        path_low = urllib.parse.urlparse(url).path.lower()
        return path_low.endswith(cls.BINARY_EXTS)

    @staticmethod
    def format_response(status: int, final_url: str, content_type: str, body_bytes: bytes) -> str:
        text = decode(body_bytes, content_type)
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
        parser.close()
        title = " ".join("".join(parser.title_parts).split())
        if title:
            out.append(f"TITLE: {title}")

        lines = [" ".join(ln.split()) for ln in "".join(parser.text_parts).splitlines()]
        lines = [ln for ln in lines if ln]
        out.append("\n--- PAGE TEXT ---")
        out.append("\n".join(lines))

        if parser.scripts:
            uniq_scripts = list(dict.fromkeys(parser.scripts))
            out.append(f"\n--- SCRIPTS ({len(uniq_scripts)}) ---")
            for src in uniq_scripts[:20]:
                out.append(f"  {src}")

        if parser.forms:
            out.append(f"\n--- FORMS ({len(parser.forms)}) ---")
            for i, f in enumerate(parser.forms, 1):
                upload = " (gửi tệp bằng tham số files của web_post)" if f["upload"] else ""
                out.append(f"Form #{i}: {f['method']} {f['action']}{upload}")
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
                        kind = fld.get("type", "")
                        out.append(f"  - {tag}[{kind}] name={fld['name']!r} value={fld['value']!r}{extra}")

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

    def save(self, url: str, body: bytes, suffix: str = "") -> Path:
        """The whole URL path is in the name, so /files/1/a.pdf and /files/2/a.pdf do not overwrite each other."""
        parts = urllib.parse.urlsplit(urllib.parse.unquote(url))
        name = re.sub(r"[^\w.-]+", "_", f"{parts.path}_{parts.query}").strip("_")[-120:] or "index"
        if not name.lower().endswith(self.BINARY_EXTS):  # /download?id=5
            suffix = suffix or self.guess_suffix(body)
        self.download_dir.mkdir(parents=True, exist_ok=True)
        file = self.download_dir / f"{name}{suffix}"
        file.write_bytes(body)
        return file

    @staticmethod
    def guess_suffix(body: bytes) -> str:
        if body.startswith(b"PK"):
            inside = ((b"word/", ".docx"), (b"xl/", ".xlsx"), (b"ppt/", ".pptx"))
            return next((suffix for name, suffix in inside if name in body), ".zip")
        starts = {b"%PDF": ".pdf", b"\x89PNG": ".png", b"\xff\xd8": ".jpg", b"GIF8": ".gif", b"\x1f\x8b": ".gz"}
        return next((suffix for start, suffix in starts.items() if body.startswith(start)), "")

    def get(self, url: str) -> str:
        """The page as text, the same as the tool web_get."""
        return self.request("GET", url, {}, "form")

    def tables(self, url: str) -> list[list[list[str]]]:
        """Every table of a page as rows of cell texts, header row included."""
        status, final_url, kind, body = self.send("GET", url, {}, "form")
        if status != 200:
            raise ValueError(f"HTTP {status}: {final_url}")
        parser = PageParser(final_url)
        parser.feed(decode(body, kind))
        parser.close()
        return parser.tables

    def send(
        self, method: str, url: str, payload: dict | list, content_type: str, files: dict | None = None
    ) -> tuple[int, str, str, bytes]:
        """Return the status, the final URL, the content type and the body."""
        headers = {"User-Agent": "Mozilla/5.0 (compatible; VjpelHarness/1.0)"}
        if cookie := self.cookies(url):
            headers["Cookie"] = cookie

        data = None
        if files:
            data, headers["Content-Type"] = self.multipart(payload, files)
        elif method != "GET" and content_type == "json":
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        elif method != "GET":
            fields = {key: value for key, value in payload.items() if value is not None}
            data = urllib.parse.urlencode(fields, doseq=True).encode("utf-8")
            headers["Content-Type"] = "application/x-www-form-urlencoded; charset=utf-8"

        request = urllib.request.Request(self.encode_url(url), data=data, headers=headers, method=method)
        try:
            response = urllib.request.build_opener(Redirects(self)).open(request, timeout=30)
        except urllib.error.HTTPError as error:
            response = error  # an error page is still a page
        with response:
            self.learn_cookies(response.geturl(), response.headers)
            kind = response.headers.get("Content-Type", "")
            return response.status, response.geturl(), kind, response.read(20_000_000)

    def request(
        self, method: str, url: str, payload: dict | list, content_type: str, files: dict | None = None
    ) -> str:
        status, final_url, kind, body = self.send(method, url, payload, content_type, files)
        if status == 200 and (self.is_binary_response(kind, final_url) or b"\0" in body[:1024]):
            file = self.save(final_url, body)
            return f"STATUS: {status}\nURL: {final_url}\nSAVED FILE: {file} ({len(body)} bytes), đọc bằng read_doc"
        text = self.format_response(status, final_url, kind, body)
        if len(body) > self.LONG_PAGE:
            raw = self.save(final_url, body, ".raw")
            hint = ""
            if "--- PAGE TEXT ---" in text:
                hint = (
                    f"\nLẤY BẢNG ĐẦY ĐỦ bằng Python: import sys; sys.path.insert(0, '{Path(__file__).parent}'); "
                    f"from web_helper import WebClient; bang = WebClient('{self.session_path}').tables('{final_url}')"
                )
            text = f"RAW: {raw} (bản gốc đầy đủ, {len(body)} bytes){hint}\n{text}"
        return text


def main(session_path: str, method: str, url: str, payload: str, content_type: str, files: str = "{}") -> None:
    try:
        print(WebClient(session_path).request(method, url, json.loads(payload), content_type, json.loads(files)))
    except (OSError, ValueError) as error:  # URLError and timeouts are OSError
        note = "" if method == "GET" else ". Server có thể đã nhận: tải lại trang để kiểm tra trước khi gửi lại"
        sys.exit(f"{type(error).__name__}: {error}{note}")


if __name__ == "__main__":
    main(*sys.argv[1:])
