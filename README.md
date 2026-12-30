# SLO alert backtester and burn-rate monitoring

`slo-backtest` 0.2.0 replays multi-window multi-burn-rate alerts against a recorded request series or a live Prometheus server. It reads lab YAML, OpenSLO v1, and Sloth specs, generates the matching Prometheus rules, and can search burn-rate thresholds against labeled incidents. The repository still contains the checkout API demo stack: Prometheus recording rules, Alertmanager routing, Grafana, and a controllable fault injector.

The availability objective in the lab spec is 99.9% over 30 days. The latency objective is 99% of requests under 0.3 seconds. Default burn-rate tiers follow the Google SRE Workbook windows: page on 14.4x over 5m and 1h, page on 6x over 30m and 6h, ticket on 3x over 2h and 1d, and ticket on 1x over 6h and 3d.

## Why

Burn-rate thresholds are easy to copy and hard to judge. A 14.4x page looks standard until a five-minute blip wakes the on-call, or a ten-hour 0.8% error rate never pages because someone raised the medium tier to 10x. Teams often pick numbers from a blog post and only learn the cost after a noisy week or a missed incident.

This tool runs the same dual-window rule the alerts use. You feed it history, count pages and tickets, measure detection delay, compare a candidate spec against the current one, and rank threshold candidates that still catch every labeled incident.

## Quickstart

Python 3.10 or newer is required.

```bash
python3 -m pip install -e .
slo-backtest --spec slo/checkout-api.yaml --fixture fixtures/checkout-30d.json
slo-backtest --spec slo/checkout-api.yaml --spec slo/checkout-openslo.yaml --fixture fixtures/checkout-30d.json
slo-backtest tune --spec slo/checkout-api.yaml --fixture fixtures/checkout-30d.json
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
```

The fast outage pages immediately on `fast_burn_page`. The slow burn pages later on `medium_burn_page`, which is why mean time to detect is 135 minutes. The flap does not open an episode. Comparing against `slo/checkout-api-relaxed.yaml` drops the slow-burn page and reports that incident as missed.

OpenSLO and Sloth inputs use the same engine:

```bash
slo-backtest --spec slo/checkout-openslo.yaml --fixture fixtures/checkout-30d.json --format json
slo-backtest --spec slo/checkout-sloth.yaml --fixture fixtures/checkout-30d.json --format markdown
```

Against a running Prometheus:

```bash
slo-backtest --spec slo/checkout-api.yaml --prometheus-url http://127.0.0.1:9090 --window 15m --step 5s --format table
```

Range queries longer than seven days, or dense steps that would exceed Prometheus `max-points-per-timeseries`, are split into chunks of at most seven days.

## Architecture

```mermaid
flowchart LR
  labSpec[slo/checkout-api.yaml] --> parser[Spec parser]
  openslo[slo/checkout-openslo.yaml] --> parser
  sloth[slo/checkout-sloth.yaml] --> parser
  relaxed[slo/checkout-api-relaxed.yaml] --> parser
  fixture[fixtures/checkout-30d.json] --> series[Series loader]
  om[OpenMetrics 30d] --> promBackfill[Prometheus TSDB]
  promBackfill --> promLive[Prometheus API]
  promLive --> series
  parser --> engine[Backtest engine]
  parser --> rules[Rule generator]
  series --> engine
  engine --> table[Table]
  engine --> jsonOut[JSON]
  engine --> markdown[Markdown]
  engine --> tune[Threshold tune]
  generator[Traffic and fault injection] --> api[checkout-api]
  api -->|GET /metrics| prom[Prometheus]
  rules --> rulesFile[prometheus/rules/slo-rules.yml]
  rulesFile --> prom
  prom -->|alerts| am[Alertmanager]
  am -->|severity=page| page["webhook-sink /page"]
  am -->|severity=ticket| ticket["webhook-sink /ticket"]
  prom --> grafana[Grafana]
  prom --> promLive
```

The CLI loads lab YAML, OpenSLO v1, or Sloth YAML, including multi-document files and repeated `--spec` flags. The engine walks every timestamp. A tier fires only when the short-window error ratio and the long-window error ratio both exceed `burn_rate * (1 - objective)`. Contiguous firing samples become alert episodes. Ground-truth incidents are marked missed when no alert of the required severity overlaps them.

`slo_backtest.rules` is the only rule generator. `scripts/generate_rules.py` and `slo-backtest generate-rules` call that module.

The Compose stack remains the live path. `checkout-api` exposes `/checkout`, `/metrics`, `/admin/fault`, and `/healthz`. Prometheus scrapes every 5 seconds, evaluates generated rules, and sends alerts to Alertmanager. Page alerts go to `/page`. Ticket alerts go to `/ticket`. A page for the same `service` and `slo` inhibits the matching ticket.

## CLI

Default mode stays compatible with 0.1.0 and accepts repeated `--spec` flags.

| Flag | Meaning |
| --- | --- |
| `--spec` | Lab YAML, OpenSLO v1, or Sloth YAML. Repeat for multi-SLO runs. |
| `--fixture` | Recorded JSON series with `step_seconds` and `points`. |
| `--prometheus-url` | Prometheus base URL for `/api/v1/query_range`. |
| `--window` | Prometheus lookback. Default `30d`. |
| `--step` | Prometheus query step. Default `60s`. |
| `--incidents` | JSON file with labeled incidents. |
| `--compare` | Second spec. Prints deltas for pages, tickets, missed incidents, and detection delay. |
| `--format` | `table`, `json`, or `markdown`. Default `table`. |
| `--output` | Optional file path for the rendered report. |

`--fixture` and `--prometheus-url` are mutually exclusive. One of them is required.

Subcommands:

```bash
slo-backtest backtest --spec slo/checkout-api.yaml --fixture fixtures/checkout-30d.json
slo-backtest tune --spec slo/checkout-api.yaml --fixture fixtures/checkout-30d.json --format table
slo-backtest generate-rules --spec slo/checkout-api.yaml --output prometheus/rules/slo-rules.yml
slo-backtest generate-rules --spec slo/checkout-api.yaml --output prometheus/rules/slo-rules.yml --check
slo-backtest gen-openmetrics --output /tmp/metrics.om --incidents-out /tmp/incidents.json --days 30
```

`tune` searches a deterministic grid of fast and slow page thresholds, keeps only candidates that miss zero labeled incidents, and ranks the rest by paging minutes, then mean time to detect.

## 30-day OpenMetrics backfill

`slo-backtest gen-openmetrics` writes monotonic `http_requests_total` counters for the last 30 days up to one hour before now, plus a matching incidents file. The series includes a 20-minute fast outage, a 10-hour 0.8% slow burn, and a 5-minute flap.

`scripts/backfill-30d-ci.sh` builds Prometheus TSDB blocks from that OpenMetrics file with `promtool tsdb create-blocks-from openmetrics`, starts Prometheus with 45-day retention, then runs multi-SLO backtest and tune against the live 30-day window.

## GitHub Action

The repository ships a composite action:

```yaml
- uses: ./
  with:
    spec: slo/checkout-api.yaml
    fixture: fixtures/checkout-30d.json
    format: json
    max-missed-incidents: "0"
    check-rules: "true"
```

Inputs: `spec`, `fixture`, `prometheus-url`, `compare`, `format`, `max-missed-incidents`, `check-rules`. Outputs: `page-alerts`, `paging-minutes`, `missed-incidents`, `report-file`.

## Live stack

Prerequisites for the demo:

- Docker Engine with Compose
- Python 3.10 or newer with `pip`
- `curl`
- Optional local `promtool` and `amtool`. The Makefile and CI can run those tools from the Prometheus and Alertmanager images.

Install the package and development extras:

```bash
python3 -m pip install -e ".[dev]"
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

`pytest -v` covers spec parsing for lab, OpenSLO, and Sloth files, synthetic series, fixture replay, multi-SLO runs, compare deltas, rule generation, OpenMetrics output, threshold tuning, output formats, CLI exit codes, and the original lab checks.

The live script `scripts/trigger-burn.sh` waits for the Compose services, sends healthy baseline traffic, sets a 20% error rate, and generates checkout traffic for about 70 seconds. It then checks Prometheus `/api/v1/alerts` and webhook-sink `/received`. CI then runs `slo-backtest` against that Prometheus with a 15 minute window and requires at least one page alert.

The live demo uses `evaluation_interval: 5s` and `scrape_interval: 5s`. The fast-burn alert looks at 5m and 1h windows. Prometheus `rate()` uses the samples present in each lookback window, so two or more scrapes that already show a 20% error rate can satisfy both windows. The alert has no pending `for` duration. A short run can therefore page without waiting a full hour.

Healthy baseline and the 20% fault are required. With a 20% error rate the burn is far above 14.4x on a 99.9% SLO.

## Layout

- `src/slo_backtest/` is the installable backtester.
- `slo/checkout-api.yaml` declares the lab SLO, SLI metrics, and burn-rate tiers.
- `slo/checkout-openslo.yaml` is the same availability SLO in OpenSLO v1.
- `slo/checkout-sloth.yaml` is the same availability SLO in Sloth `prometheus/v1` form.
- `slo/checkout-api-relaxed.yaml` raises burn-rate thresholds for compare runs.
- `fixtures/checkout-30d.json` is the 7-day recorded series used by the CLI and tests.
- `scripts/generate_rules.py` is a thin wrapper around `slo_backtest.rules`.
- `prometheus/tests/slo-rules-test.yml` holds the promtool cases.
- `action.yml` is the reusable composite GitHub Action.
- `scripts/backfill-30d-ci.sh` runs the live 30-day Prometheus TSDB backfill.
- `app/server.py` is a Python standard library HTTP server.
- `webhook-sink/server.py` records Alertmanager deliveries for CI assertions.
- `grafana/dashboards/slo-overview.json` shows availability SLI, remaining error budget, burn rates, request rate, and p95 latency.

## Known limits

- The backtester evaluates availability burn rates. Latency is specified in the lab file and shown on the dashboard. There is no latency replay.
- Fixture points are request rates, not raw counters. Prometheus mode rebuilds rates with `query_range`.
- If a lookback window is longer than the available history, the engine uses the samples that exist. That matches a short-lived Prometheus and can make long windows look hotter than a full 30-day history.
- Error budget consumed is the observed error ratio divided by `1 - objective` for the loaded series. The sample fixture covers 7 days, so the percentage is not a 30-day budget report.
- OpenSLO support reads `kind: SLO` with a ratio indicator and optional burn-rate tiers. Separate `SLI` and `DataSource` files are not loaded on their own.
- Threshold tuning changes the two page tiers. Ticket tiers stay at the values from the input spec.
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
