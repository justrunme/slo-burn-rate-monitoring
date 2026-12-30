"""Command-line interface for the SLO alert backtester."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from slo_backtest.engine import (
    compare_backtests,
    run_backtest,
    run_multi_backtest,
    suggest_thresholds,
)
from slo_backtest.formatters import format_result
from slo_backtest.loader import (
    LoadError,
    TimeSeries,
    attach_incidents,
    generate_openmetrics_30d,
    load_fixture,
    load_incidents,
    load_prometheus,
)
from slo_backtest.models import SLOSpec
from slo_backtest.rules import check_rules, write_rules
from slo_backtest.spec import SpecError, load_slo_specs

SUBCOMMANDS = {"backtest", "tune", "generate-rules", "gen-openmetrics"}


def _add_source_args(parser: argparse.ArgumentParser, required: bool) -> None:
    source = parser.add_mutually_exclusive_group(required=required)
    source.add_argument("--fixture", help="Path to a recorded JSON fixture")
    source.add_argument(
        "--prometheus-url",
        help="Prometheus base URL, for example http://127.0.0.1:9090",
    )
    parser.add_argument("--window", default="30d", help="Lookback window for Prometheus queries")
    parser.add_argument("--step", default="60s", help="Query step for Prometheus range queries")
    parser.add_argument(
        "--incidents",
        help="Optional JSON file with labeled incidents for Prometheus or fixture runs",
    )


def _add_format_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--format",
        dest="output_format",
        choices=("table", "json", "markdown"),
        default="table",
        help="Output format",
    )
    parser.add_argument("--output", help="Optional file path for the rendered report")


def parse_backtest_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="slo-backtest",
        description=(
            "Replay multi-window multi-burn-rate SLO alerts against a recorded "
            "fixture or a live Prometheus server."
        ),
    )
    parser.add_argument(
        "--spec",
        action="append",
        required=True,
        help="Path to a lab, OpenSLO, or Sloth YAML spec. Repeat for multi-SLO runs.",
    )
    _add_source_args(parser, required=True)
    parser.add_argument("--compare", help="Optional second spec YAML to compare against --spec")
    _add_format_args(parser)
    return parser.parse_args(argv)


def parse_tune_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="slo-backtest tune",
        description="Search burn-rate thresholds that keep labeled incidents detected.",
    )
    parser.add_argument(
        "--spec",
        action="append",
        required=True,
        help="Path to a lab, OpenSLO, or Sloth YAML spec",
    )
    _add_source_args(parser, required=True)
    parser.add_argument(
        "--max-candidates",
        type=int,
        default=5,
        help="Maximum number of ranked candidates to return",
    )
    _add_format_args(parser)
    return parser.parse_args(argv)


def parse_generate_rules_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="slo-backtest generate-rules",
        description="Generate Prometheus recording and alerting rules from SLO specs.",
    )
    parser.add_argument(
        "--spec",
        action="append",
        required=True,
        help="Path to a lab, OpenSLO, or Sloth YAML spec. Repeat for multi-SLO rules.",
    )
    parser.add_argument("--output", required=True, help="Destination Prometheus rules YAML")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Exit non-zero if the output file differs from generated rules",
    )
    return parser.parse_args(argv)


def parse_gen_openmetrics_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="slo-backtest gen-openmetrics",
        description="Write a 30-day OpenMetrics file and matching incidents JSON.",
    )
    parser.add_argument("--output", required=True, help="OpenMetrics output path")
    parser.add_argument("--incidents-out", required=True, help="Incidents JSON output path")
    parser.add_argument("--days", type=int, default=30, help="Series length in days")
    parser.add_argument("--service", default="checkout-api", help="Service label")
    parser.add_argument("--step-seconds", type=int, default=300, help="Sample step in seconds")
    return parser.parse_args(argv)


def _load_series(args: argparse.Namespace, spec: SLOSpec) -> TimeSeries:
    incidents = load_incidents(args.incidents) if args.incidents else None
    if args.fixture:
        series = load_fixture(args.fixture)
        if incidents is not None:
            return attach_incidents(series, incidents)
        return series
    return load_prometheus(
        args.prometheus_url,
        spec,
        window=args.window,
        step=args.step,
        incidents=incidents,
    )


def _write_output(rendered: str, output: str | None) -> None:
    sys.stdout.write(rendered)
    if output:
        output_path = Path(output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(rendered, encoding="utf-8")


def _run_backtest(args: argparse.Namespace) -> int:
    specs = load_slo_specs(args.spec)
    series_map: dict[str, TimeSeries] = {}
    for spec in specs:
        series = _load_series(args, spec)
        series_map[spec.key()] = series
        series_map[spec.name] = series

    if args.compare:
        baseline = run_backtest(specs[0], series_map[specs[0].key()])
        candidate_spec = load_slo_specs(args.compare)[0]
        candidate_series = _load_series(args, candidate_spec)
        candidate = run_backtest(candidate_spec, candidate_series)
        result = compare_backtests(baseline, candidate)
        rendered = format_result(result, args.output_format)
    elif len(specs) == 1:
        rendered = format_result(
            run_backtest(specs[0], series_map[specs[0].key()]),
            args.output_format,
        )
    else:
        rendered = format_result(run_multi_backtest(specs, series_map), args.output_format)
    _write_output(rendered, args.output)
    return 0


def _run_tune(args: argparse.Namespace) -> int:
    specs = load_slo_specs(args.spec)
    spec = specs[0]
    series = _load_series(args, spec)
    if not series.incidents:
        raise LoadError("tune requires labeled incidents from --fixture or --incidents")
    candidates = suggest_thresholds(spec, series, max_candidates=args.max_candidates)
    _write_output(format_result(candidates, args.output_format), args.output)
    return 0


def _run_generate_rules(args: argparse.Namespace) -> int:
    specs = load_slo_specs(args.spec)
    output_path = Path(args.output)
    if args.check:
        if not output_path.exists():
            print(f"missing generated rules file: {output_path}", file=sys.stderr)
            return 1
        if not check_rules(specs, output_path):
            print(
                f"{output_path} is out of date. Run slo-backtest generate-rules.",
                file=sys.stderr,
            )
            return 1
        print(f"{output_path} matches generated output")
        return 0
    write_rules(specs, output_path)
    print(f"wrote {output_path}")
    return 0


def _run_gen_openmetrics(args: argparse.Namespace) -> int:
    generate_openmetrics_30d(
        args.output,
        args.incidents_out,
        service=args.service,
        days=args.days,
        step_seconds=args.step_seconds,
    )
    print(f"wrote {args.output}")
    print(f"wrote {args.incidents_out}")
    return 0


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    try:
        if raw and raw[0] in SUBCOMMANDS:
            command = raw[0]
            rest = raw[1:]
            if command == "backtest":
                return _run_backtest(parse_backtest_args(rest))
            if command == "tune":
                return _run_tune(parse_tune_args(rest))
            if command == "generate-rules":
                return _run_generate_rules(parse_generate_rules_args(rest))
            return _run_gen_openmetrics(parse_gen_openmetrics_args(rest))
        return _run_backtest(parse_backtest_args(raw))
    except (SpecError, LoadError, ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
