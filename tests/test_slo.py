"""Unit tests for rule generation, configs, and the demo checkout service."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

import server as checkout_server  # noqa: E402


def test_generate_rules_check_matches_committed_file() -> None:
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "generate_rules.py"), "--check"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr or result.stdout


def test_generated_rules_contain_recording_and_alert_tiers() -> None:
    rules = yaml.safe_load(
        (ROOT / "prometheus" / "rules" / "slo-rules.yml").read_text(encoding="utf-8")
    )
    groups = {group["name"]: group for group in rules["groups"]}
    recording = groups["slo-checkout-api-recording"]["rules"]
    alerts = groups["slo-checkout-api-alerts"]["rules"]

    records = {rule["record"] for rule in recording}
    for window in ("5m", "30m", "1h", "2h", "6h", "1d", "3d", "30d"):
        assert f"slo:error_ratio:{window}" in records
    assert "slo:error_budget_remaining:ratio" in records

    alert_by_tier = {rule["labels"]["tier"]: rule for rule in alerts}
    expected = {
        "fast_burn_page": ("page", "5m", "1h", "14.4"),
        "medium_burn_page": ("page", "30m", "6h", "6.0"),
        "slow_burn_ticket": ("ticket", "2h", "1d", "3.0"),
        "chronic_burn_ticket": ("ticket", "6h", "3d", "1.0"),
    }
    for tier, (severity, short, long, burn) in expected.items():
        rule = alert_by_tier[tier]
        assert rule["labels"]["service"] == "checkout-api"
        assert rule["labels"]["slo"] == "availability"
        assert rule["labels"]["severity"] == severity
        assert short in rule["expr"]
        assert long in rule["expr"]
        assert burn in rule["expr"]
        assert "summary" in rule["annotations"]
        assert "description" in rule["annotations"]
        assert "runbook" in rule["annotations"]


def test_slo_spec_declares_availability_and_latency() -> None:
    spec = yaml.safe_load((ROOT / "slo" / "checkout-api.yaml").read_text(encoding="utf-8"))
    assert spec["service"] == "checkout-api"
    assert spec["availability"]["objective"] == 0.999
    assert spec["availability"]["window"] == "30d"
    assert spec["availability"]["sli"]["total_metric"] == "http_requests_total"
    assert spec["availability"]["sli"]["selector"]["service"] == "checkout-api"
    assert spec["latency"]["objective"] == 0.99
    assert spec["latency"]["threshold_seconds"] == 0.3
    assert spec["latency"]["sli"]["bucket_metric"] == "http_request_duration_seconds_bucket"


def test_grafana_dashboard_structure() -> None:
    dashboard = json.loads(
        (ROOT / "grafana" / "dashboards" / "slo-overview.json").read_text(encoding="utf-8")
    )
    assert dashboard["uid"] == "slo-overview"
    assert dashboard["title"]
    panels = dashboard["panels"]
    assert len(panels) >= 6
    titles = {panel["title"] for panel in panels}
    assert "Availability SLI" in titles
    assert "Error budget remaining %" in titles
    assert "Burn rate 5m / 1h / 6h" in titles
    assert "Request rate" in titles
    assert "p95 latency" in titles

    expressions = []
    for panel in panels:
        assert panel.get("targets")
        for target in panel["targets"]:
            expressions.append(target["expr"])
    joined = "\n".join(expressions)
    assert "slo:error_ratio:5m" in joined
    assert "slo:error_budget_remaining:ratio" in joined
    assert "slo:error_ratio:1h" in joined
    assert "slo:error_ratio:6h" in joined
    assert "http_requests_total" in joined
    assert "histogram_quantile(0.95" in joined
    assert "http_request_duration_seconds_bucket" in joined


def test_alertmanager_routing_structure() -> None:
    config = yaml.safe_load(
        (ROOT / "alertmanager" / "alertmanager.yml").read_text(encoding="utf-8")
    )
    receivers = {item["name"]: item for item in config["receivers"]}
    assert "pager-webhook" in receivers
    assert "ticket-webhook" in receivers
    page_url = receivers["pager-webhook"]["webhook_configs"][0]["url"]
    ticket_url = receivers["ticket-webhook"]["webhook_configs"][0]["url"]
    assert page_url == "http://webhook-sink:8085/page"
    assert ticket_url == "http://webhook-sink:8085/ticket"

    routes = config["route"]["routes"]
    page_routes = [
        route
        for route in routes
        if route.get("receiver") == "pager-webhook"
        and 'severity="page"' in route.get("matchers", [])
    ]
    ticket_routes = [
        route
        for route in routes
        if route.get("receiver") == "ticket-webhook"
        and 'severity="ticket"' in route.get("matchers", [])
    ]
    assert page_routes
    assert ticket_routes

    inhibit = config["inhibit_rules"][0]
    assert 'severity="page"' in inhibit["source_matchers"]
    assert 'severity="ticket"' in inhibit["target_matchers"]
    assert inhibit["equal"] == ["service", "slo"]


def _read(url: str) -> tuple[int, bytes]:
    try:
        with urllib.request.urlopen(url, timeout=2) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def _post_json(url: str, payload: dict) -> tuple[int, bytes]:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=2) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def test_checkout_server_metrics_and_fault_injection() -> None:
    checkout_server.METRICS = checkout_server.Metrics()
    httpd = checkout_server.serve("127.0.0.1", 0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    host, port = httpd.server_address
    base = f"http://{host}:{port}"
    try:
        status, body = _read(f"{base}/healthz")
        assert status == 200
        assert body.strip() == b"ok"

        status, _ = _read(f"{base}/checkout")
        assert status == 200

        status, body = _post_json(
            f"{base}/admin/fault", {"error_rate": 1.0, "latency_ms": 0}
        )
        assert status == 200
        fault = json.loads(body.decode("utf-8"))
        assert fault["error_rate"] == 1.0

        status, _ = _read(f"{base}/checkout")
        assert status == 500

        status, body = _post_json(
            f"{base}/admin/fault", {"error_rate": 0.0, "latency_ms": 5}
        )
        assert status == 200
        started = time.perf_counter()
        status, _ = _read(f"{base}/checkout")
        elapsed = time.perf_counter() - started
        assert status == 200
        assert elapsed >= 0.005

        status, body = _read(f"{base}/metrics")
        assert status == 200
        metrics = body.decode("utf-8")
        assert 'http_requests_total{service="checkout-api",code="200"}' in metrics
        assert 'http_requests_total{service="checkout-api",code="500"}' in metrics
        assert "http_request_duration_seconds_bucket" in metrics
        assert 'le="0.3"' in metrics
        assert 'le="+Inf"' in metrics
        assert "http_request_duration_seconds_sum" in metrics
        assert "http_request_duration_seconds_count" in metrics
        assert 'http_requests_total{service="checkout-api",code="500"} 1' in metrics
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2)
