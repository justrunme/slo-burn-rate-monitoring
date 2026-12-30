"""Load historical SLI series from a JSON fixture, Prometheus, or OpenMetrics."""

from __future__ import annotations

import json
import math
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from slo_backtest.models import Incident, Sample, SLOSpec, TimeSeries
from slo_backtest.rules import render_query
from slo_backtest.spec import SpecError, parse_duration

__all__ = [
    "Incident",
    "LoadError",
    "Sample",
    "TimeSeries",
    "attach_incidents",
    "generate_openmetrics_30d",
    "load_fixture",
    "load_incidents",
    "load_prometheus",
    "query_range",
    "query_range_chunked",
    "rate_lookback_seconds",
    "render_query",
]

MAX_QUERY_POINTS = 10_000
MAX_CHUNK_SECONDS = 7 * 86400


class LoadError(ValueError):
    """Raised when a fixture or Prometheus query cannot be loaded."""


def _parse_incident(raw: dict[str, Any], index: int) -> Incident:
    try:
        incident_id = str(raw.get("id") or raw.get("name") or f"incident_{index + 1}")
        name = str(raw.get("name") or incident_id)
        start_ts = float(raw["start_ts"])
        end_ts = float(raw["end_ts"])
        min_severity = str(raw.get("min_severity") or "page")
    except (KeyError, TypeError, ValueError) as exc:
        raise LoadError(f"invalid incident: {raw}") from exc
    if end_ts < start_ts:
        raise LoadError(f"incident end_ts is before start_ts: {incident_id}")
    return Incident(
        id=incident_id,
        name=name,
        start_ts=start_ts,
        end_ts=end_ts,
        min_severity=min_severity,
    )


def load_incidents(path: str | Path) -> list[Incident]:
    incidents_path = Path(path)
    if not incidents_path.is_file():
        raise LoadError(f"incidents file not found: {incidents_path}")
    try:
        payload = json.loads(incidents_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise LoadError(f"invalid incidents JSON {incidents_path}: {exc}") from exc
    if isinstance(payload, list):
        raw_items = payload
    elif isinstance(payload, dict):
        raw_items = payload.get("incidents") or []
    else:
        raise LoadError("incidents file must be a JSON object or list")
    if not isinstance(raw_items, list):
        raise LoadError("incidents must be a list")
    return [
        _parse_incident(item, index)
        for index, item in enumerate(raw_items)
        if isinstance(item, dict)
    ]


def attach_incidents(series: TimeSeries, incidents: list[Incident]) -> TimeSeries:
    return TimeSeries(
        step_seconds=series.step_seconds,
        points=series.points,
        incidents=list(incidents),
    )


def load_fixture(path: str | Path) -> TimeSeries:
    fixture_path = Path(path)
    if not fixture_path.is_file():
        raise LoadError(f"fixture not found: {fixture_path}")
    try:
        payload = json.loads(fixture_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise LoadError(f"invalid JSON fixture {fixture_path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise LoadError("fixture must be a JSON object")
    try:
        step_seconds = float(payload["step_seconds"])
    except (KeyError, TypeError, ValueError) as exc:
        raise LoadError("fixture is missing step_seconds") from exc
    if step_seconds <= 0:
        raise LoadError("step_seconds must be positive")
    raw_points = payload.get("points")
    if not isinstance(raw_points, list) or not raw_points:
        raise LoadError("fixture is missing points")
    points: list[Sample] = []
    for index, raw in enumerate(raw_points):
        if not isinstance(raw, dict):
            raise LoadError(f"fixture point {index} must be an object")
        try:
            points.append(
                Sample(
                    ts=float(raw["ts"]),
                    total_rate=float(raw["total_rate"]),
                    error_rate=float(raw["error_rate"]),
                )
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise LoadError(f"invalid fixture point {index}: {raw}") from exc
    points.sort(key=lambda sample: sample.ts)
    incidents = [
        _parse_incident(item, index)
        for index, item in enumerate(payload.get("incidents") or [])
        if isinstance(item, dict)
    ]
    return TimeSeries(step_seconds=step_seconds, points=points, incidents=incidents)


def rate_lookback_seconds(step_seconds: float) -> int:
    return max(60, int(step_seconds) * 4)


def _prometheus_get(url: str) -> dict[str, Any]:
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.URLError as exc:
        raise LoadError(f"Prometheus request failed: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise LoadError(f"Prometheus returned invalid JSON: {exc}") from exc
    if not isinstance(payload, dict) or payload.get("status") != "success":
        raise LoadError(f"Prometheus query failed: {payload}")
    return payload


def query_range(
    prometheus_url: str,
    query: str,
    start: float,
    end: float,
    step_seconds: float,
) -> dict[float, float]:
    base = prometheus_url.rstrip("/")
    step_text = str(int(step_seconds) if float(step_seconds).is_integer() else step_seconds)
    params = urllib.parse.urlencode(
        {
            "query": query,
            "start": f"{start:.3f}",
            "end": f"{end:.3f}",
            "step": step_text,
        }
    )
    payload = _prometheus_get(f"{base}/api/v1/query_range?{params}")
    result = payload.get("data", {}).get("result", [])
    series: dict[float, float] = {}
    if not isinstance(result, list):
        return series
    for item in result:
        values = item.get("values") if isinstance(item, dict) else None
        if not isinstance(values, list):
            continue
        for pair in values:
            if not isinstance(pair, list) or len(pair) < 2:
                continue
            try:
                ts = float(pair[0])
                value = float(pair[1])
            except (TypeError, ValueError):
                continue
            if math.isnan(value) or math.isinf(value):
                continue
            series[ts] = series.get(ts, 0.0) + value
    return series


def _chunk_span_seconds(step_seconds: float) -> float:
    max_by_points = max(step_seconds, (MAX_QUERY_POINTS - 1) * step_seconds)
    return float(min(MAX_CHUNK_SECONDS, max_by_points))


def query_range_chunked(
    prometheus_url: str,
    query: str,
    start: float,
    end: float,
    step_seconds: float,
) -> dict[float, float]:
    if end < start:
        raise LoadError("query_range end is before start")
    span = _chunk_span_seconds(step_seconds)
    merged: dict[float, float] = {}
    cursor = start
    while cursor <= end + 1e-9:
        chunk_end = min(end, cursor + span)
        merged.update(query_range(prometheus_url, query, cursor, chunk_end, step_seconds))
        if chunk_end >= end:
            break
        cursor = chunk_end
    return merged


def load_prometheus(
    prometheus_url: str,
    spec: SLOSpec,
    window: str = "30d",
    step: str = "60s",
    end_ts: float | None = None,
    incidents: list[Incident] | None = None,
) -> TimeSeries:
    if not prometheus_url:
        raise LoadError("prometheus URL is required")
    try:
        window_seconds = parse_duration(window)
        step_seconds = float(parse_duration(step))
    except SpecError as exc:
        raise LoadError(str(exc)) from exc
    end = float(end_ts if end_ts is not None else time.time())
    start = end - window_seconds
    lookback = f"{rate_lookback_seconds(step_seconds)}s"
    total_query = render_query(spec.queries.total_query, lookback, spec.service)
    total_series = query_range_chunked(
        prometheus_url, total_query, start, end, step_seconds
    )

    error_series: dict[float, float] = {}
    if spec.queries.error_query:
        error_query = render_query(spec.queries.error_query, lookback, spec.service)
        error_series = query_range_chunked(
            prometheus_url, error_query, start, end, step_seconds
        )
    elif spec.queries.good_query:
        good_query = render_query(spec.queries.good_query, lookback, spec.service)
        good_series = query_range_chunked(
            prometheus_url, good_query, start, end, step_seconds
        )
        for ts, total in total_series.items():
            good = good_series.get(ts, 0.0)
            error_series[ts] = max(total - good, 0.0)
    else:
        raise LoadError("SLO spec does not define error or good metric queries")

    timestamps = sorted(set(total_series) | set(error_series))
    points = [
        Sample(
            ts=ts,
            total_rate=max(total_series.get(ts, 0.0), 0.0),
            error_rate=max(error_series.get(ts, 0.0), 0.0),
        )
        for ts in timestamps
        if total_series.get(ts, 0.0) > 0 or error_series.get(ts, 0.0) > 0
    ]
    if not points:
        raise LoadError("Prometheus returned no request-rate samples for the selected window")
    return TimeSeries(
        step_seconds=step_seconds,
        points=points,
        incidents=list(incidents or []),
    )


def _aligned_range(days: int, step_seconds: int, now: float | None = None) -> tuple[float, float]:
    if days <= 0:
        raise LoadError("days must be positive")
    if step_seconds <= 0:
        raise LoadError("step_seconds must be positive")
    current = float(now if now is not None else time.time())
    end_ts = float(int(current - 3600) // step_seconds * step_seconds)
    start_ts = end_ts - float(days * 86400)
    return start_ts, end_ts


def generate_openmetrics_30d(
    output_path: str | Path,
    incidents_path: str | Path,
    service: str = "checkout-api",
    days: int = 30,
    step_seconds: int = 300,
    now: float | None = None,
) -> dict[str, Any]:
    start_ts, end_ts = _aligned_range(days, step_seconds, now=now)
    fast_start = start_ts + 7 * 86400
    fast_end = fast_start + 20 * 60
    slow_start = start_ts + 14 * 86400
    slow_end = slow_start + 10 * 3600
    flap_start = start_ts + 25 * 86400
    flap_end = flap_start + 5 * 60

    def error_ratio_at(ts: float) -> float:
        if fast_start <= ts < fast_end:
            return 0.25
        if slow_start <= ts < slow_end:
            return 0.008
        if flap_start <= ts < flap_end:
            return 0.12
        return 0.0

    total_counter = 0
    error_counter = 0
    baseline_rps = 100.0
    lines = [
        "# HELP http_requests_total Total number of HTTP requests.",
        "# TYPE http_requests_total counter",
    ]
    ts = start_ts
    while ts <= end_ts + 1e-9:
        ratio = error_ratio_at(ts)
        increment = round(baseline_rps * step_seconds)
        errors = round(increment * ratio)
        total_counter += increment
        error_counter += errors
        good_counter = total_counter - error_counter
        lines.append(
            f'http_requests_total{{service="{service}",code="200"}} {good_counter} {ts:.3f}'
        )
        lines.append(
            f'http_requests_total{{service="{service}",code="500"}} {error_counter} {ts:.3f}'
        )
        ts += step_seconds
    lines.append("# EOF")

    metrics_file = Path(output_path)
    metrics_file.parent.mkdir(parents=True, exist_ok=True)
    metrics_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    incidents = [
        {
            "id": "fast_outage",
            "name": "fast_outage",
            "start_ts": fast_start,
            "end_ts": fast_end,
            "min_severity": "page",
        },
        {
            "id": "slow_burn",
            "name": "slow_burn",
            "start_ts": slow_start,
            "end_ts": slow_end,
            "min_severity": "page",
        },
    ]
    scenarios = [
        {
            "id": "fast_outage",
            "name": "fast_outage",
            "start_ts": fast_start,
            "end_ts": fast_end,
            "error_ratio": 0.25,
            "expected": "fast_burn_page",
        },
        {
            "id": "slow_burn",
            "name": "slow_burn",
            "start_ts": slow_start,
            "end_ts": slow_end,
            "error_ratio": 0.008,
            "expected": "medium_burn_page",
        },
        {
            "id": "transient_flap",
            "name": "transient_flap",
            "start_ts": flap_start,
            "end_ts": flap_end,
            "error_ratio": 0.12,
            "expected": "suppressed",
        },
    ]
    payload = {
        "service": service,
        "step_seconds": step_seconds,
        "start_ts": start_ts,
        "end_ts": end_ts,
        "days": days,
        "scenarios": scenarios,
        "incidents": incidents,
    }
    incidents_file = Path(incidents_path)
    incidents_file.parent.mkdir(parents=True, exist_ok=True)
    incidents_file.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return payload
