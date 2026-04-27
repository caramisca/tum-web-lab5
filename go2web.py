#!/usr/bin/env python3
"""go2web — HTTP over raw TCP sockets (initial version, HTTP only)."""

from __future__ import annotations

import re
import socket
import sys
from urllib.parse import urlparse

VERSION        = "0.1"
SOCKET_TIMEOUT = 15

_REQ_TEMPLATE = (
    "{method} {path} HTTP/1.1\r\n"
    "Host: {host}\r\n"
    "User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:124.0)"
    " Gecko/20100101 Firefox/124.0\r\n"
    "Accept: */*\r\n"
    "Accept-Encoding: identity\r\n"
    "Connection: close\r\n"
    "\r\n"
)


def _open_socket(host: str, port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(SOCKET_TIMEOUT)
    sock.connect((host, port))
    return sock


def _recv_all(sock: socket.socket) -> bytes:
    """Read until the server closes the connection."""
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


def fetch(url: str) -> dict:
    """Fetch *url* over a plain TCP socket (HTTP only)."""
    pu = urlparse(url)
    if pu.scheme.lower() != "http":
        raise ValueError("Only HTTP is supported in this version")

    host = pu.hostname or ""
    port = pu.port or 80
    path = (pu.path or "/") + (("?" + pu.query) if pu.query else "")

    sock = _open_socket(host, port)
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
    body = raw[sep + 4:].decode("utf-8", errors="replace")

    return dict(status=code, reason=reason, headers=hdrs, body=body, url=url)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python go2web.py <URL>")
        sys.exit(1)
    result = fetch(sys.argv[1])
    print(f"HTTP {result['status']} {result['reason']}")
    print(result["body"])
