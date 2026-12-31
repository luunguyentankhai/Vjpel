"""Runs INSIDE the task container: one HTTP request with the task's session cookie, answered as compact text.

argv: session_path method url payload_json content_type(form|json)
Scripts written by the model may import WebClient to read the tables of many pages.
"""

import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path


class CookieRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Preserve Cookie header across 301/302/303/307/308 redirects."""

    def __init__(self, cookie: str) -> None:
        super().__init__()
        self._cookie = cookie

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None and self._cookie:
            new_req.add_header("Cookie", self._cookie)
        return new_req


class PageParser(HTMLParser):
    """Compact structured HTML extractor: text (table cells split by |), forms, links, scripts."""

    SKIP_TAGS = {"script", "style", "noscript", "svg"}
    BLOCK_TAGS = set("p div li h1 h2 h3 h4 h5 h6 br tr section article header footer pre".split())

    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.skip_depth = 0
        self.in_title = False
        self.title_parts: list[str] = []
        self.text_parts: list[str] = []

        self.links: list[tuple[str, str]] = []
        self.scripts: list[str] = []
        self._cur_href: str | None = None
        self._cur_link_text: list[str] = []

        self.in_cell = False
        self.tables: list[list[list[str]]] = []  # table, row, cell. ponytail: nested tables are not separated
        self._cell_start = 0

        self.forms: list[dict] = []
        self._cur_form: dict | None = None
        self._cur_select: dict | None = None
        self._cur_option: dict | None = None
        self._cur_textarea: dict | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        ad = {k.lower(): (v if v is not None else "") for k, v in attrs}

        if t == "script" and ad.get("src"):
            self.scripts.append(urllib.parse.urljoin(self.base_url, ad["src"]))

        if t in self.SKIP_TAGS:
            self.skip_depth += 1
            return
        if self.skip_depth > 0:
            return

        if t == "title":
            self.in_title = True
        if t in self.BLOCK_TAGS:
            self.text_parts.append(" " if self.in_cell and t != "tr" else "\n")  # one table row = one line
        if t == "table":
            self.tables.append([])
        if t == "tr" and self.tables:
            self.tables[-1].append([])
        if t in ("td", "th"):
            self.in_cell = True
            self._cell_start = len(self.text_parts)

        if t == "a" and "href" in ad:
            self._cur_href = urllib.parse.urljoin(self.base_url, ad["href"])
            self._cur_link_text = []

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
                    "value": ad.get("value", "on" if ad.get("type") in ("checkbox", "radio") else ""),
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
                }
            elif t == "button" and (ad.get("name") or ad.get("value")):
                self._cur_form["fields"].append({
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

    def handle_endtag(self, tag: str) -> None:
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

        if t in ("td", "th"):
            if self.in_cell and self.tables and self.tables[-1]:
                self.tables[-1][-1].append(" ".join("".join(self.text_parts[self._cell_start :]).split()))
            self.in_cell = False
            self.text_parts.append(" | ")

        if t in ("option", "select"):
            self._end_option()
        if t == "select" and self._cur_select is not None and self._cur_form is not None:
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

        if parser.scripts:
            uniq_scripts = list(dict.fromkeys(parser.scripts))
            out.append(f"\n--- SCRIPTS ({len(uniq_scripts)}) ---")
            for src in uniq_scripts[:20]:
                out.append(f"  {src}")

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
        self.download_dir.mkdir(parents=True, exist_ok=True)
        file = self.download_dir / f"{name}{suffix}"
        file.write_bytes(body)
        return file

    def tables(self, url: str) -> list[list[list[str]]]:
        """Every table of a page as rows of cell texts, header row included."""
        status, final_url, _, body = self.send("GET", url, {}, "form")
        if status != 200:
            raise ValueError(f"HTTP {status}: {final_url}")
        parser = PageParser(final_url)
        parser.feed(body.decode("utf-8", errors="replace"))
        return parser.tables

    def send(self, method: str, url: str, payload: dict | list, content_type: str) -> tuple[int, str, str, bytes]:
        """Return the status, the final URL, the content type and the body."""
        headers = {"User-Agent": "Mozilla/5.0 (compatible; VjpelHarness/1.0)"}
        cookie = self.load_session_cookie()
        if cookie:
            headers["Cookie"] = cookie

        data = None
        if method != "GET" and content_type == "json":
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        elif method != "GET":
            fields = {key: value for key, value in payload.items() if value is not None}
            data = urllib.parse.urlencode(fields, doseq=True).encode("utf-8")
            headers["Content-Type"] = "application/x-www-form-urlencoded; charset=utf-8"

        request = urllib.request.Request(self.encode_url(url), data=data, headers=headers, method=method)
        try:
            response = urllib.request.build_opener(CookieRedirectHandler(cookie)).open(request, timeout=30)
        except urllib.error.HTTPError as error:
            response = error  # an error page is still a page
        with response:
            kind = response.headers.get("Content-Type", "")
            return response.status, response.geturl(), kind, response.read(20_000_000)

    def request(self, method: str, url: str, payload: dict | list, content_type: str) -> str:
        status, final_url, kind, body = self.send(method, url, payload, content_type)
        if status == 200 and self.is_binary_response(kind, final_url):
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


def main(session_path: str, method: str, url: str, payload: str, content_type: str) -> None:
    try:
        print(WebClient(session_path).request(method, url, json.loads(payload), content_type))
    except (OSError, ValueError) as error:  # URLError and timeouts are OSError
        note = "" if method == "GET" else ". Server có thể đã nhận: tải lại trang để kiểm tra trước khi gửi lại"
        sys.exit(f"{type(error).__name__}: {error}{note}")


if __name__ == "__main__":
    main(*sys.argv[1:])
