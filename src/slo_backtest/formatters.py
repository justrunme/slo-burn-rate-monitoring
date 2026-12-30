"""Render backtest summaries as table, JSON, or Markdown."""

from __future__ import annotations

import json

from slo_backtest.engine import BacktestSummary, CompareResult, isoformat


def _fmt_number(value: float | int | None, digits: int = 2) -> str:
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


def format_summary_table(summary: BacktestSummary) -> str:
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


def format_summary_json(summary: BacktestSummary) -> str:
    return json.dumps(summary.to_dict(), indent=2, sort_keys=True) + "\n"


def format_compare_json(result: CompareResult) -> str:
    return json.dumps(result.to_dict(), indent=2, sort_keys=True) + "\n"


def _md_table(headers: list[str], rows: list[list[str]]) -> str:
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def format_summary_markdown(summary: BacktestSummary) -> str:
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


def format_result(result: BacktestSummary | CompareResult, output_format: str) -> str:
    if output_format not in {"table", "json", "markdown"}:
        raise ValueError(f"unsupported format: {output_format}")
    if isinstance(result, CompareResult):
        if output_format == "table":
            return format_compare_table(result)
        if output_format == "json":
            return format_compare_json(result)
        return format_compare_markdown(result)
    if output_format == "table":
        return format_summary_table(result)
    if output_format == "json":
        return format_summary_json(result)
    return format_summary_markdown(result)


