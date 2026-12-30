"""Load lab SLO YAML and OpenSLO v1 documents into a normalized SLOSpec."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

DURATION_RE = re.compile(r"^(\d+)(ms|s|m|h|d|w)$")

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


def parse_duration(value: str | int | float) -> int:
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


def duration_to_days(value: str | int | float) -> float:
    return parse_duration(value) / 86400.0


def _as_objective(value: Any) -> float:
    try:
        objective = float(value)
    except (TypeError, ValueError) as exc:
        raise SpecError(f"invalid objective: {value}") from exc
    if objective > 1.0:
        objective = objective / 100.0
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


def _load_lab_spec(document: dict[str, Any]) -> SLOSpec:
    service = str(document.get("service") or "").strip()
    if not service:
        raise SpecError("lab SLO spec is missing service")
    availability = document.get("availability")
    if not isinstance(availability, dict):
        raise SpecError("lab SLO spec is missing availability")
    name = str(availability.get("name") or "availability")
    objective = _as_objective(availability.get("objective"))
    window = availability.get("window") or "30d"
    tiers = _mapping_tiers(document.get("burn_rate_tiers")) or default_tiers()
    return SLOSpec(
        name=name,
        service=service,
        objective=objective,
        window_days=duration_to_days(window),
        tiers=tiers,
        queries=_lab_queries(availability, service),
        source_format="lab",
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
    spec = document.get("spec") if isinstance(document.get("spec"), dict) else document
    if not isinstance(spec, dict):
        return None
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
        body = condition.get("spec") if isinstance(condition.get("spec"), dict) else condition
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
    metadata = document.get("metadata") if isinstance(document.get("metadata"), dict) else {}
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
    )


def load_slo_spec(path: str | Path) -> SLOSpec:
    spec_path = Path(path)
    if not spec_path.is_file():
        raise SpecError(f"SLO spec not found: {spec_path}")
    try:
        documents = [
            item
            for item in yaml.safe_load_all(spec_path.read_text(encoding="utf-8"))
            if item is not None
        ]
    except yaml.YAMLError as exc:
        raise SpecError(f"invalid YAML in {spec_path}: {exc}") from exc
    if not documents:
        raise SpecError(f"empty SLO spec: {spec_path}")
    mappings = [item for item in documents if isinstance(item, dict)]
    if not mappings:
        raise SpecError(f"SLO spec must be a YAML mapping: {spec_path}")

    primary = mappings[0]
    api_version = str(primary.get("apiVersion") or "")
    kind = str(primary.get("kind") or "")
    if api_version.startswith("openslo/") or kind == "SLO":
        extras = mappings[1:]
        return _load_openslo_spec(primary, extras)
    if "availability" in primary or "burn_rate_tiers" in primary:
        return _load_lab_spec(primary)
    raise SpecError(f"unrecognized SLO spec format: {spec_path}")
