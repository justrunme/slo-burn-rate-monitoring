"""Typed dataclasses shared by the SLO backtester."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any


def isoformat(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class BurnTier:
    name: str
    burn_rate: float
    short_window: str
    long_window: str
    short_window_seconds: int
    long_window_seconds: int
    severity: str


@dataclass(frozen=True)
class MetricQueries:
    total_query: str
    error_query: str | None = None
    good_query: str | None = None


@dataclass(frozen=True)
class SLOSpec:
    name: str
    service: str
    objective: float
    window_days: float
    tiers: list[BurnTier]
    queries: MetricQueries = field(
        default_factory=lambda: MetricQueries(
            total_query='sum(rate(http_requests_total{service="{service}"}[{window}]))',
            error_query=(
                'sum(rate(http_requests_total{service="{service}",code=~"5.."}[{window}]))'
            ),
        )
    )
    source_format: str = "lab"
    recording_windows: tuple[str, ...] = (
        "5m",
        "30m",
        "1h",
        "2h",
        "6h",
        "1d",
        "3d",
        "30d",
    )

    def key(self) -> str:
        return f"{self.service}:{self.name}"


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


@dataclass(frozen=True)
class AlertEpisode:
    tier: str
    severity: str
    start_ts: float
    end_ts: float
    duration_minutes: float
    peak_burn_rate: float

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["start_ts"] = isoformat(self.start_ts)
        payload["end_ts"] = isoformat(self.end_ts)
        return payload


@dataclass
class BacktestResult:
    spec_name: str
    service: str
    objective: float
    page_alerts_count: int
    ticket_alerts_count: int
    total_paging_minutes: float
    total_ticket_minutes: float
    error_budget_consumed_pct: float
    episodes: list[AlertEpisode] = field(default_factory=list)
    missed_incidents: list[Incident] = field(default_factory=list)
    mean_time_to_detect_minutes: float | None = None
    detected_incidents: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "spec_name": self.spec_name,
            "service": self.service,
            "objective": self.objective,
            "page_alerts_count": self.page_alerts_count,
            "ticket_alerts_count": self.ticket_alerts_count,
            "total_paging_minutes": self.total_paging_minutes,
            "total_ticket_minutes": self.total_ticket_minutes,
            "error_budget_consumed_pct": self.error_budget_consumed_pct,
            "mean_time_to_detect_minutes": self.mean_time_to_detect_minutes,
            "detected_incidents": self.detected_incidents,
            "episodes": [episode.to_dict() for episode in self.episodes],
            "missed_incidents": [
                {
                    "id": incident.id,
                    "name": incident.name,
                    "start_ts": isoformat(incident.start_ts),
                    "end_ts": isoformat(incident.end_ts),
                    "min_severity": incident.min_severity,
                }
                for incident in self.missed_incidents
            ],
        }


@dataclass
class CompareResult:
    baseline: BacktestResult
    candidate: BacktestResult
    page_alerts_delta: int
    paging_minutes_delta: float
    ticket_alerts_delta: int
    ticket_minutes_delta: float
    missed_incidents_delta: int
    mttd_delta_minutes: float | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "baseline": self.baseline.to_dict(),
            "candidate": self.candidate.to_dict(),
            "deltas": {
                "page_alerts_count": self.page_alerts_delta,
                "total_paging_minutes": self.paging_minutes_delta,
                "ticket_alerts_count": self.ticket_alerts_delta,
                "total_ticket_minutes": self.ticket_minutes_delta,
                "missed_incidents": self.missed_incidents_delta,
                "mean_time_to_detect_minutes": self.mttd_delta_minutes,
            },
        }


@dataclass
class TuneCandidate:
    fast_burn: float
    fast_short: str
    fast_long: str
    slow_burn: float
    slow_short: str
    slow_long: str
    page_alerts_count: int
    total_paging_minutes: float
    missed_incidents: int
    mean_time_to_detect_minutes: float | None
    ticket_alerts_count: int = 0
    total_ticket_minutes: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class MultiBacktestResult:
    results: list[BacktestResult] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "slo_count": len(self.results),
            "page_alerts_count": sum(item.page_alerts_count for item in self.results),
            "ticket_alerts_count": sum(item.ticket_alerts_count for item in self.results),
            "total_paging_minutes": sum(item.total_paging_minutes for item in self.results),
            "total_ticket_minutes": sum(item.total_ticket_minutes for item in self.results),
            "missed_incidents": sum(len(item.missed_incidents) for item in self.results),
            "results": [item.to_dict() for item in self.results],
        }
