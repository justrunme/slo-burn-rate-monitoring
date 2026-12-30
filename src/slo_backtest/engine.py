"""Replay multi-window multi-burn-rate alerts over a historical series."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any

from slo_backtest.loader import Incident, TimeSeries
from slo_backtest.spec import BurnTier, SLOSpec

SEVERITY_RANK = {"ticket": 1, "page": 2, "none": 0}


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
class BacktestSummary:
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
    baseline: BacktestSummary
    candidate: BacktestSummary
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


def isoformat(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _window_bounds(points_ts: list[float], index: int, window_seconds: int) -> tuple[int, int]:
    end_ts = points_ts[index]
    start_limit = end_ts - window_seconds
    start_index = index
    while start_index > 0 and points_ts[start_index - 1] > start_limit:
        start_index -= 1
    return start_index, index


def _prefix_sums(series: TimeSeries) -> tuple[list[float], list[float], list[float]]:
    errors = [0.0]
    totals = [0.0]
    timestamps = [sample.ts for sample in series.points]
    step = series.step_seconds
    for index, sample in enumerate(series.points):
        if index == 0:
            dt = step
        else:
            dt = max(sample.ts - series.points[index - 1].ts, 0.0) or step
        errors.append(errors[-1] + max(sample.error_rate, 0.0) * dt)
        totals.append(totals[-1] + max(sample.total_rate, 0.0) * dt)
    return timestamps, errors, totals


def window_ratio(
    timestamps: list[float],
    error_prefix: list[float],
    total_prefix: list[float],
    index: int,
    window_seconds: int,
) -> float:
    start_index, end_index = _window_bounds(timestamps, index, window_seconds)
    errors = error_prefix[end_index + 1] - error_prefix[start_index]
    totals = total_prefix[end_index + 1] - total_prefix[start_index]
    if totals <= 0:
        return 0.0
    return errors / totals


def _tier_firing_mask(
    spec: SLOSpec,
    series: TimeSeries,
    tier: BurnTier,
    timestamps: list[float],
    error_prefix: list[float],
    total_prefix: list[float],
) -> tuple[list[bool], list[float]]:
    budget = 1.0 - spec.objective
    threshold = tier.burn_rate * budget
    firing: list[bool] = []
    burn_rates: list[float] = []
    for index in range(len(series.points)):
        short_ratio = window_ratio(
            timestamps, error_prefix, total_prefix, index, tier.short_window_seconds
        )
        long_ratio = window_ratio(
            timestamps, error_prefix, total_prefix, index, tier.long_window_seconds
        )
        is_firing = short_ratio > threshold and long_ratio > threshold
        firing.append(is_firing)
        peak = max(short_ratio, long_ratio) / budget if budget > 0 else 0.0
        burn_rates.append(peak)
    return firing, burn_rates


def _episodes_from_mask(
    series: TimeSeries,
    tier: BurnTier,
    firing: list[bool],
    burn_rates: list[float],
) -> list[AlertEpisode]:
    episodes: list[AlertEpisode] = []
    start_index: int | None = None
    peak = 0.0

    def close(end_index: int) -> None:
        nonlocal start_index, peak
        if start_index is None:
            return
        start_ts = series.points[start_index].ts
        end_ts = series.points[end_index].ts
        sample_count = end_index - start_index + 1
        duration_minutes = sample_count * series.step_seconds / 60.0
        episodes.append(
            AlertEpisode(
                tier=tier.name,
                severity=tier.severity,
                start_ts=start_ts,
                end_ts=end_ts,
                duration_minutes=duration_minutes,
                peak_burn_rate=peak,
            )
        )
        start_index = None
        peak = 0.0

    for index, is_firing in enumerate(firing):
        if is_firing:
            if start_index is None:
                start_index = index
                peak = burn_rates[index]
            else:
                peak = max(peak, burn_rates[index])
        elif start_index is not None:
            close(index - 1)
    if start_index is not None:
        close(len(firing) - 1)
    return episodes


def _overlaps(episode: AlertEpisode, incident: Incident, step_seconds: float) -> bool:
    episode_end = episode.end_ts + step_seconds
    return episode.start_ts < incident.end_ts and episode_end > incident.start_ts


def _severity_meets(alert_severity: str, required: str) -> bool:
    if required in {"", "none"}:
        return True
    return SEVERITY_RANK.get(alert_severity, 0) >= SEVERITY_RANK.get(required, 0)


def _incident_detection(
    incidents: list[Incident],
    episodes: list[AlertEpisode],
    step_seconds: float,
) -> tuple[list[Incident], float | None, int]:
    missed: list[Incident] = []
    detect_times: list[float] = []
    detected = 0
    for incident in incidents:
        if incident.min_severity in {"", "none"}:
            continue
        matches = [
            episode
            for episode in episodes
            if _overlaps(episode, incident, step_seconds)
            and _severity_meets(episode.severity, incident.min_severity)
        ]
        if not matches:
            missed.append(incident)
            continue
        detected += 1
        first_alert = min(episode.start_ts for episode in matches)
        detect_times.append(max(first_alert - incident.start_ts, 0.0) / 60.0)
    mttd = sum(detect_times) / len(detect_times) if detect_times else None
    return missed, mttd, detected


def error_budget_consumed_pct(spec: SLOSpec, series: TimeSeries) -> float:
    _, error_prefix, total_prefix = _prefix_sums(series)
    total = total_prefix[-1]
    if total <= 0:
        return 0.0
    budget = 1.0 - spec.objective
    if budget <= 0:
        return 0.0
    actual_ratio = error_prefix[-1] / total
    return actual_ratio / budget * 100.0


def run_backtest(spec: SLOSpec, series: TimeSeries) -> BacktestSummary:
    if not series.points:
        raise ValueError("time series has no points")
    timestamps, error_prefix, total_prefix = _prefix_sums(series)
    episodes: list[AlertEpisode] = []
    for tier in spec.tiers:
        firing, burn_rates = _tier_firing_mask(
            spec, series, tier, timestamps, error_prefix, total_prefix
        )
        episodes.extend(_episodes_from_mask(series, tier, firing, burn_rates))
    episodes.sort(key=lambda item: (item.start_ts, item.tier))

    page_episodes = [item for item in episodes if item.severity == "page"]
    ticket_episodes = [item for item in episodes if item.severity == "ticket"]
    missed, mttd, detected = _incident_detection(
        series.incidents, episodes, series.step_seconds
    )
    return BacktestSummary(
        spec_name=spec.name,
        service=spec.service,
        objective=spec.objective,
        page_alerts_count=len(page_episodes),
        ticket_alerts_count=len(ticket_episodes),
        total_paging_minutes=sum(item.duration_minutes for item in page_episodes),
        total_ticket_minutes=sum(item.duration_minutes for item in ticket_episodes),
        error_budget_consumed_pct=error_budget_consumed_pct(spec, series),
        episodes=episodes,
        missed_incidents=missed,
        mean_time_to_detect_minutes=mttd,
        detected_incidents=detected,
    )


def _delta(candidate: float | None, baseline: float | None) -> float | None:
    if candidate is None or baseline is None:
        return None
    return candidate - baseline


def compare_backtests(baseline: BacktestSummary, candidate: BacktestSummary) -> CompareResult:
    return CompareResult(
        baseline=baseline,
        candidate=candidate,
        page_alerts_delta=candidate.page_alerts_count - baseline.page_alerts_count,
        paging_minutes_delta=candidate.total_paging_minutes - baseline.total_paging_minutes,
        ticket_alerts_delta=candidate.ticket_alerts_count - baseline.ticket_alerts_count,
        ticket_minutes_delta=candidate.total_ticket_minutes - baseline.total_ticket_minutes,
        missed_incidents_delta=len(candidate.missed_incidents) - len(baseline.missed_incidents),
        mttd_delta_minutes=_delta(
            candidate.mean_time_to_detect_minutes,
            baseline.mean_time_to_detect_minutes,
        ),
    )
