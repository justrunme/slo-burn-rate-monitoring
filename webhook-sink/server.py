#!/usr/bin/env python3
"""Alertmanager webhook receiver used by the live burn-rate smoke test."""

from __future__ import annotations

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

LOCK = threading.Lock()
RECEIVED = {"page": [], "ticket": []}


class SinkHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args) -> None:  # noqa: A003
        return

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path == "/healthz":
            self._send(200, b"ok\n", "text/plain; charset=utf-8")
            return
        if path == "/received":
            with LOCK:
                payload = json.dumps(RECEIVED).encode("utf-8")
            self._send(200, payload + b"\n", "application/json")
            return
        self._send(404, b"not found\n", "text/plain; charset=utf-8")

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path not in ("/page", "/ticket"):
            self._send(404, b"not found\n", "text/plain; charset=utf-8")
            return
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError:
            payload = {"raw": raw.decode("utf-8", errors="replace")}
        bucket = "page" if path == "/page" else "ticket"
        with LOCK:
            RECEIVED[bucket].append(payload)
        self._send(200, b"ok\n", "text/plain; charset=utf-8")


def serve(host: str = "0.0.0.0", port: int = 8085) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), SinkHandler)


def main() -> None:
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8085"))
    server = serve(host, port)
    print(f"webhook-sink listening on {host}:{port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
