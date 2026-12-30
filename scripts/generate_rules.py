#!/usr/bin/env python3
"""Generate Prometheus recording and multi-window burn-rate rules from SLO specs."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from slo_backtest.rules import check_rules, write_rules  # noqa: E402
from slo_backtest.spec import SpecError, load_slo_specs  # noqa: E402

DEFAULT_SPEC = ROOT / "slo" / "checkout-api.yaml"
DEFAULT_OUTPUT = ROOT / "prometheus" / "rules" / "slo-rules.yml"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate Prometheus SLO rules from SLO YAML specs"
    )
    parser.add_argument("--spec", type=Path, action="append", default=None)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument(
        "--check",
        action="store_true",
        help="Exit non-zero if the committed rules file differs from generated output",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    spec_paths = args.spec or [DEFAULT_SPEC]
    try:
        specs = load_slo_specs(spec_paths)
    except SpecError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    if args.check:
        if not args.output.exists():
            print(f"missing generated rules file: {args.output}", file=sys.stderr)
            return 1
        if not check_rules(specs, args.output):
            print(
                f"{args.output} is out of date. Run scripts/generate_rules.py.",
                file=sys.stderr,
            )
            return 1
        print(f"{args.output} matches generated output")
        return 0

    write_rules(specs, args.output)
    print(f"wrote {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
