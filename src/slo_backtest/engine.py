"""Replay multi-window multi-burn-rate alerts over a historical series."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace

from slo_backtest.models import (
    AlertEpisode,
    BacktestResult,
    BurnTier,
    CompareResult,
    Incident,
    MultiBacktestResult,
    SLOSpec,
    TimeSeries,
    TuneCandidate,
)
from slo_backtest.spec import default_tiers, parse_duration

SEVERITY_RANK = {"ticket": 1, "page": 2, "none": 0}

TUNE_FAST_BURNS = (14.4, 16.0, 18.0, 20.0)
TUNE_FAST_SHORTS = ("5m",)
TUNE_FAST_LONGS = ("1h",)
TUNE_SLOW_BURNS = (6.0, 7.0, 7.5, 8.5, 10.0)
TUNE_SLOW_SHORTS = ("30m", "1h")
TUNE_SLOW_LONGS = ("6h",)

__all__ = [
    "AlertEpisode",
    "BacktestResult",
    "CompareResult",
    "MultiBacktestResult",
    "TuneCandidate",
    "compare_backtests",
    "run_backtest",
    "run_multi_backtest",
    "suggest_thresholds",
    "window_ratio",
]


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


def run_backtest(spec: SLOSpec, series: TimeSeries) -> BacktestResult:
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
    return BacktestResult(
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


def _series_for_spec(
    spec: SLOSpec,
    series_map: Mapping[str, TimeSeries],
) -> TimeSeries:
    for key in (spec.key(), spec.name, spec.service):
        if key in series_map:
            return series_map[key]
    if len(series_map) == 1:
        return next(iter(series_map.values()))
    raise ValueError(f"no time series found for SLO {spec.key()}")


def run_multi_backtest(
    specs: Sequence[SLOSpec],
    series_map: Mapping[str, TimeSeries],
) -> MultiBacktestResult:
    if not specs:
        raise ValueError("at least one SLO spec is required")
    results = [run_backtest(spec, _series_for_spec(spec, series_map)) for spec in specs]
    return MultiBacktestResult(results=results)


def _delta(candidate: float | None, baseline: float | None) -> float | None:
    if candidate is None or baseline is None:
        return None
    return candidate - baseline


def compare_backtests(baseline: BacktestResult, candidate: BacktestResult) -> CompareResult:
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


def _tier(
    name: str,
    burn_rate: float,
    short_window: str,
    long_window: str,
    severity: str,
) -> BurnTier:
    return BurnTier(
        name=name,
        burn_rate=burn_rate,
        short_window=short_window,
        long_window=long_window,
        short_window_seconds=parse_duration(short_window),
        long_window_seconds=parse_duration(long_window),
        severity=severity,
    )


def _ticket_tiers(spec: SLOSpec) -> list[BurnTier]:
    tickets = [tier for tier in spec.tiers if tier.severity == "ticket"]
    if tickets:
        return tickets
    return [tier for tier in default_tiers() if tier.severity == "ticket"]


def _candidate_spec(
    spec: SLOSpec,
    fast_burn: float,
    fast_short: str,
    fast_long: str,
    slow_burn: float,
    slow_short: str,
    slow_long: str,
) -> SLOSpec:
    tiers = [
        _tier("fast_burn_page", fast_burn, fast_short, fast_long, "page"),
        _tier("medium_burn_page", slow_burn, slow_short, slow_long, "page"),
        *_ticket_tiers(spec),
    ]
    return replace(spec, tiers=tiers)


def suggest_thresholds(
    spec: SLOSpec,
    series: TimeSeries,
    max_candidates: int = 5,
) -> list[TuneCandidate]:
    if max_candidates <= 0:
        raise ValueError("max_candidates must be positive")
    if not series.incidents:
        raise ValueError("threshold tuning requires labeled incidents")

    ranked: list[TuneCandidate] = []
    for fast_burn in TUNE_FAST_BURNS:
        for fast_short in TUNE_FAST_SHORTS:
            for fast_long in TUNE_FAST_LONGS:
                for slow_burn in TUNE_SLOW_BURNS:
                    for slow_short in TUNE_SLOW_SHORTS:
                        for slow_long in TUNE_SLOW_LONGS:
                            candidate_spec = _candidate_spec(
                                spec,
                                fast_burn,
                                fast_short,
                                fast_long,
                                slow_burn,
                                slow_short,
                                slow_long,
                            )
                            result = run_backtest(candidate_spec, series)
                            if result.missed_incidents:
                                continue
                            ranked.append(
                                TuneCandidate(
                                    fast_burn=fast_burn,
                                    fast_short=fast_short,
                                    fast_long=fast_long,
                                    slow_burn=slow_burn,
                                    slow_short=slow_short,
                                    slow_long=slow_long,
                                    page_alerts_count=result.page_alerts_count,
                                    total_paging_minutes=result.total_paging_minutes,
                                    missed_incidents=len(result.missed_incidents),
                                    mean_time_to_detect_minutes=result.mean_time_to_detect_minutes,
                                    ticket_alerts_count=result.ticket_alerts_count,
                                    total_ticket_minutes=result.total_ticket_minutes,
                                )
                            )
    ranked.sort(
        key=lambda item: (
            item.total_paging_minutes,
            item.mean_time_to_detect_minutes
            if item.mean_time_to_detect_minutes is not None
            else float("inf"),
            item.fast_burn,
            item.slow_burn,
            item.slow_short,
        )
    )
    return ranked[:max_candidates]
