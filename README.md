# SLO burn rate monitoring

This repository is a self-contained SLO monitoring stack for a checkout API. It turns a declarative availability SLO into Prometheus recording rules, multi-window multi-burn-rate alerts, Alertmanager routing, a Grafana overview, and a controllable demo service.

The availability objective is 99.9% over 30 days. The latency objective is 99% of requests under 0.3 seconds. Burn-rate alerts follow the Google SRE Workbook windows: page on 14.4x over 5m and 1h, page on 6x over 30m and 6h, ticket on 3x over 2h and 1d, and ticket on 1x over 6h and 3d.

## Architecture

```mermaid
flowchart LR
  generator[Traffic and fault injection] --> api[checkout-api]
  api -->|GET /metrics| prom[Prometheus]
  spec[slo/checkout-api.yaml] --> gen[scripts/generate_rules.py]
  gen --> rules[prometheus/rules/slo-rules.yml]
  rules --> prom
  prom -->|alerts| am[Alertmanager]
  am -->|severity=page| page["webhook-sink /page"]
  am -->|severity=ticket| ticket["webhook-sink /ticket"]
  prom --> grafana[Grafana]
```

`checkout-api` exposes `/checkout`, `/metrics`, `/admin/fault`, and `/healthz`. Prometheus scrapes the service every 5 seconds, evaluates the generated rules, and sends alerts to Alertmanager. Page alerts go to `/page`. Ticket alerts go to `/ticket`. A page for the same `service` and `slo` inhibits the matching ticket.

## Prerequisites

- Docker Engine with Compose
- Python 3.12 with `pip`
- `curl`
- Optional local `promtool` and `amtool`. The Makefile and CI can run those tools from the Prometheus and Alertmanager images.

Install Python test dependencies:

```bash
python3 -m pip install -r requirements-dev.txt
```

## Quick start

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

`make smoke` starts the stack and runs the burn trigger.

## How to verify

`scripts/generate_rules.py --check` confirms `prometheus/rules/slo-rules.yml` matches the SLO spec.

`promtool test rules prometheus/tests/slo-rules-test.yml` covers five cases:

1. Healthy traffic with 0% errors fires no alerts.
2. A sustained 2% error rate for 1 hour fires `CheckoutApiFastBurnPage` with `severity=page`. On a 99.9% SLO that error rate is a 20x burn.
3. A sustained 0.8% error rate for 6 hours fires `CheckoutApiMediumBurnPage` with `severity=page`. That is an 8x burn.
4. A sustained 0.4% error rate for 24 hours fires `CheckoutApiSlowBurnTicket` with `severity=ticket`. That is a 4x burn.
5. A 3 minute error spike followed by recovery does not leave `CheckoutApiFastBurnPage` firing. The short window must still be above the threshold.

The live script `scripts/trigger-burn.sh` waits for the Compose services, sends healthy baseline traffic, sets a 20% error rate, and generates checkout traffic for about 70 seconds. It then checks Prometheus `/api/v1/alerts` and webhook-sink `/received`.

The live demo uses `evaluation_interval: 5s` and `scrape_interval: 5s`. The fast-burn alert looks at 5m and 1h windows. Prometheus `rate()` uses the samples present in each lookback window, so two or more scrapes that already show a 20% error rate can satisfy both windows. The alert has no pending `for` duration. A short run can therefore page without waiting a full hour.

Healthy baseline and the 20% fault are required. With a 20% error rate the burn is far above 14.4x on a 99.9% SLO.

## Layout

- `slo/checkout-api.yaml` declares the SLO, SLI metrics, and burn-rate tiers.
- `scripts/generate_rules.py` writes recording rules for error ratios over 5m, 30m, 1h, 2h, 6h, 1d, 3d, and 30d, a remaining error-budget ratio, and the four burn-rate alerts.
- `prometheus/tests/slo-rules-test.yml` holds the promtool cases.
- `app/server.py` is a Python standard library HTTP server.
- `webhook-sink/server.py` records Alertmanager deliveries for CI assertions.
- `grafana/dashboards/slo-overview.json` shows availability SLI, remaining error budget, burn rates, request rate, and p95 latency.

## Known limits

- The demo service keeps counters and fault settings in memory. A restart clears them.
- Burn-rate alerts cover availability. Latency is specified in the SLO file and shown on the dashboard. There is no latency burn-rate alert in the generated rules.
- Error budget remaining uses the 30d error ratio. A fresh Prometheus has little history, so that panel is only meaningful after the process has been scraping for a while.
- `rate()` over 1h or 30d on a short-lived demo reports the rate of the samples that exist in the window. The live trigger relies on that behavior. A production deployment should keep the same window math and add a scrape history that matches the SLO period.
- The stack is a single replica of each component. It is meant for local verification and CI.
- Grafana uses a local admin password and anonymous viewer access. Change both before any shared deployment.
