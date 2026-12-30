"""Render backtest, compare, multi-SLO, and tune results as table, JSON, or Markdown."""

from __future__ import annotations

import json
from collections.abc import Sequence

from slo_backtest.models import (
    BacktestResult,
    CompareResult,
    MultiBacktestResult,
    TuneCandidate,
    isoformat,
)

Formattable = BacktestResult | CompareResult | MultiBacktestResult | Sequence[TuneCandidate]


def _fmt_number(value: float | None, digits: int = 2) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    number = float(value)
    if number.is_integer():
        return str(int(number))
    return f"{number:.{digits}f}"


def _table(headers: list[str], rows: list[list[str]]) -> str:
    widths = [len(header) for header in headers]
    for row in rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))
    lines = [
        "  ".join(header.ljust(widths[index]) for index, header in enumerate(headers)),
        "  ".join("-" * widths[index] for index in range(len(headers))),
    ]
    for row in rows:
        lines.append("  ".join(cell.ljust(widths[index]) for index, cell in enumerate(row)))
    return "\n".join(lines)


def _md_table(headers: list[str], rows: list[list[str]]) -> str:
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def format_summary_table(summary: BacktestResult) -> str:
    lines = [
        f"SLO backtest: {summary.service} {summary.spec_name}",
        f"objective: {summary.objective * 100:.3f}%",
        "",
        _table(
            ["metric", "value"],
            [
                ["page_alerts_count", str(summary.page_alerts_count)],
                ["ticket_alerts_count", str(summary.ticket_alerts_count)],
                ["total_paging_minutes", _fmt_number(summary.total_paging_minutes)],
                ["total_ticket_minutes", _fmt_number(summary.total_ticket_minutes)],
                [
                    "error_budget_consumed_pct",
                    _fmt_number(summary.error_budget_consumed_pct),
                ],
                [
                    "mean_time_to_detect_minutes",
                    _fmt_number(summary.mean_time_to_detect_minutes),
                ],
                ["missed_incidents", str(len(summary.missed_incidents))],
            ],
        ),
        "",
        "Alert episodes",
    ]
    if summary.episodes:
        lines.append(
            _table(
                ["tier", "severity", "start", "end", "minutes", "peak_burn"],
                [
                    [
                        episode.tier,
                        episode.severity,
                        isoformat(episode.start_ts),
                        isoformat(episode.end_ts),
                        _fmt_number(episode.duration_minutes),
                        _fmt_number(episode.peak_burn_rate, 2),
                    ]
                    for episode in summary.episodes
                ],
            )
        )
    else:
        lines.append("none")
    lines.extend(["", "Missed incidents"])
    if summary.missed_incidents:
        lines.append(
            _table(
                ["id", "name", "start", "end", "min_severity"],
                [
                    [
                        incident.id,
                        incident.name,
                        isoformat(incident.start_ts),
                        isoformat(incident.end_ts),
                        incident.min_severity,
                    ]
                    for incident in summary.missed_incidents
                ],
            )
        )
    else:
        lines.append("none")
    return "\n".join(lines) + "\n"


def format_compare_table(result: CompareResult) -> str:
    lines = [
        (
            f"SLO backtest compare: {result.baseline.service} "
            f"{result.baseline.spec_name} vs {result.candidate.spec_name}"
        ),
        "",
        _table(
            ["metric", "baseline", "candidate", "delta"],
            [
                [
                    "page_alerts_count",
                    str(result.baseline.page_alerts_count),
                    str(result.candidate.page_alerts_count),
                    str(result.page_alerts_delta),
                ],
                [
                    "total_paging_minutes",
                    _fmt_number(result.baseline.total_paging_minutes),
                    _fmt_number(result.candidate.total_paging_minutes),
                    _fmt_number(result.paging_minutes_delta),
                ],
                [
                    "ticket_alerts_count",
                    str(result.baseline.ticket_alerts_count),
                    str(result.candidate.ticket_alerts_count),
                    str(result.ticket_alerts_delta),
                ],
                [
                    "total_ticket_minutes",
                    _fmt_number(result.baseline.total_ticket_minutes),
                    _fmt_number(result.candidate.total_ticket_minutes),
                    _fmt_number(result.ticket_minutes_delta),
                ],
                [
                    "missed_incidents",
                    str(len(result.baseline.missed_incidents)),
                    str(len(result.candidate.missed_incidents)),
                    str(result.missed_incidents_delta),
                ],
                [
                    "mean_time_to_detect_minutes",
                    _fmt_number(result.baseline.mean_time_to_detect_minutes),
                    _fmt_number(result.candidate.mean_time_to_detect_minutes),
                    _fmt_number(result.mttd_delta_minutes),
                ],
            ],
        ),
        "",
        "Baseline",
        format_summary_table(result.baseline).rstrip(),
        "",
        "Candidate",
        format_summary_table(result.candidate).rstrip(),
    ]
    return "\n".join(lines) + "\n"


def format_multi_table(result: MultiBacktestResult) -> str:
    lines = [
        f"SLO multi backtest: {len(result.results)} specifications",
        "",
        _table(
            ["service", "slo", "pages", "tickets", "paging_min", "missed", "mttd"],
            [
                [
                    item.service,
                    item.spec_name,
                    str(item.page_alerts_count),
                    str(item.ticket_alerts_count),
                    _fmt_number(item.total_paging_minutes),
                    str(len(item.missed_incidents)),
                    _fmt_number(item.mean_time_to_detect_minutes),
                ]
                for item in result.results
            ],
        ),
    ]
    for item in result.results:
        lines.extend(["", format_summary_table(item).rstrip()])
    return "\n".join(lines) + "\n"


def format_tune_table(candidates: Sequence[TuneCandidate]) -> str:
    lines = [
        "SLO threshold tune",
        f"candidates: {len(candidates)}",
        "",
    ]
    if not candidates:
        lines.append("none")
        return "\n".join(lines) + "\n"
    lines.append(
        _table(
            [
                "rank",
                "fast_burn",
                "fast_short",
                "fast_long",
                "slow_burn",
                "slow_short",
                "slow_long",
                "pages",
                "paging_min",
                "missed",
                "mttd",
            ],
            [
                [
                    str(index),
                    _fmt_number(item.fast_burn),
                    item.fast_short,
                    item.fast_long,
                    _fmt_number(item.slow_burn),
                    item.slow_short,
                    item.slow_long,
                    str(item.page_alerts_count),
                    _fmt_number(item.total_paging_minutes),
                    str(item.missed_incidents),
                    _fmt_number(item.mean_time_to_detect_minutes),
                ]
                for index, item in enumerate(candidates, start=1)
            ],
        )
    )
    return "\n".join(lines) + "\n"


def format_summary_json(summary: BacktestResult) -> str:
    return json.dumps(summary.to_dict(), indent=2, sort_keys=True) + "\n"


def format_compare_json(result: CompareResult) -> str:
    return json.dumps(result.to_dict(), indent=2, sort_keys=True) + "\n"


def format_multi_json(result: MultiBacktestResult) -> str:
    return json.dumps(result.to_dict(), indent=2, sort_keys=True) + "\n"


def format_tune_json(candidates: Sequence[TuneCandidate]) -> str:
    payload = {
        "candidates": [item.to_dict() for item in candidates],
        "count": len(candidates),
    }
    return json.dumps(payload, indent=2, sort_keys=True) + "\n"


def format_summary_markdown(summary: BacktestResult) -> str:
    lines = [
        f"# SLO backtest report: {summary.service} {summary.spec_name}",
        "",
        f"Objective: {summary.objective * 100:.3f}%",
        "",
        "## Summary",
        "",
        _md_table(
            ["Metric", "Value"],
            [
                ["page_alerts_count", str(summary.page_alerts_count)],
                ["ticket_alerts_count", str(summary.ticket_alerts_count)],
                ["total_paging_minutes", _fmt_number(summary.total_paging_minutes)],
                ["total_ticket_minutes", _fmt_number(summary.total_ticket_minutes)],
                [
                    "error_budget_consumed_pct",
                    _fmt_number(summary.error_budget_consumed_pct),
                ],
                [
                    "mean_time_to_detect_minutes",
                    _fmt_number(summary.mean_time_to_detect_minutes),
                ],
                ["missed_incidents", str(len(summary.missed_incidents))],
            ],
        ),
        "",
        "## Alert episodes",
        "",
    ]
    if summary.episodes:
        lines.append(
            _md_table(
                ["Tier", "Severity", "Start", "End", "Minutes", "Peak burn"],
                [
                    [
                        episode.tier,
                        episode.severity,
                        isoformat(episode.start_ts),
                        isoformat(episode.end_ts),
                        _fmt_number(episode.duration_minutes),
                        _fmt_number(episode.peak_burn_rate, 2),
                    ]
                    for episode in summary.episodes
                ],
            )
        )
    else:
        lines.append("No alert episodes.")
    lines.extend(["", "## Missed incidents", ""])
    if summary.missed_incidents:
        lines.append(
            _md_table(
                ["Id", "Name", "Start", "End", "Min severity"],
                [
                    [
                        incident.id,
                        incident.name,
                        isoformat(incident.start_ts),
                        isoformat(incident.end_ts),
                        incident.min_severity,
                    ]
                    for incident in summary.missed_incidents
                ],
            )
        )
    else:
        lines.append("No missed incidents.")
    return "\n".join(lines) + "\n"


def format_compare_markdown(result: CompareResult) -> str:
    lines = [
        (
            f"# SLO backtest compare: {result.baseline.service} "
            f"{result.baseline.spec_name} vs {result.candidate.spec_name}"
        ),
        "",
        "## Deltas",
        "",
        _md_table(
            ["Metric", "Baseline", "Candidate", "Delta"],
            [
                [
                    "page_alerts_count",
                    str(result.baseline.page_alerts_count),
                    str(result.candidate.page_alerts_count),
                    str(result.page_alerts_delta),
                ],
                [
                    "total_paging_minutes",
                    _fmt_number(result.baseline.total_paging_minutes),
                    _fmt_number(result.candidate.total_paging_minutes),
                    _fmt_number(result.paging_minutes_delta),
                ],
                [
                    "ticket_alerts_count",
                    str(result.baseline.ticket_alerts_count),
                    str(result.candidate.ticket_alerts_count),
                    str(result.ticket_alerts_delta),
                ],
                [
                    "total_ticket_minutes",
                    _fmt_number(result.baseline.total_ticket_minutes),
                    _fmt_number(result.candidate.total_ticket_minutes),
                    _fmt_number(result.ticket_minutes_delta),
                ],
                [
                    "missed_incidents",
                    str(len(result.baseline.missed_incidents)),
                    str(len(result.candidate.missed_incidents)),
                    str(result.missed_incidents_delta),
                ],
                [
                    "mean_time_to_detect_minutes",
                    _fmt_number(result.baseline.mean_time_to_detect_minutes),
                    _fmt_number(result.candidate.mean_time_to_detect_minutes),
                    _fmt_number(result.mttd_delta_minutes),
                ],
            ],
        ),
        "",
        "## Baseline",
        "",
        format_summary_markdown(result.baseline).rstrip(),
        "",
        "## Candidate",
        "",
        format_summary_markdown(result.candidate).rstrip(),
    ]
    return "\n".join(lines) + "\n"


def format_multi_markdown(result: MultiBacktestResult) -> str:
    lines = [
        f"# SLO multi backtest: {len(result.results)} specifications",
        "",
        _md_table(
            ["Service", "SLO", "Pages", "Tickets", "Paging min", "Missed", "MTTD"],
            [
                [
                    item.service,
                    item.spec_name,
                    str(item.page_alerts_count),
                    str(item.ticket_alerts_count),
                    _fmt_number(item.total_paging_minutes),
                    str(len(item.missed_incidents)),
                    _fmt_number(item.mean_time_to_detect_minutes),
                ]
                for item in result.results
            ],
        ),
    ]
    for item in result.results:
        lines.extend(["", format_summary_markdown(item).rstrip()])
    return "\n".join(lines) + "\n"


def format_tune_markdown(candidates: Sequence[TuneCandidate]) -> str:
    lines = [
        "# SLO threshold tune",
        "",
        f"Candidates: {len(candidates)}",
        "",
    ]
    if not candidates:
        lines.append("No candidate kept every labeled incident.")
        return "\n".join(lines) + "\n"
    lines.append(
        _md_table(
            [
                "Rank",
                "Fast burn",
                "Fast short",
                "Fast long",
                "Slow burn",
                "Slow short",
                "Slow long",
                "Pages",
                "Paging min",
                "Missed",
                "MTTD",
            ],
            [
                [
                    str(index),
                    _fmt_number(item.fast_burn),
                    item.fast_short,
                    item.fast_long,
                    _fmt_number(item.slow_burn),
                    item.slow_short,
                    item.slow_long,
                    str(item.page_alerts_count),
                    _fmt_number(item.total_paging_minutes),
                    str(item.missed_incidents),
                    _fmt_number(item.mean_time_to_detect_minutes),
                ]
                for index, item in enumerate(candidates, start=1)
            ],
        )
    )
    return "\n".join(lines) + "\n"


def format_result(result: Formattable, output_format: str) -> str:
    if output_format not in {"table", "json", "markdown"}:
        raise ValueError(f"unsupported format: {output_format}")
    if isinstance(result, CompareResult):
        if output_format == "table":
            return format_compare_table(result)
        if output_format == "json":
            return format_compare_json(result)
        return format_compare_markdown(result)
    if isinstance(result, MultiBacktestResult):
        if output_format == "table":
            return format_multi_table(result)
        if output_format == "json":
            return format_multi_json(result)
        return format_multi_markdown(result)
    if isinstance(result, BacktestResult):
        if output_format == "table":
            return format_summary_table(result)
        if output_format == "json":
            return format_summary_json(result)
        return format_summary_markdown(result)
    candidates = list(result)
    if output_format == "table":
        return format_tune_table(candidates)
    if output_format == "json":
        return format_tune_json(candidates)
    return format_tune_markdown(candidates)
