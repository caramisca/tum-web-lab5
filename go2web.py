#!/usr/bin/env python3
"""go2web — HTTP/HTTPS CLI with disk-based response cache."""

from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import ssl
import sys
import time
from html.parser import HTMLParser as _Base
from urllib.parse import quote_plus, unquote_plus, urljoin, urlparse

VERSION        = "0.7"
SOCKET_TIMEOUT = 15
MAX_REDIRECTS  = 10
CACHE_TTL      = 3600
CACHE_DIR      = os.path.join(os.path.expanduser("~"), ".go2web_cache")

_REQ_TEMPLATE = (
    "{method} {path} HTTP/1.1\r\n"
    "Host: {host}\r\n"
    "User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:124.0)"
    " Gecko/20100101 Firefox/124.0\r\n"
    "Accept: text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8\r\n"
    "Accept-Language: en-US,en;q=0.5\r\n"
    "Accept-Encoding: identity\r\n"
    "DNT: 1\r\n"
    "Connection: close\r\n"
    "\r\n"
)


# ── Disk cache ────────────────────────────────────────────────

def _cache_key(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


def cache_get(url: str) -> dict | None:
    path = os.path.join(CACHE_DIR, _cache_key(url) + ".json")
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            entry = json.load(fh)
        if time.time() - entry.get("ts", 0) <= CACHE_TTL:
            return entry.get("resp")
    except Exception:
        pass
    return None


def cache_put(url: str, resp: dict) -> None:
    os.makedirs(CACHE_DIR, exist_ok=True)
    path = os.path.join(CACHE_DIR, _cache_key(url) + ".json")
    try:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"ts": time.time(), "resp": resp}, fh)
    except Exception:
        pass


# ── TCP / TLS fetch ───────────────────────────────────────────

def _open_socket(host: str, port: int, tls: bool) -> socket.socket:
    raw = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    raw.settimeout(SOCKET_TIMEOUT)
    if tls:
        ctx = ssl.create_default_context()
        sock: socket.socket = ctx.wrap_socket(raw, server_hostname=host)
    else:
        sock = raw
    sock.connect((host, port))
    return sock


def _recv_all(sock: socket.socket) -> bytes:
    buf = bytearray()
    try:
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            buf.extend(chunk)
    except (socket.timeout, ConnectionResetError, OSError):
        pass
    return bytes(buf)


def _unchunk(data: bytes) -> bytes:
    out, pos = bytearray(), 0
    while pos < len(data):
        nl = data.find(b"\r\n", pos)
        if nl == -1:
            break
        size_field = data[pos:nl].split(b";")[0].strip()
        if not size_field:
            pos = nl + 2
            continue
        try:
            size = int(size_field, 16)
        except ValueError:
            break
        if size == 0:
            break
        pos = nl + 2
        out.extend(data[pos : pos + size])
        pos += size + 2
    return bytes(out)


def _parse_headers(raw: bytes) -> tuple[int, str, dict[str, str]]:
    text  = raw.decode("latin-1")
    lines = text.split("\r\n")
    parts = lines[0].split(" ", 2)
    code   = int(parts[1]) if len(parts) > 1 else 0
    reason = parts[2] if len(parts) > 2 else ""
    hdrs: dict[str, str] = {}
    for ln in lines[1:]:
        if ":" in ln:
            k, _, v = ln.partition(":")
            hdrs[k.strip().lower()] = v.strip()
    return code, reason, hdrs


def fetch(url: str, _hops: int = 0) -> dict:
    hit = cache_get(url)
    if hit is not None:
        return hit

    if _hops > MAX_REDIRECTS:
        raise RuntimeError(f"Too many redirects (max {MAX_REDIRECTS})")

    pu = urlparse(url)
    scheme = pu.scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError(f"Unsupported URL scheme: {scheme!r}")

    host = pu.hostname or ""
    tls  = (scheme == "https")
    port = pu.port or (443 if tls else 80)
    path = (pu.path or "/") + (("?" + pu.query) if pu.query else "")

    sock = _open_socket(host, port, tls)
    try:
        req = _REQ_TEMPLATE.format(method="GET", path=path, host=pu.netloc or host)
        sock.sendall(req.encode("utf-8"))
        raw = _recv_all(sock)
    finally:
        sock.close()

    sep = raw.find(b"\r\n\r\n")
    if sep == -1:
        raise ValueError("Malformed HTTP response: no header/body separator")

    code, reason, hdrs = _parse_headers(raw[:sep])
    body_bytes = raw[sep + 4:]

    if "chunked" in hdrs.get("transfer-encoding", "").lower():
        body_bytes = _unchunk(body_bytes)

    ct = hdrs.get("content-type", "")
    charset = "utf-8"
    m = re.search(r'charset=["\'']?([^;"\''> \s]+)', ct, re.I)
    if m:
        charset = m.group(1).strip()
    try:
        body = body_bytes.decode(charset, errors="replace")
    except (LookupError, UnicodeDecodeError):
        body = body_bytes.decode("utf-8", errors="replace")

    resp = dict(status=code, reason=reason, headers=hdrs,
                content_type=ct, body=body, url=url)

    if code in (301, 302, 303, 307, 308):
        loc = hdrs.get("location", "").strip()
        if loc:
            if loc.startswith("//"):
                loc = scheme + ":" + loc
            elif loc.startswith("/"):
                loc = f"{scheme}://{pu.netloc}{loc}"
            elif not loc.lower().startswith("http"):
                loc = urljoin(url, loc)
            return fetch(loc, _hops=_hops + 1)

    if code == 200:
        cache_put(url, resp)
    return resp


# ── HTML → plain text ─────────────────────────────────────────

class _TextExtractor(_Base):
    _SKIP  = frozenset(["script","style","noscript","svg","canvas",
                        "iframe","head","template","object"])
    _BLOCK = frozenset(["p","div","h1","h2","h3","h4","h5","h6",
                        "li","dt","dd","tr","td","th","article","section",
                        "header","footer","main","nav","aside","ul","ol",
                        "blockquote","pre","figure","figcaption","table",
                        "thead","tbody","tfoot","caption","br","hr"])

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.buf: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list) -> None:
        t = tag.lower()
        if t in self._SKIP:
            self._skip_depth += 1
        if self._skip_depth == 0 and t in self._BLOCK:
            self.buf.append("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self._SKIP:
            self._skip_depth = max(0, self._skip_depth - 1)
        if self._skip_depth == 0 and t in self._BLOCK:
            self.buf.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            self.buf.append(data)

    def get_text(self) -> str:
        s = "".join(self.buf)
        s = re.sub(r"[ \t]+", " ", s)
        s = re.sub(r"\n[ \t]+", "\n", s)
        s = re.sub(r"\n{3,}", "\n\n", s)
        return "\n".join(ln for ln in s.splitlines() if ln.strip())


def html_to_text(html: str) -> str:
    p = _TextExtractor()
    p.feed(html)
    return p.get_text()


# ── DuckDuckGo Lite parser ────────────────────────────────────

class _DDGParser(_Base):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.results: list[dict] = []
        self._cur:   dict | None = None
        self._in_link  = False
        self._in_snip  = False
        self._skip     = 0

    def handle_starttag(self, tag: str, attrs: list) -> None:
        a = dict(attrs)
        t = tag.lower()
        if t in ("script", "style"):
            self._skip += 1
            return
        if self._skip:
            return
        if t == "a" and "result-link" in a.get("class", ""):
            href = a.get("href", "")
            m = re.search(r"uddg=([^&]+)", href)
            if m:
                href = unquote_plus(m.group(1))
            self._cur     = {"title": "", "url": href, "snippet": ""}
            self._in_link = True
            return
        if t == "td" and "result-snippet" in a.get("class", "") and self._cur:
            self._in_snip = True

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("script", "style"):
            self._skip = max(0, self._skip - 1)
            return
        if t == "a":
            self._in_link = False
        if t == "td" and self._in_snip:
            self._in_snip = False
            if self._cur and self._cur["url"].startswith("http"):
                self.results.append(self._cur)
            self._cur = None

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        if self._in_link and self._cur is not None:
            self._cur["title"] += data
        elif self._in_snip and self._cur is not None:
            self._cur["snippet"] += data

    def top(self, n: int = 10) -> list[dict]:
        return self.results[:n]


def _regex_fallback(html: str) -> list[dict]:
    results: list[dict] = []
    seen: set[str] = set()
    for m in re.finditer(
        r'<a[^>]+href=["\'](https?://[^"\'>]+)["\'][^>]*>\s*([^<]{3,100})\s*</a>',
        html, re.I | re.S,
    ):
        url, title = m.group(1), m.group(2).strip()
        if url not in seen and "duckduckgo.com" not in url:
            seen.add(url)
            results.append({"title": title, "url": url, "snippet": ""})
    return results[:10]


def search_duckduckgo(term: str) -> list[dict]:
    url  = "https://lite.duckduckgo.com/lite/?q=" + quote_plus(term)
    resp = fetch(url)
    if resp["status"] != 200:
        raise RuntimeError(f"Search request failed: HTTP {resp['status']}")
    parser = _DDGParser()
    parser.feed(resp["body"])
    results = parser.top(10)
    if not results:
        results = _regex_fallback(resp["body"])
    return results


def _wrap(text: str, width: int, indent: str = "    ") -> list[str]:
    words = text.split()
    lines: list[str] = []
    line:  list[str] = []
    for word in words:
        if line and sum(len(x) + 1 for x in line) + len(word) > width:
            lines.append(indent + " ".join(line))
            line = [word]
        else:
            line.append(word)
    if line:
        lines.append(indent + " ".join(line))
    return lines


# ── CLI ───────────────────────────────────────────────────────

def cmd_help() -> None:
    print(f"""go2web v{VERSION}  — HTTP client over raw TCP/TLS sockets

USAGE
  go2web -h              Show this help
  go2web -u <URL>        Fetch URL and print the response body
  go2web -s <term ...>   Search DuckDuckGo, list top 10 results

FEATURES
  * HTTP & HTTPS via raw TCP sockets
  * Redirect following   (301 302 303 307 308)
  * Disk cache           (~/.go2web_cache/  TTL {CACHE_TTL // 3600} h)
""")


def cmd_fetch(url: str) -> None:
    if not re.match(r"https?://", url, re.I):
        url = "https://" + url
    try:
        resp = fetch(url)
    except Exception as exc:
        sys.exit(f"Error: {exc}")
    print(f"HTTP {resp['status']} {resp['reason']}")
    print(f"URL : {resp['url']}")
    print("-" * 72)
    print(resp["body"])


def cmd_search(term: str) -> None:
    print(f"Searching: {term!r}\n")
    try:
        results = search_duckduckgo(term)
    except Exception as exc:
        sys.exit(f"Search error: {exc}")
    if not results:
        print("No results found.")
        return
    for i, r in enumerate(results, 1):
        title   = r["title"].strip() or "(no title)"
        snippet = r["snippet"].strip()
        print(f"{i:>2}. {title}")
        print(f"    {r['url']}")
        if snippet:
            print("\n".join(_wrap(snippet, 72)[:2]))
        print()


def main() -> None:
    argv = sys.argv[1:]
    if not argv or "-h" in argv:
        cmd_help()
        return
    flag, *rest = argv
    if flag == "-u" and rest:
        cmd_fetch(" ".join(rest))
    elif flag == "-s" and rest:
        cmd_search(" ".join(rest))
    else:
        print("Unknown arguments. Run  go2web -h", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
