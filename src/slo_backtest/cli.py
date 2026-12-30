"""Command-line interface for the SLO alert backtester."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from slo_backtest.engine import compare_backtests, run_backtest
from slo_backtest.formatters import format_result
from slo_backtest.loader import LoadError, TimeSeries, load_fixture, load_prometheus
from slo_backtest.spec import SLOSpec, SpecError, load_slo_spec


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="slo-backtest",
        description=(
            "Replay multi-window multi-burn-rate SLO alerts against a recorded "
            "fixture or a live Prometheus server."
        ),
    )
    parser.add_argument("--spec", required=True, help="Path to a lab or OpenSLO YAML spec")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--fixture", help="Path to a recorded JSON fixture")
    source.add_argument("--prometheus-url", help="Prometheus base URL, for example http://127.0.0.1:9090")
    parser.add_argument("--window", default="30d", help="Lookback window for Prometheus queries")
    parser.add_argument("--step", default="60s", help="Query step for Prometheus range queries")
    parser.add_argument("--compare", help="Optional second spec YAML to compare against --spec")
    parser.add_argument(
        "--format",
        dest="output_format",
        choices=("table", "json", "markdown"),
        default="table",
        help="Output format",
    )
    parser.add_argument("--output", help="Optional file path for the rendered report")
    return parser.parse_args(argv)


def _load_series(args: argparse.Namespace, spec: SLOSpec) -> TimeSeries:
    if args.fixture:
        return load_fixture(args.fixture)
    return load_prometheus(args.prometheus_url, spec, window=args.window, step=args.step)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        spec = load_slo_spec(args.spec)
        series = _load_series(args, spec)
        baseline = run_backtest(spec, series)
        if args.compare:
            candidate_spec = load_slo_spec(args.compare)
            candidate = run_backtest(candidate_spec, series)
            result = compare_backtests(baseline, candidate)
        else:
            result = baseline
        rendered = format_result(result, args.output_format)
    except (SpecError, LoadError, ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1

    sys.stdout.write(rendered)
    if args.output:
        output_path = Path(args.output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(rendered, encoding="utf-8")
    return 0
