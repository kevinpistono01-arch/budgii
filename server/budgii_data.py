"""Budgii data service: stores the budget JSON files on this machine instead of GitHub.

Standard library only. Meant to sit behind nginx and `tailscale serve`, never exposed directly.

GET  /api/ping          -> {"app": "budgii-data", "ready": bool}
GET  /api/files         -> [{"name", "sha"}]
GET  /api/files/<name>  -> {"sha", "data"}
PUT  /api/files/<name>  {"sha": <last seen or null>, "data": {...}} -> {"sha"}; 409 when stale
"""

import gzip
import hashlib
import json
import os
import re
import tempfile
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

NAME = re.compile(r"(cfg|tx-\d{4})\.json", re.ASCII)
MAX_BODY = 10 * 1024 * 1024
KEEP_RECENT = 200  # older versions are thinned out to the last one of each day


class Conflict(Exception):
    """The file changed since the client last read it."""


class Store:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.history = root / "history"
        self.history.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()

    @staticmethod
    def sha(raw: bytes) -> str:
        return hashlib.sha256(raw).hexdigest()

    def list(self) -> list[dict]:
        files = sorted(p for p in self.root.iterdir() if p.is_file() and NAME.fullmatch(p.name))
        return [{"name": p.name, "sha": self.sha(p.read_bytes())} for p in files]

    def read(self, name: str) -> bytes | None:
        try:
            return (self.root / name).read_bytes()
        except FileNotFoundError:
            return None

    def write(self, name: str, data: dict, expected: str | None) -> str:
        raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
        with self.lock:
            current = self.read(name)
            if (self.sha(current) if current is not None else None) != expected:
                raise Conflict
            if current == raw:
                return self.sha(raw)
            if current is not None:
                stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
                self._replace(self.history / f"{name}.{stamp}.gz", gzip.compress(current))
                self._prune(name)
            self._replace(self.root / name, raw)
        return self.sha(raw)

    @staticmethod
    def _replace(path: Path, raw: bytes) -> None:
        """Write to a temporary file, then rename: a power cut never leaves half a file."""
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(raw)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        folder = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)

    def _prune(self, name: str) -> None:
        old = sorted(self.history.glob(f"{name}.*.gz"))[:-KEEP_RECENT]
        day = len(name) + 1 + 8
        last_of_day = {p.name[:day]: p for p in old}
        for p in old:
            if last_of_day[p.name[:day]] != p:
                p.unlink()


class Handler(BaseHTTPRequestHandler):
    store: Store
    allowed_login: str
    timeout = 30

    def do_GET(self) -> None:
        if not self._authorized():
            return
        if self.path == "/api/ping":
            ready = self.store.read("cfg.json") is not None
            self._send(200, {"app": "budgii-data", "ready": ready})
        elif self.path == "/api/files":
            self._send(200, self.store.list())
        elif name := self._name():
            raw = self.store.read(name)
            if raw is None:
                self._send(404, {"error": "not found"})
            else:
                self._send(200, {"sha": self.store.sha(raw), "data": json.loads(raw)})

    def do_PUT(self) -> None:
        # The body may stay unread on errors, so never reuse the connection.
        self.close_connection = True
        if not self._authorized():
            return
        # Browsers cannot send this header cross-site without a preflight, which is never granted.
        if self.headers.get("X-Budgii") != "1":
            self._send(403, {"error": "missing header"})
            return
        name = self._name()
        if not name:
            return
        try:
            size = int(self.headers.get("Content-Length", ""))
        except ValueError:
            size = -1
        if not 0 < size <= MAX_BODY:
            self._send(413 if size > MAX_BODY else 400, {"error": "bad size"})
            return
        try:
            body = json.loads(self.rfile.read(size))
            data, expected = body["data"], body["sha"]
        except (ValueError, KeyError, TypeError):
            self._send(400, {"error": "bad body"})
            return
        if not isinstance(data, dict) or not data:
            self._send(400, {"error": "data must be a non-empty object"})
            return
        try:
            self._send(200, {"sha": self.store.write(name, data, expected)})
        except Conflict:
            self._send(409, {"error": "stale"})

    def _authorized(self) -> bool:
        """`tailscale serve` sets this header itself and strips any copy sent by the client."""
        if self.headers.get("Tailscale-User-Login", "").lower() == self.allowed_login:
            return True
        self._send(403, {"error": "forbidden"})
        return False

    def _name(self) -> str | None:
        name = self.path.removeprefix("/api/files/")
        if name != self.path and NAME.fullmatch(name):
            return name
        self._send(404, {"error": "not found"})
        return None

    def _send(self, status: int, payload: object) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)


def make_server(root: Path, login: str, port: int, host: str = "") -> ThreadingHTTPServer:
    if not login:
        raise SystemExit("BUDGII_ALLOWED_LOGIN is required")
    handler = type("BoundHandler", (Handler,), {"store": Store(root), "allowed_login": login.lower()})
    return ThreadingHTTPServer((host, port), handler)


if __name__ == "__main__":
    make_server(
        Path(os.environ.get("BUDGII_DATA_DIR", "/data")),
        os.environ.get("BUDGII_ALLOWED_LOGIN", ""),
        int(os.environ.get("BUDGII_PORT", "8080")),
    ).serve_forever()
