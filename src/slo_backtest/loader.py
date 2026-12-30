"""Load historical SLI series from a JSON fixture or Prometheus."""

from __future__ import annotations

import json
import math
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from slo_backtest.spec import SLOSpec, SpecError, parse_duration


class LoadError(ValueError):
    """Raised when a fixture or Prometheus query cannot be loaded."""


@dataclass(frozen=True)
class Incident:
    id: str
    name: str
    start_ts: float
    end_ts: float
    min_severity: str


@dataclass(frozen=True)
class Sample:
    ts: float
    total_rate: float
    error_rate: float


@dataclass
class TimeSeries:
    step_seconds: float
    points: list[Sample]
    incidents: list[Incident] = field(default_factory=list)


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


def render_query(template: str, window: str, service: str) -> str:
    rendered = template.replace("{{.window}}", window)
    rendered = rendered.replace("{window}", window)
    rendered = rendered.replace("{service}", service)
    return rendered


def _prometheus_get(url: str) -> dict[str, Any]:
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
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
    params = urllib.parse.urlencode(
        {
            "query": query,
            "start": f"{start:.3f}",
            "end": f"{end:.3f}",
            "step": str(int(step_seconds) if float(step_seconds).is_integer() else step_seconds),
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


def load_prometheus(
    prometheus_url: str,
    spec: SLOSpec,
    window: str = "30d",
    step: str = "60s",
    end_ts: float | None = None,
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
    total_series = query_range(prometheus_url, total_query, start, end, step_seconds)

    error_series: dict[float, float] = {}
    if spec.queries.error_query:
        error_query = render_query(spec.queries.error_query, lookback, spec.service)
        error_series = query_range(prometheus_url, error_query, start, end, step_seconds)
    elif spec.queries.good_query:
        good_query = render_query(spec.queries.good_query, lookback, spec.service)
        good_series = query_range(prometheus_url, good_query, start, end, step_seconds)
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
    return TimeSeries(step_seconds=step_seconds, points=points, incidents=[])
