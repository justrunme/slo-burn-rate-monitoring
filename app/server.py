#!/usr/bin/env python3
"""Checkout API demo server with Prometheus metrics and fault injection."""

from __future__ import annotations

import json
import os
import random
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Dict, List, Tuple
from urllib.parse import urlparse

SERVICE = "checkout-api"
DEFAULT_BUCKETS = (
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.3,
    0.5,
    1.0,
    2.5,
    5.0,
)


class Metrics:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.request_counts: Dict[str, int] = {"200": 0, "500": 0}
        self.bucket_counts: List[int] = [0] * (len(DEFAULT_BUCKETS) + 1)
        self.duration_sum = 0.0
        self.duration_count = 0
        self.error_rate = 0.0
        self.latency_ms = 0.0

    def snapshot_faults(self) -> Tuple[float, float]:
        with self._lock:
            return self.error_rate, self.latency_ms

    def set_faults(self, error_rate: float, latency_ms: float) -> None:
        with self._lock:
            self.error_rate = error_rate
            self.latency_ms = latency_ms

    def observe(self, code: str, duration_seconds: float) -> None:
        with self._lock:
            self.request_counts[code] = self.request_counts.get(code, 0) + 1
            self.duration_sum += duration_seconds
            self.duration_count += 1
            placed = False
            for index, bound in enumerate(DEFAULT_BUCKETS):
                if duration_seconds <= bound:
                    self.bucket_counts[index] += 1
                    placed = True
                    break
            if not placed:
                self.bucket_counts[-1] += 1

    def render(self) -> str:
        with self._lock:
            lines = [
                "# HELP http_requests_total Total HTTP requests handled by checkout-api.",
                "# TYPE http_requests_total counter",
            ]
            for code, value in sorted(self.request_counts.items()):
                lines.append(
                    f'http_requests_total{{service="{SERVICE}",code="{code}"}} {value}'
                )

            lines.extend(
                [
                    "# HELP http_request_duration_seconds Request latency histogram.",
                    "# TYPE http_request_duration_seconds histogram",
                ]
            )
            cumulative = 0
            for index, bound in enumerate(DEFAULT_BUCKETS):
                cumulative += self.bucket_counts[index]
                lines.append(
                    "http_request_duration_seconds_bucket"
                    f'{{service="{SERVICE}",le="{bound}"}} {cumulative}'
                )
            cumulative += self.bucket_counts[-1]
            lines.append(
                "http_request_duration_seconds_bucket"
                f'{{service="{SERVICE}",le="+Inf"}} {cumulative}'
            )
            lines.append(
                f'http_request_duration_seconds_sum{{service="{SERVICE}"}} {self.duration_sum}'
            )
            lines.append(
                f'http_request_duration_seconds_count{{service="{SERVICE}"}} {self.duration_count}'
            )
            return "\n".join(lines) + "\n"


METRICS = Metrics()


class CheckoutHandler(BaseHTTPRequestHandler):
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
        if path == "/metrics":
            payload = METRICS.render().encode("utf-8")
            self._send(200, payload, "text/plain; version=0.0.4; charset=utf-8")
            return
        if path == "/checkout":
            self._handle_checkout()
            return
        self._send(404, b"not found\n", "text/plain; charset=utf-8")

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path != "/admin/fault":
            self._send(404, b"not found\n", "text/plain; charset=utf-8")
            return
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError:
            self._send(400, b"invalid json\n", "text/plain; charset=utf-8")
            return
        if not isinstance(payload, dict):
            self._send(400, b"invalid json\n", "text/plain; charset=utf-8")
            return
        current_error_rate, current_latency_ms = METRICS.snapshot_faults()
        try:
            error_rate = float(payload.get("error_rate", current_error_rate))
            latency_ms = float(payload.get("latency_ms", current_latency_ms))
        except (TypeError, ValueError):
            self._send(400, b"invalid fault values\n", "text/plain; charset=utf-8")
            return
        if error_rate < 0.0 or error_rate > 1.0 or latency_ms < 0.0:
            self._send(400, b"fault values out of range\n", "text/plain; charset=utf-8")
            return
        METRICS.set_faults(error_rate, latency_ms)
        body = json.dumps(
            {"error_rate": error_rate, "latency_ms": latency_ms}
        ).encode("utf-8")
        self._send(200, body + b"\n", "application/json")

    def _handle_checkout(self) -> None:
        error_rate, latency_ms = METRICS.snapshot_faults()
        started = time.perf_counter()
        if latency_ms:
            time.sleep(latency_ms / 1000.0)
        failed = random.random() < error_rate
        code = "500" if failed else "200"
        duration = time.perf_counter() - started
        METRICS.observe(code, duration)
        if failed:
            self._send(500, b"checkout failed\n", "text/plain; charset=utf-8")
            return
        self._send(200, b"checkout ok\n", "text/plain; charset=utf-8")


def serve(host: str = "0.0.0.0", port: int = 8000) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((host, port), CheckoutHandler)
    return server


def main() -> None:
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8000"))
    server = serve(host, port)
    print(f"checkout-api listening on {host}:{port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
