#!/usr/bin/env python3
"""go2web — command-line HTTP client over raw TCP/TLS sockets."""

from __future__ import annotations

import re
import socket
import ssl
import sys
from html.parser import HTMLParser as _Base
from urllib.parse import urljoin, urlparse

VERSION        = "0.5"
SOCKET_TIMEOUT = 15
MAX_REDIRECTS  = 10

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


# ── CLI ───────────────────────────────────────────────────────

def cmd_help() -> None:
    print(f"""go2web v{VERSION}

USAGE
  go2web -h         Show this help
  go2web -u <URL>   Fetch URL and print the response body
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


def main() -> None:
    argv = sys.argv[1:]
    if not argv or "-h" in argv:
        cmd_help()
        return
    flag, *rest = argv
    if flag == "-u" and rest:
        cmd_fetch(" ".join(rest))
    else:
        print("Unknown arguments. Run  go2web -h", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
