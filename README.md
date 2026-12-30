# SLO alert backtester and burn-rate monitoring

`slo-backtest` replays multi-window multi-burn-rate alerts against a recorded request series or a live Prometheus server. The same repository still contains the checkout API demo stack: Prometheus recording rules, Alertmanager routing, Grafana, and a controllable fault injector.

The availability objective in the lab spec is 99.9% over 30 days. The latency objective is 99% of requests under 0.3 seconds. Default burn-rate tiers follow the Google SRE Workbook windows: page on 14.4x over 5m and 1h, page on 6x over 30m and 6h, ticket on 3x over 2h and 1d, and ticket on 1x over 6h and 3d.

## Why

Burn-rate thresholds are easy to copy and hard to judge. A 14.4x page looks standard until a five-minute blip wakes the on-call, or a ten-hour 0.8% error rate never pages because someone raised the medium tier to 10x. Teams often pick numbers from a blog post and only learn the cost after a noisy week or a missed incident.

This tool runs the same dual-window rule the alerts use. You feed it history, count pages and tickets, measure detection delay, and compare a candidate spec against the current one before the change reaches production.

## Quickstart

Python 3.10 or newer is required.

```bash
python3 -m pip install -e .
slo-backtest --spec slo/checkout-api.yaml --fixture fixtures/checkout-30d.json
slo-backtest --spec slo/checkout-api.yaml --fixture fixtures/checkout-30d.json --compare slo/checkout-api-relaxed.yaml --format markdown
```

The fixture is a deterministic 7-day series at a 5-minute step. It contains a 20-minute 25% outage, a 10-hour 0.8% slow burn, and a 5-minute 12% flap.

## Example output

Command:

```bash
slo-backtest --spec slo/checkout-api.yaml --fixture fixtures/checkout-30d.json
```

Output:

```
SLO backtest: checkout-api availability
objective: 99.900%

metric                       value
---------------------------  ------
page_alerts_count            3
ticket_alerts_count          4
total_paging_minutes         395
total_ticket_minutes         1485
error_budget_consumed_pct    103.17
mean_time_to_detect_minutes  135
missed_incidents             0

Alert episodes
tier                 severity  start                 end                   minutes  peak_burn
-------------------  --------  --------------------  --------------------  -------  ---------
fast_burn_page       page      2026-01-02T10:00:00Z  2026-01-02T10:15:00Z  20       250.00
chronic_burn_ticket  ticket    2026-01-02T10:05:00Z  2026-01-02T16:10:00Z  370      13.89
medium_burn_page     page      2026-01-02T10:05:00Z  2026-01-02T10:40:00Z  40       166.67
slow_burn_ticket     ticket    2026-01-02T10:15:00Z  2026-01-02T12:10:00Z  120      41.67
chronic_burn_ticket  ticket    2026-01-04T02:45:00Z  2026-01-04T17:05:00Z  865      8.00
medium_burn_page     page      2026-01-04T06:30:00Z  2026-01-04T12:00:00Z  335      8.00
slow_burn_ticket     ticket    2026-01-04T11:00:00Z  2026-01-04T13:05:00Z  130      8.00

Missed incidents
none
```

The fast outage pages immediately on `fast_burn_page`. The slow burn pages later on `medium_burn_page`, which is why mean time to detect is 135 minutes. The flap does not open an episode. Comparing against `slo/checkout-api-relaxed.yaml` drops the slow-burn page and reports that incident as missed.

OpenSLO input uses the same engine:

```bash
slo-backtest --spec slo/checkout-openslo.yaml --fixture fixtures/checkout-30d.json --format json
```

Against a running Prometheus:

```bash
slo-backtest --spec slo/checkout-api.yaml --prometheus-url http://127.0.0.1:9090 --window 15m --step 5s --format table
```

## Architecture

```mermaid
flowchart LR
  labSpec[slo/checkout-api.yaml] --> loader[Spec loader]
  openslo[slo/checkout-openslo.yaml] --> loader
  relaxed[slo/checkout-api-relaxed.yaml] --> loader
  fixture[fixtures/checkout-30d.json] --> series[Series loader]
  promLive[Prometheus API] --> series
  loader --> engine[Backtest engine]
  series --> engine
  engine --> table[Table]
  engine --> jsonOut[JSON]
  engine --> markdown[Markdown]
  generator[Traffic and fault injection] --> api[checkout-api]
  api -->|GET /metrics| prom[Prometheus]
  labSpec --> gen[scripts/generate_rules.py]
  gen --> rules[prometheus/rules/slo-rules.yml]
  rules --> prom
  prom -->|alerts| am[Alertmanager]
  am -->|severity=page| page["webhook-sink /page"]
  am -->|severity=ticket| ticket["webhook-sink /ticket"]
  prom --> grafana[Grafana]
  prom --> promLive
```

The CLI loads either the lab YAML format or OpenSLO v1, normalizes burn-rate tiers, and walks every timestamp. A tier fires only when the short-window error ratio and the long-window error ratio both exceed `burn_rate * (1 - objective)`. Contiguous firing samples become alert episodes. Ground-truth incidents in the fixture are marked missed when no alert of the required severity overlaps them.

The Compose stack remains the live path. `checkout-api` exposes `/checkout`, `/metrics`, `/admin/fault`, and `/healthz`. Prometheus scrapes every 5 seconds, evaluates generated rules, and sends alerts to Alertmanager. Page alerts go to `/page`. Ticket alerts go to `/ticket`. A page for the same `service` and `slo` inhibits the matching ticket.

## CLI

| Flag | Meaning |
| --- | --- |
| `--spec` | Lab YAML or OpenSLO v1 file. Required. |
| `--fixture` | Recorded JSON series with `step_seconds` and `points`. |
| `--prometheus-url` | Prometheus base URL for `/api/v1/query_range`. |
| `--window` | Prometheus lookback. Default `30d`. |
| `--step` | Prometheus query step. Default `60s`. |
| `--compare` | Second spec. Prints deltas for pages, tickets, missed incidents, and detection delay. |
| `--format` | `table`, `json`, or `markdown`. Default `table`. |
| `--output` | Optional file path for the rendered report. |

`--fixture` and `--prometheus-url` are mutually exclusive. One of them is required.

## Live stack

Prerequisites for the demo:

- Docker Engine with Compose
- Python 3.10 or newer with `pip`
- `curl`
- Optional local `promtool` and `amtool`. The Makefile and CI can run those tools from the Prometheus and Alertmanager images.

Install the package and test dependencies:

```bash
python3 -m pip install -e .
python3 -m pip install -r requirements-dev.txt
```

Generate rules from the SLO spec, then run unit and rule checks:

```bash
make generate
make test
```

Start the stack:

```bash
make up
```

Open Grafana at http://localhost:3000. Anonymous viewer access is enabled. The admin account is `admin` / `admin`.

Drive a live fast-burn page:

```bash
make trigger-burn
```

Stop the stack:

```bash
make down
```

`make smoke` starts the stack and runs the burn trigger. `make backtest` runs the fixture compare report. `make install` installs the CLI.

## How to verify

`scripts/generate_rules.py --check` confirms `prometheus/rules/slo-rules.yml` matches the SLO spec.

`promtool test rules prometheus/tests/slo-rules-test.yml` covers five cases:

1. Healthy traffic with 0% errors fires no alerts.
2. A sustained 2% error rate for 1 hour fires `CheckoutApiFastBurnPage` with `severity=page`. On a 99.9% SLO that error rate is a 20x burn.
3. A sustained 0.8% error rate for 6 hours fires `CheckoutApiMediumBurnPage` with `severity=page`. That is an 8x burn.
4. A sustained 0.4% error rate for 24 hours fires `CheckoutApiSlowBurnTicket` with `severity=ticket`. That is a 4x burn.
5. A 3 minute error spike followed by recovery does not leave `CheckoutApiFastBurnPage` firing. The short window must still be above the threshold.

`pytest -v` covers spec parsing, synthetic series, fixture replay, compare deltas, output formats, CLI exit codes, and the original lab checks.

The live script `scripts/trigger-burn.sh` waits for the Compose services, sends healthy baseline traffic, sets a 20% error rate, and generates checkout traffic for about 70 seconds. It then checks Prometheus `/api/v1/alerts` and webhook-sink `/received`. CI then runs `slo-backtest` against that Prometheus with a 15 minute window and requires at least one page alert.

The live demo uses `evaluation_interval: 5s` and `scrape_interval: 5s`. The fast-burn alert looks at 5m and 1h windows. Prometheus `rate()` uses the samples present in each lookback window, so two or more scrapes that already show a 20% error rate can satisfy both windows. The alert has no pending `for` duration. A short run can therefore page without waiting a full hour.

Healthy baseline and the 20% fault are required. With a 20% error rate the burn is far above 14.4x on a 99.9% SLO.

## Layout

- `src/slo_backtest/` is the installable backtester.
- `slo/checkout-api.yaml` declares the lab SLO, SLI metrics, and burn-rate tiers.
- `slo/checkout-openslo.yaml` is the same availability SLO in OpenSLO v1.
- `slo/checkout-api-relaxed.yaml` raises burn-rate thresholds for compare runs.
- `fixtures/checkout-30d.json` is the 7-day recorded series used by the CLI and tests.
- `scripts/generate_rules.py` writes recording rules for error ratios over 5m, 30m, 1h, 2h, 6h, 1d, 3d, and 30d, a remaining error-budget ratio, and the four burn-rate alerts.
- `prometheus/tests/slo-rules-test.yml` holds the promtool cases.
- `app/server.py` is a Python standard library HTTP server.
- `webhook-sink/server.py` records Alertmanager deliveries for CI assertions.
- `grafana/dashboards/slo-overview.json` shows availability SLI, remaining error budget, burn rates, request rate, and p95 latency.

## Known limits

- The backtester evaluates availability burn rates. Latency is specified in the lab file and shown on the dashboard. There is no latency replay.
- Fixture points are request rates, not raw counters. Prometheus mode rebuilds rates with `query_range`.
- If a lookback window is longer than the available history, the engine uses the samples that exist. That matches a short-lived Prometheus and can make long windows look hotter than a full 30-day history.
- Error budget consumed is the observed error ratio divided by `1 - objective` for the loaded series. The sample fixture covers 7 days, so the percentage is not a 30-day budget report.
- OpenSLO support reads `kind: SLO` with a ratio indicator and optional burn-rate tiers. Other OpenSLO kinds are ignored except an accompanying `AlertPolicy`.
- The demo service keeps counters and fault settings in memory. A restart clears them.
- Error budget remaining on the Grafana panel uses the 30d error ratio. A fresh Prometheus has little history, so that panel is only meaningful after the process has been scraping for a while.
- `rate()` over 1h or 30d on a short-lived demo reports the rate of the samples that exist in the window. The live trigger relies on that behavior. A production deployment should keep the same window math and add a scrape history that matches the SLO period.
- The stack is a single replica of each component. It is meant for local verification and CI.
- Grafana uses a local admin password and anonymous viewer access. Change both before any shared deployment.

## Roadmap

- Replay latency SLOs from histogram buckets.
- Query Prometheus recording rules directly when they already exist.
- Read Alertmanager silences and include them in missed-incident accounting.
- Accept OpenSLO `SLI` and `DataSource` documents as separate files.
- Export episode timelines for Grafana annotations.
