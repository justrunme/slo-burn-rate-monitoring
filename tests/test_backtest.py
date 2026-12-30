"""Deterministic tests for the SLO alert backtester."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from slo_backtest.cli import main  # noqa: E402
from slo_backtest.engine import compare_backtests, run_backtest  # noqa: E402
from slo_backtest.formatters import format_result  # noqa: E402
from slo_backtest.loader import Sample, TimeSeries, load_fixture, load_prometheus  # noqa: E402
from slo_backtest.spec import load_slo_spec  # noqa: E402

LAB_SPEC = ROOT / "slo" / "checkout-api.yaml"
RELAXED_SPEC = ROOT / "slo" / "checkout-api-relaxed.yaml"
OPENSLO_SPEC = ROOT / "slo" / "checkout-openslo.yaml"
FIXTURE = ROOT / "fixtures" / "checkout-30d.json"


def _series(
    error_ratios: list[float],
    step_seconds: float = 60.0,
    start_ts: float = 1_767_225_600.0,
    total_rate: float = 100.0,
    incidents=None,
) -> TimeSeries:
    points = [
        Sample(
            ts=start_ts + index * step_seconds,
            total_rate=total_rate,
            error_rate=total_rate * ratio,
        )
        for index, ratio in enumerate(error_ratios)
    ]
    return TimeSeries(
        step_seconds=step_seconds,
        points=points,
        incidents=list(incidents or []),
    )


def test_lab_yaml_spec_parsing() -> None:
    spec = load_slo_spec(LAB_SPEC)
    assert spec.source_format == "lab"
    assert spec.service == "checkout-api"
    assert spec.name == "availability"
    assert spec.objective == 0.999
    assert spec.window_days == 30
    assert [tier.name for tier in spec.tiers] == [
        "fast_burn_page",
        "medium_burn_page",
        "slow_burn_ticket",
        "chronic_burn_ticket",
    ]
    assert spec.tiers[0].burn_rate == 14.4
    assert spec.tiers[0].short_window == "5m"
    assert spec.tiers[0].long_window == "1h"
    assert "http_requests_total" in spec.queries.total_query
    assert "5.." in (spec.queries.error_query or "")


def test_openslo_v1_yaml_spec_parsing() -> None:
    spec = load_slo_spec(OPENSLO_SPEC)
    assert spec.source_format == "openslo"
    assert spec.service == "checkout-api"
    assert spec.name == "checkout-api-availability"
    assert spec.objective == 0.999
    assert spec.window_days == 30
    assert len(spec.tiers) == 4
    assert spec.tiers[0].burn_rate == 14.4
    assert spec.tiers[1].burn_rate == 6.0
    assert spec.tiers[2].burn_rate == 3.0
    assert spec.tiers[3].burn_rate == 1.0
    assert spec.queries.good_query is not None
    assert "{{.window}}" in spec.queries.total_query


def test_healthy_series_fires_no_alerts() -> None:
    spec = load_slo_spec(LAB_SPEC)
    summary = run_backtest(spec, _series([0.0] * 180, step_seconds=60.0))
    assert summary.page_alerts_count == 0
    assert summary.ticket_alerts_count == 0
    assert summary.episodes == []
    assert summary.error_budget_consumed_pct == 0.0


def test_fast_spike_pages_fast_burn() -> None:
    spec = load_slo_spec(LAB_SPEC)
    ratios = [0.0] * 60 + [0.25] * 20 + [0.0] * 60
    summary = run_backtest(spec, _series(ratios, step_seconds=60.0))
    fast_pages = [
        episode
        for episode in summary.episodes
        if episode.tier == "fast_burn_page" and episode.severity == "page"
    ]
    assert fast_pages
    assert summary.page_alerts_count >= 1
    assert fast_pages[0].peak_burn_rate > 14.4


def test_slow_burn_fires_medium_or_slow_tier() -> None:
    spec = load_slo_spec(LAB_SPEC)
    ratios = [0.0] * 24 + [0.008] * 120 + [0.0] * 24
    summary = run_backtest(spec, _series(ratios, step_seconds=300.0))
    tiers = {episode.tier for episode in summary.episodes}
    assert "medium_burn_page" in tiers or "slow_burn_ticket" in tiers
    assert summary.page_alerts_count + summary.ticket_alerts_count >= 1


def test_flapping_spike_is_suppressed() -> None:
    spec = load_slo_spec(LAB_SPEC)
    # Three days of healthy history keep the 1h, 6h, 1d, and 3d windows long
    # enough that a single 5-minute blip cannot lift the long window.
    healthy_points = 3 * 24 * 12
    ratios = [0.0] * healthy_points + [0.12] + [0.0] * 24
    summary = run_backtest(spec, _series(ratios, step_seconds=300.0))
    assert summary.page_alerts_count == 0
    assert summary.ticket_alerts_count == 0
    assert summary.episodes == []


def test_missed_incident_detection() -> None:
    spec = load_slo_spec(LAB_SPEC)
    start = 1_767_225_600.0
    from slo_backtest.loader import Incident

    incidents = [
        Incident(
            id="silent_outage",
            name="silent_outage",
            start_ts=start + 600,
            end_ts=start + 1800,
            min_severity="page",
        )
    ]
    summary = run_backtest(
        spec, _series([0.0] * 60, step_seconds=60.0, start_ts=start, incidents=incidents)
    )
    assert summary.page_alerts_count == 0
    assert [incident.id for incident in summary.missed_incidents] == ["silent_outage"]
    assert summary.mean_time_to_detect_minutes is None


def test_detected_incident_records_mttd() -> None:
    spec = load_slo_spec(LAB_SPEC)
    start = 1_767_225_600.0
    from slo_backtest.loader import Incident

    incidents = [
        Incident(
            id="fast_outage",
            name="fast_outage",
            start_ts=start + 3600,
            end_ts=start + 4800,
            min_severity="page",
        )
    ]
    ratios = [0.0] * 60 + [0.25] * 20 + [0.0] * 40
    summary = run_backtest(
        spec,
        _series(ratios, step_seconds=60.0, start_ts=start, incidents=incidents),
    )
    assert summary.missed_incidents == []
    assert summary.detected_incidents == 1
    assert summary.mean_time_to_detect_minutes is not None
    assert summary.mean_time_to_detect_minutes >= 0.0


def test_fixture_contains_labeled_scenarios() -> None:
    series = load_fixture(FIXTURE)
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert series.step_seconds == 300
    assert len(series.points) == 2016
    scenario_ids = {item["id"] for item in payload["scenarios"]}
    assert scenario_ids == {"fast_outage", "slow_burn", "transient_flap"}
    assert {incident.id for incident in series.incidents} == {"fast_outage", "slow_burn"}


def test_fixture_backtest_detects_labeled_incidents() -> None:
    spec = load_slo_spec(LAB_SPEC)
    summary = run_backtest(spec, load_fixture(FIXTURE))
    tiers = {episode.tier for episode in summary.episodes}
    assert "fast_burn_page" in tiers
    assert "medium_burn_page" in tiers
    assert summary.missed_incidents == []
    assert summary.page_alerts_count >= 2
    flap = next(
        item
        for item in json.loads(FIXTURE.read_text(encoding="utf-8"))["scenarios"]
        if item["id"] == "transient_flap"
    )
    overlapping = [
        episode
        for episode in summary.episodes
        if episode.start_ts < flap["end_ts"] and episode.end_ts + 300 > flap["start_ts"]
    ]
    assert overlapping == []


def test_compare_mode_deltas_between_baseline_and_relaxed() -> None:
    series = load_fixture(FIXTURE)
    baseline = run_backtest(load_slo_spec(LAB_SPEC), series)
    candidate = run_backtest(load_slo_spec(RELAXED_SPEC), series)
    result = compare_backtests(baseline, candidate)
    assert result.page_alerts_delta <= 0
    assert len(candidate.missed_incidents) >= 1
    assert any(incident.id == "slow_burn" for incident in candidate.missed_incidents)
    assert result.missed_incidents_delta >= 1
    assert baseline.page_alerts_count > candidate.page_alerts_count


def test_output_formats_and_cli_exit_codes(tmp_path: Path) -> None:
    table = format_result(
        run_backtest(load_slo_spec(LAB_SPEC), load_fixture(FIXTURE)), "table"
    )
    json_text = format_result(
        run_backtest(load_slo_spec(LAB_SPEC), load_fixture(FIXTURE)), "json"
    )
    markdown = format_result(
        run_backtest(load_slo_spec(LAB_SPEC), load_fixture(FIXTURE)), "markdown"
    )
    assert "page_alerts_count" in table
    payload = json.loads(json_text)
    assert "episodes" in payload
    assert payload["page_alerts_count"] >= 1
    assert markdown.startswith("# SLO backtest report:")
    assert "## Alert episodes" in markdown
    assert "## Missed incidents" in markdown

    assert (
        main(
            [
                "--spec",
                str(LAB_SPEC),
                "--fixture",
                str(FIXTURE),
                "--format",
                "table",
            ]
        )
        == 0
    )
    assert (
        main(
            [
                "--spec",
                str(OPENSLO_SPEC),
                "--fixture",
                str(FIXTURE),
                "--format",
                "json",
            ]
        )
        == 0
    )
    output_path = tmp_path / "report.md"
    assert (
        main(
            [
                "--spec",
                str(LAB_SPEC),
                "--fixture",
                str(FIXTURE),
                "--compare",
                str(RELAXED_SPEC),
                "--format",
                "markdown",
                "--output",
                str(output_path),
            ]
        )
        == 0
    )
    report = output_path.read_text(encoding="utf-8")
    assert "page_alerts_count" in report
    assert "Delta" in report

    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT / "src")
    missing = subprocess.run(
        [sys.executable, "-m", "slo_backtest"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert missing.returncode != 0

    bad_spec = main(["--spec", str(ROOT / "slo" / "missing.yaml"), "--fixture", str(FIXTURE)])
    assert bad_spec == 1


def test_prometheus_loader_reads_query_range() -> None:
    spec = load_slo_spec(LAB_SPEC)
    start = 1_767_225_600.0

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path != "/api/v1/query_range":
                self.send_response(404)
                self.end_headers()
                return
            query = parse_qs(parsed.query).get("query", [""])[0]
            values = []
            for index in range(6):
                ts = start + index * 60
                if "5.." in query:
                    value = "20" if index >= 2 else "0"
                else:
                    value = "100"
                values.append([ts, value])
            body = json.dumps(
                {
                    "status": "success",
                    "data": {"resultType": "matrix", "result": [{"metric": {}, "values": values}]},
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args) -> None:  # noqa: A003
            return

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    host, port = httpd.server_address
    try:
        series = load_prometheus(
            f"http://{host}:{port}",
            spec,
            window="6m",
            step="60s",
            end_ts=start + 300,
        )
        assert len(series.points) == 6
        assert series.points[0].error_rate == 0.0
        assert series.points[-1].error_rate == 20.0
        summary = run_backtest(spec, series)
        assert summary.page_alerts_count >= 1
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2)
