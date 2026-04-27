# Lab 5 — go2web (HTTP over TCP Sockets)

A command-line HTTP client built entirely on **raw TCP sockets** — no `http.client`, `urllib.request`, or any third-party HTTP library.

---

## Features

| Feature | Details |
|---|---|
| `-u <URL>` | Fetch any HTTP/HTTPS URL and print the raw response body |
| `-u <N>` | Open result **#N** from the most recent `-s` search |
| `-s <term>` | Search **DuckDuckGo Lite** via raw socket, print top-10 results |
| `-h` | Show help |
| Redirect following | 301 / 302 / 303 / 307 / 308 automatically followed |
| Disk cache | Responses cached to `~/.go2web_cache/` (TTL 1 hour) |
| Content negotiation | HTML → plain text · JSON → pretty-printed |
| Chunked decoding | `Transfer-Encoding: chunked` decoded manually |
| HTTPS | TLS via Python's `ssl.wrap_socket` (raw socket underneath) |

---

## Requirements

- Python 3.10+ (uses built-in `socket`, `ssl`, `html.parser`, `json` — **no pip installs needed**)

---

## Setup

```bash
# From the Lab5 directory, add it to PATH (optional)
# Windows PowerShell:
$env:PATH += ";$PWD"
```

Or call directly from `Lab5/`:

```powershell
.\go2web -h
```

---

## Usage

```
go2web -h
go2web -u <URL>
go2web -u <N>          # open result #N from last search
go2web -s <term …>
```

### Examples

```powershell
.\go2web -h
.\go2web -u https://example.com
.\go2web -s python socket programming
.\go2web -u 3
.\go2web -u en.wikipedia.org/wiki/HTTP
```

---

## Implementation details

### No HTTP library used

All requests are built manually as byte strings sent over a `socket.socket`. For HTTPS the raw socket is wrapped with `ssl.create_default_context().wrap_socket()`.

### Redirect handling

Status codes `{301, 302, 303, 307, 308}` cause the `Location` header to be resolved and the request retried recursively (up to `MAX_REDIRECTS = 10`).

### Chunked transfer-encoding

`Transfer-Encoding: chunked` is decoded manually by reading hex chunk sizes and concatenating chunk bodies.

### Cache

Responses stored as JSON files in `~/.go2web_cache/` keyed by `SHA-256(url)`, TTL 1 hour.

### Search

Uses `https://lite.duckduckgo.com/lite/?q=<term>` and parses `<a class="result-link">` / `<td class="result-snippet">` elements.

---

## Points checklist

- [x] `-h` option
- [x] `-u` option
- [x] `-s` option
- [x] Human-readable output (no HTML tags)
- [x] **+1** Search results accessible via `-u <N>`
- [x] **+1** HTTP redirect following (301/302/303/307/308)
- [x] **+2** HTTP cache mechanism (disk-based, 1 h TTL)
- [x] **+2** Content negotiation (HTML + JSON)
