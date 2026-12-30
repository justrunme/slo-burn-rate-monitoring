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

from slo_backtest.cli import main
from slo_backtest.engine import (
    compare_backtests,
    run_backtest,
    run_multi_backtest,
    suggest_thresholds,
)
from slo_backtest.formatters import format_result
from slo_backtest.loader import (
    Sample,
    TimeSeries,
    generate_openmetrics_30d,
    load_fixture,
    load_prometheus,
)
from slo_backtest.rules import render_rules
from slo_backtest.spec import load_slo_spec, load_slo_specs

LAB_SPEC = ROOT / "slo" / "checkout-api.yaml"
RELAXED_SPEC = ROOT / "slo" / "checkout-api-relaxed.yaml"
OPENSLO_SPEC = ROOT / "slo" / "checkout-openslo.yaml"
SLOTH_SPEC = ROOT / "slo" / "checkout-sloth.yaml"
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
        def do_GET(self) -> None:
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

        def log_message(self, format: str, *args) -> None:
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


def test_sloth_yaml_spec_parsing() -> None:
    specs = load_slo_specs(SLOTH_SPEC)
    assert len(specs) == 1
    spec = specs[0]
    assert spec.source_format == "sloth"
    assert spec.service == "checkout-api"
    assert spec.name == "requests-availability"
    assert spec.objective == 0.999
    assert spec.window_days == 30
    assert len(spec.tiers) == 4
    assert spec.tiers[0].burn_rate == 14.4
    assert "{{.window}}" in spec.queries.total_query
    assert "5.." in (spec.queries.error_query or "")


def test_multi_document_and_repeatable_spec_paths(tmp_path: Path) -> None:
    combined = tmp_path / "combined.yaml"
    combined.write_text(
        LAB_SPEC.read_text(encoding="utf-8")
        + "\n---\n"
        + OPENSLO_SPEC.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    specs = load_slo_specs([combined, SLOTH_SPEC])
    formats = {spec.source_format for spec in specs}
    names = {spec.name for spec in specs}
    assert formats == {"lab", "openslo", "sloth"}
    assert names == {"availability", "checkout-api-availability", "requests-availability"}


def test_multi_slo_backtest_on_fixture() -> None:
    specs = load_slo_specs([LAB_SPEC, OPENSLO_SPEC, SLOTH_SPEC])
    series = load_fixture(FIXTURE)
    series_map = {spec.key(): series for spec in specs}
    result = run_multi_backtest(specs, series_map)
    assert len(result.results) == 3
    assert all(item.missed_incidents == [] for item in result.results)
    assert all(item.page_alerts_count >= 2 for item in result.results)
    table = format_result(result, "table")
    assert "SLO multi backtest: 3 specifications" in table
    payload = json.loads(format_result(result, "json"))
    assert payload["slo_count"] == 3
    markdown = format_result(result, "markdown")
    assert markdown.startswith("# SLO multi backtest:")

    assert (
        main(
            [
                "--spec",
                str(LAB_SPEC),
                "--spec",
                str(OPENSLO_SPEC),
                "--fixture",
                str(FIXTURE),
                "--format",
                "table",
            ]
        )
        == 0
    )


def test_rule_generation_from_openslo_and_sloth() -> None:
    lab_rules = render_rules(load_slo_specs(LAB_SPEC))
    committed = (ROOT / "prometheus" / "rules" / "slo-rules.yml").read_text(encoding="utf-8")
    assert lab_rules == committed
    assert "CheckoutApiFastBurnPage" in lab_rules

    openslo_rules = render_rules(load_slo_specs(OPENSLO_SPEC))
    assert "slo:error_ratio:5m" in openslo_rules
    assert "checkout-api-availability" in openslo_rules
    assert "CheckoutApiFastBurnPage" in openslo_rules
    assert 'code!~"5.."' in openslo_rules

    sloth_rules = render_rules(load_slo_specs(SLOTH_SPEC))
    assert "requests-availability" in sloth_rules
    assert "slo:error_budget_remaining:ratio" in sloth_rules
    assert "severity: page" in sloth_rules


def test_openmetrics_30d_generator_format(tmp_path: Path) -> None:
    metrics_path = tmp_path / "metrics.om"
    incidents_path = tmp_path / "incidents.json"
    payload = generate_openmetrics_30d(
        metrics_path,
        incidents_path,
        service="checkout-api",
        days=30,
        step_seconds=300,
        now=1_767_830_400.0,
    )
    text = metrics_path.read_text(encoding="utf-8")
    assert text.startswith("# HELP http_requests_total")
    assert "# TYPE http_requests_total counter" in text
    assert text.rstrip().endswith("# EOF")
    assert 'http_requests_total{service="checkout-api",code="200"}' in text
    assert 'http_requests_total{service="checkout-api",code="500"}' in text

    good_values: list[int] = []
    error_values: list[int] = []
    for line in text.splitlines():
        if line.startswith("http_requests_total{") and 'code="200"' in line:
            good_values.append(int(line.split()[1]))
        if line.startswith("http_requests_total{") and 'code="500"' in line:
            error_values.append(int(line.split()[1]))
    assert good_values
    assert error_values
    assert good_values == sorted(good_values)
    assert error_values == sorted(error_values)
    assert good_values[-1] > good_values[0]
    assert payload["incidents"][0]["id"] == "fast_outage"
    written = json.loads(incidents_path.read_text(encoding="utf-8"))
    assert {item["id"] for item in written["incidents"]} == {"fast_outage", "slow_burn"}
    assert {item["id"] for item in written["scenarios"]} == {
        "fast_outage",
        "slow_burn",
        "transient_flap",
    }


def test_threshold_tuning_finds_lower_paging_candidate() -> None:
    spec = load_slo_spec(LAB_SPEC)
    series = load_fixture(FIXTURE)
    baseline = run_backtest(spec, series)
    candidates = suggest_thresholds(spec, series, max_candidates=5)
    assert candidates
    assert all(item.missed_incidents == 0 for item in candidates)
    best = candidates[0]
    assert best.total_paging_minutes <= baseline.total_paging_minutes
    assert any(
        item.total_paging_minutes < baseline.total_paging_minutes for item in candidates
    )
    table = format_result(candidates, "table")
    assert "SLO threshold tune" in table
    payload = json.loads(format_result(candidates, "json"))
    assert payload["count"] == len(candidates)
    markdown = format_result(candidates, "markdown")
    assert markdown.startswith("# SLO threshold tune")

    assert (
        main(
            [
                "tune",
                "--spec",
                str(LAB_SPEC),
                "--fixture",
                str(FIXTURE),
                "--format",
                "json",
            ]
        )
        == 0
    )


def test_cli_subcommands_generate_rules_and_openmetrics(tmp_path: Path) -> None:
    rules_path = tmp_path / "rules.yml"
    assert (
        main(
            [
                "generate-rules",
                "--spec",
                str(LAB_SPEC),
                "--output",
                str(rules_path),
            ]
        )
        == 0
    )
    generated = rules_path.read_text(encoding="utf-8")
    assert "CheckoutApiFastBurnPage" in generated
    assert (
        main(
            [
                "generate-rules",
                "--spec",
                str(LAB_SPEC),
                "--output",
                str(rules_path),
                "--check",
            ]
        )
        == 0
    )

    metrics_path = tmp_path / "out.om"
    incidents_path = tmp_path / "incidents.json"
    assert (
        main(
            [
                "gen-openmetrics",
                "--output",
                str(metrics_path),
                "--incidents-out",
                str(incidents_path),
                "--days",
                "30",
            ]
        )
        == 0
    )
    assert metrics_path.read_text(encoding="utf-8").rstrip().endswith("# EOF")
    assert incidents_path.is_file()


def test_prometheus_loader_chunks_long_windows() -> None:
    spec = load_slo_spec(LAB_SPEC)
    start = 1_767_225_600.0
    seen_spans: list[float] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path != "/api/v1/query_range":
                self.send_response(404)
                self.end_headers()
                return
            params = parse_qs(parsed.query)
            query_start = float(params.get("start", ["0"])[0])
            query_end = float(params.get("end", ["0"])[0])
            seen_spans.append(query_end - query_start)
            query = params.get("query", [""])[0]
            values = []
            ts = query_start
            while ts <= query_end + 1e-6:
                value = "1" if "5.." in query else "100"
                values.append([ts, value])
                ts += 300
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

        def log_message(self, format: str, *args) -> None:
            return

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    host, port = httpd.server_address
    try:
        series = load_prometheus(
            f"http://{host}:{port}",
            spec,
            window="30d",
            step="5m",
            end_ts=start + 30 * 86400,
        )
        assert series.points
        assert seen_spans
        assert max(seen_spans) <= 7 * 86400 + 1
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2)
