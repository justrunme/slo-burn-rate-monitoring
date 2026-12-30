"""Parse lab, OpenSLO v1, and Sloth YAML into a list of SLOSpec values."""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import yaml

from slo_backtest.models import BurnTier, MetricQueries, SLOSpec

DURATION_RE = re.compile(r"^(\d+)(ms|s|m|h|d|w)$")

DEFAULT_RECORDING_WINDOWS = (
    "5m",
    "30m",
    "1h",
    "2h",
    "6h",
    "1d",
    "3d",
    "30d",
)

DEFAULT_BURN_TIERS = (
    {
        "name": "fast_burn_page",
        "burn_rate": 14.4,
        "short_window": "5m",
        "long_window": "1h",
        "severity": "page",
    },
    {
        "name": "medium_burn_page",
        "burn_rate": 6.0,
        "short_window": "30m",
        "long_window": "6h",
        "severity": "page",
    },
    {
        "name": "slow_burn_ticket",
        "burn_rate": 3.0,
        "short_window": "2h",
        "long_window": "1d",
        "severity": "ticket",
    },
    {
        "name": "chronic_burn_ticket",
        "burn_rate": 1.0,
        "short_window": "6h",
        "long_window": "3d",
        "severity": "ticket",
    },
)


class SpecError(ValueError):
    """Raised when an SLO document cannot be parsed."""


def parse_duration(value: str | float) -> int:
    if isinstance(value, (int, float)):
        seconds = int(value)
        if seconds <= 0:
            raise SpecError(f"duration must be positive: {value}")
        return seconds
    text = str(value).strip()
    match = DURATION_RE.match(text)
    if not match:
        raise SpecError(f"invalid duration: {value}")
    amount = int(match.group(1))
    unit = match.group(2)
    scale = {
        "ms": 0.001,
        "s": 1,
        "m": 60,
        "h": 3600,
        "d": 86400,
        "w": 604800,
    }[unit]
    seconds = int(amount * scale)
    if seconds <= 0:
        raise SpecError(f"duration must be positive: {value}")
    return seconds


def duration_to_days(value: str | float) -> float:
    return parse_duration(value) / 86400.0


def window_label(days: float) -> str:
    if days == int(days):
        return f"{int(days)}d"
    hours = days * 24.0
    if hours == int(hours):
        return f"{int(hours)}h"
    return f"{round(days * 86400.0)}s"


def _as_objective(value: Any) -> float:
    try:
        objective = float(value)
    except (TypeError, ValueError) as exc:
        raise SpecError(f"invalid objective: {value}") from exc
    if objective > 1.0:
        objective = objective / 100.0
    objective = round(objective, 12)
    if not 0.0 < objective < 1.0:
        raise SpecError(f"objective must be between 0 and 1: {value}")
    return objective


def _tier_from_mapping(raw: dict[str, Any], index: int) -> BurnTier:
    try:
        name = str(raw.get("name") or f"tier_{index + 1}")
        burn_rate = float(raw["burn_rate"] if "burn_rate" in raw else raw["burnRate"])
        short_window = str(
            raw.get("short_window") or raw.get("shortWindow") or raw.get("lookbackWindow")
        )
        long_window = str(raw.get("long_window") or raw.get("longWindow") or short_window)
        severity = str(raw.get("severity") or "page")
    except (KeyError, TypeError, ValueError) as exc:
        raise SpecError(f"invalid burn-rate tier: {raw}") from exc
    if burn_rate <= 0:
        raise SpecError(f"burn_rate must be positive: {burn_rate}")
    if severity not in {"page", "ticket"}:
        raise SpecError(f"unsupported severity: {severity}")
    return BurnTier(
        name=name,
        burn_rate=burn_rate,
        short_window=short_window,
        long_window=long_window,
        short_window_seconds=parse_duration(short_window),
        long_window_seconds=parse_duration(long_window),
        severity=severity,
    )


def default_tiers() -> list[BurnTier]:
    return [_tier_from_mapping(dict(item), index) for index, item in enumerate(DEFAULT_BURN_TIERS)]


def _selector_text(selector: dict[str, Any] | None) -> str:
    if not selector:
        return ""
    return ",".join(f'{key}="{value}"' for key, value in selector.items())


def _lab_queries(availability: dict[str, Any], service: str) -> MetricQueries:
    sli = availability.get("sli") or {}
    total_metric = sli.get("total_metric") or "http_requests_total"
    error_metric = sli.get("error_metric") or total_metric
    selector = dict(sli.get("selector") or {})
    if "service" not in selector:
        selector["service"] = service
    selector_text = _selector_text(selector)
    error_matcher = sli.get("error_matcher") or 'code=~"5.."'
    total_labels = selector_text
    error_labels = f"{selector_text},{error_matcher}" if selector_text else error_matcher
    return MetricQueries(
        total_query=f"sum(rate({total_metric}{{{total_labels}}}[{{window}}]))",
        error_query=f"sum(rate({error_metric}{{{error_labels}}}[{{window}}]))",
    )


def _mapping_tiers(raw_tiers: Any) -> list[BurnTier] | None:
    if not raw_tiers:
        return None
    if not isinstance(raw_tiers, list):
        raise SpecError("burn-rate tiers must be a list")
    return [_tier_from_mapping(item, index) for index, item in enumerate(raw_tiers)]


def _unique_windows(windows: Sequence[str], extra: Sequence[str] = ()) -> tuple[str, ...]:
    ordered: list[str] = []
    seen: set[str] = set()
    for window in list(windows) + list(extra):
        text = str(window).strip()
        if not text or text in seen:
            continue
        parse_duration(text)
        seen.add(text)
        ordered.append(text)
    return tuple(ordered)


def _recording_windows_for(
    document: dict[str, Any] | None,
    tiers: list[BurnTier],
    slo_window: str,
) -> tuple[str, ...]:
    raw: list[str] = []
    if document:
        recording = document.get("recording")
        if isinstance(recording, dict):
            listed = recording.get("error_ratio_windows")
            if isinstance(listed, list):
                raw = [str(item) for item in listed]
    base = raw or list(DEFAULT_RECORDING_WINDOWS)
    extra = [slo_window]
    for tier in tiers:
        extra.append(tier.short_window)
        extra.append(tier.long_window)
    return _unique_windows(base, extra)


def _load_lab_spec(document: dict[str, Any]) -> SLOSpec:
    service = str(document.get("service") or "").strip()
    if not service:
        raise SpecError("lab SLO spec is missing service")
    availability = document.get("availability")
    if not isinstance(availability, dict):
        raise SpecError("lab SLO spec is missing availability")
    name = str(availability.get("name") or "availability")
    objective = _as_objective(availability.get("objective"))
    window = str(availability.get("window") or "30d")
    tiers = _mapping_tiers(document.get("burn_rate_tiers")) or default_tiers()
    return SLOSpec(
        name=name,
        service=service,
        objective=objective,
        window_days=duration_to_days(window),
        tiers=tiers,
        queries=_lab_queries(availability, service),
        source_format="lab",
        recording_windows=_recording_windows_for(document, tiers, window),
    )


def _openslo_window(time_window: Any) -> str:
    if isinstance(time_window, list) and time_window:
        first = time_window[0]
        if isinstance(first, dict):
            duration = first.get("duration")
            if duration:
                return str(duration)
        if isinstance(first, str):
            return first
    if isinstance(time_window, dict) and time_window.get("duration"):
        return str(time_window["duration"])
    if isinstance(time_window, str):
        return time_window
    raise SpecError("OpenSLO spec is missing timeWindow duration")


def _metric_query(node: Any) -> str | None:
    if not isinstance(node, dict):
        return None
    source = node.get("metricSource") or node
    spec = source.get("spec") if isinstance(source, dict) else None
    if isinstance(spec, dict) and spec.get("query"):
        return str(spec["query"])
    if isinstance(node, dict) and node.get("query"):
        return str(node["query"])
    return None


def _openslo_queries(indicator: Any, service: str) -> MetricQueries:
    fallback_total = f'sum(rate(http_requests_total{{service="{service}"}}[{{window}}]))'
    fallback_error = (
        f'sum(rate(http_requests_total{{service="{service}",code=~"5.."}}[{{window}}]))'
    )
    if not isinstance(indicator, dict):
        return MetricQueries(total_query=fallback_total, error_query=fallback_error)

    spec = indicator.get("spec") if isinstance(indicator.get("spec"), dict) else indicator
    ratio = spec.get("ratioMetric") if isinstance(spec, dict) else None
    if isinstance(ratio, dict):
        total_query = _metric_query(ratio.get("total")) or fallback_total
        error_query = _metric_query(ratio.get("bad") or ratio.get("error"))
        good_query = _metric_query(ratio.get("good"))
        if error_query:
            return MetricQueries(total_query=total_query, error_query=error_query)
        if good_query:
            return MetricQueries(total_query=total_query, good_query=good_query)
        return MetricQueries(total_query=total_query, error_query=fallback_error)

    raw = spec.get("raw") or spec.get("rawMetric") if isinstance(spec, dict) else None
    if isinstance(raw, dict):
        query = _metric_query(raw.get("metricSource") or raw)
        if query:
            return MetricQueries(total_query=fallback_total, error_query=query)

    return MetricQueries(total_query=fallback_total, error_query=fallback_error)


def _tiers_from_alert_policy(document: dict[str, Any]) -> list[BurnTier] | None:
    raw_spec = document.get("spec")
    spec: dict[str, Any] = raw_spec if isinstance(raw_spec, dict) else document
    for key in ("burn_rate_tiers", "burnRateTiers", "tiers"):
        tiers = _mapping_tiers(spec.get(key) or document.get(key))
        if tiers:
            return tiers
    conditions = spec.get("conditions")
    if not isinstance(conditions, list):
        return None
    collected: list[BurnTier] = []
    for index, condition in enumerate(conditions):
        if not isinstance(condition, dict):
            continue
        kind = str(condition.get("kind") or "")
        raw_body = condition.get("spec")
        body: dict[str, Any] = raw_body if isinstance(raw_body, dict) else condition
        if kind.lower() not in {"burnrate", "burn_rate", ""}:
            continue
        if "threshold" not in body and "burn_rate" not in body and "burnRate" not in body:
            continue
        short_window = (
            body.get("shortWindow")
            or body.get("short_window")
            or body.get("lookbackWindow")
            or "5m"
        )
        long_window = body.get("longWindow") or body.get("long_window") or short_window
        severity = body.get("severity") or condition.get("severity") or "page"
        collected.append(
            _tier_from_mapping(
                {
                    "name": body.get("name") or condition.get("name") or f"burn_rate_{index + 1}",
                    "burn_rate": body.get("burn_rate")
                    or body.get("burnRate")
                    or body.get("threshold"),
                    "short_window": short_window,
                    "long_window": long_window,
                    "severity": severity,
                },
                index,
            )
        )
    return collected or None


def _load_openslo_spec(
    document: dict[str, Any], extra_documents: list[dict[str, Any]]
) -> SLOSpec:
    raw_metadata = document.get("metadata")
    metadata: dict[str, Any] = raw_metadata if isinstance(raw_metadata, dict) else {}
    spec = document.get("spec")
    if not isinstance(spec, dict):
        raise SpecError("OpenSLO document is missing spec")
    objectives = spec.get("objectives")
    if not isinstance(objectives, list) or not objectives:
        raise SpecError("OpenSLO spec is missing objectives")
    first_objective = objectives[0]
    if not isinstance(first_objective, dict) or "target" not in first_objective:
        raise SpecError("OpenSLO objectives[0] is missing target")

    service = str(spec.get("service") or metadata.get("name") or "").strip()
    if not service:
        raise SpecError("OpenSLO spec is missing service")
    name = str(metadata.get("name") or spec.get("displayName") or "availability")
    objective = _as_objective(first_objective["target"])
    window = _openslo_window(spec.get("timeWindow"))

    tiers = _mapping_tiers(spec.get("burn_rate_tiers") or spec.get("burnRateTiers"))
    if tiers is None and isinstance(spec.get("alertPolicy"), dict):
        tiers = _tiers_from_alert_policy(spec["alertPolicy"])
    if tiers is None:
        for extra in extra_documents:
            kind = str(extra.get("kind") or "")
            if kind.lower() == "alertpolicy":
                tiers = _tiers_from_alert_policy(extra)
                if tiers:
                    break
    if not tiers:
        tiers = default_tiers()

    return SLOSpec(
        name=name,
        service=service,
        objective=objective,
        window_days=duration_to_days(window),
        tiers=tiers,
        queries=_openslo_queries(spec.get("indicator"), service),
        source_format="openslo",
        recording_windows=_recording_windows_for(spec, tiers, window),
    )


def _sloth_queries(sli: Any, service: str) -> MetricQueries:
    fallback_total = f'sum(rate(http_requests_total{{service="{service}"}}[{{{{.window}}}}]))'
    fallback_error = (
        f'sum(rate(http_requests_total{{service="{service}",code=~"5.."}}[{{{{.window}}}}]))'
    )
    if not isinstance(sli, dict):
        return MetricQueries(total_query=fallback_total, error_query=fallback_error)
    events = sli.get("events")
    if isinstance(events, dict):
        total_query = str(events.get("total_query") or fallback_total)
        error_query = events.get("error_query")
        good_query = events.get("good_query")
        if error_query:
            return MetricQueries(total_query=total_query, error_query=str(error_query))
        if good_query:
            return MetricQueries(total_query=total_query, good_query=str(good_query))
        return MetricQueries(total_query=total_query, error_query=fallback_error)
    raw = sli.get("raw")
    if isinstance(raw, dict) and raw.get("error_ratio_query"):
        return MetricQueries(
            total_query=fallback_total,
            error_query=str(raw["error_ratio_query"]),
        )
    return MetricQueries(total_query=fallback_total, error_query=fallback_error)


def _load_sloth_specs(document: dict[str, Any]) -> list[SLOSpec]:
    service = str(document.get("service") or "").strip()
    if not service:
        raise SpecError("Sloth spec is missing service")
    slos = document.get("slos")
    if not isinstance(slos, list) or not slos:
        raise SpecError("Sloth spec is missing slos")
    specs: list[SLOSpec] = []
    for index, raw in enumerate(slos):
        if not isinstance(raw, dict):
            raise SpecError(f"Sloth slos[{index}] must be a mapping")
        name = str(raw.get("name") or f"slo_{index + 1}")
        objective = _as_objective(raw.get("objective"))
        window = "30d"
        labels = raw.get("labels")
        if isinstance(raw.get("duration"), str):
            window = str(raw["duration"])
        elif isinstance(labels, dict) and labels.get("window"):
            window = str(labels["window"])
        tiers = _mapping_tiers(raw.get("burn_rate_tiers") or raw.get("alerting_tiers"))
        if not tiers:
            tiers = default_tiers()
        specs.append(
            SLOSpec(
                name=name,
                service=service,
                objective=objective,
                window_days=duration_to_days(window),
                tiers=tiers,
                queries=_sloth_queries(raw.get("sli"), service),
                source_format="sloth",
                recording_windows=_recording_windows_for(raw, tiers, window),
            )
        )
    return specs


def _is_openslo(document: dict[str, Any]) -> bool:
    api_version = str(document.get("apiVersion") or "")
    kind = str(document.get("kind") or "")
    return api_version.startswith("openslo/") or kind == "SLO"


def _is_sloth(document: dict[str, Any]) -> bool:
    version = str(document.get("version") or "")
    return version.startswith("prometheus/") or (
        "slos" in document and "service" in document and "availability" not in document
    )


def _is_lab(document: dict[str, Any]) -> bool:
    return "availability" in document or "burn_rate_tiers" in document


def _read_documents(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        raise SpecError(f"SLO spec not found: {path}")
    try:
        documents = [
            item
            for item in yaml.safe_load_all(path.read_text(encoding="utf-8"))
            if item is not None
        ]
    except yaml.YAMLError as exc:
        raise SpecError(f"invalid YAML in {path}: {exc}") from exc
    if not documents:
        raise SpecError(f"empty SLO spec: {path}")
    mappings = [item for item in documents if isinstance(item, dict)]
    if not mappings:
        raise SpecError(f"SLO spec must be a YAML mapping: {path}")
    return mappings


def _specs_from_documents(documents: list[dict[str, Any]], path: Path) -> list[SLOSpec]:
    specs: list[SLOSpec] = []
    for document in documents:
        kind = str(document.get("kind") or "")
        if _is_sloth(document):
            specs.extend(_load_sloth_specs(document))
            continue
        if _is_openslo(document) and kind in {"", "SLO"}:
            extras = [item for item in documents if item is not document]
            specs.append(_load_openslo_spec(document, extras))
            continue
        if _is_lab(document):
            specs.append(_load_lab_spec(document))
            continue
        if kind.lower() == "alertpolicy":
            continue
        if specs:
            continue
        raise SpecError(f"unrecognized SLO spec format: {path}")
    if not specs:
        raise SpecError(f"unrecognized SLO spec format: {path}")
    return specs


def load_slo_specs(paths: str | Path | Sequence[str | Path]) -> list[SLOSpec]:
    if isinstance(paths, (str, Path)):
        path_list: list[str | Path] = [paths]
    else:
        path_list = list(paths)
    if not path_list:
        raise SpecError("at least one --spec path is required")
    specs: list[SLOSpec] = []
    for item in path_list:
        path = Path(item)
        specs.extend(_specs_from_documents(_read_documents(path), path))
    if not specs:
        raise SpecError("no SLO specifications were loaded")
    return specs


def load_slo_spec(path: str | Path) -> SLOSpec:
    specs = load_slo_specs(path)
    return specs[0]
