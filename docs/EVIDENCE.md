# Evidence

## Earlier lab verification

Verified GitHub Actions CI run from 2026-12-30.

- Date: 2026-12-30
- Environment: GitHub Actions ubuntu-latest, Docker Compose v2, Prometheus v2.54.1, Alertmanager v0.27.0, Grafana 11.2.0
- CI run URL: https://github.com/justrunme/slo-burn-rate-monitoring/actions/runs/52790322247
- Jobs: unit-and-rules success, compose-smoke success

### Unit and rule checks

Job `unit-and-rules`: success.

Verified results:

- pytest 6 passed
- generate_rules.py --check passed
- promtool check rules passed
- promtool test rules passed across all 5 test cases
- amtool check-config passed

Command:

```bash
python scripts/generate_rules.py --check
python -m pytest -q tests/test_slo.py
docker run --rm --entrypoint promtool -v "$PWD/prometheus:/prometheus:ro" -w /prometheus prom/prometheus:v2.54.1 check rules rules/slo-rules.yml
docker run --rm --entrypoint promtool -v "$PWD/prometheus:/prometheus:ro" -w /prometheus prom/prometheus:v2.54.1 test rules tests/slo-rules-test.yml
docker run --rm --entrypoint amtool -v "$PWD/alertmanager:/alertmanager:ro" prom/alertmanager:v0.27.0 check-config /alertmanager/alertmanager.yml
```

Output:

```
pytest 6 passed
generate_rules.py --check passed
promtool check rules passed
promtool test rules passed across all 5 test cases
amtool check-config passed
```

### Compose live burn-rate smoke test

Job `compose-smoke`: success.

Command:

```bash
docker compose up -d --build
bash scripts/trigger-burn.sh
```

Output from scripts/trigger-burn.sh:

```
waiting for checkout-api, Prometheus, and webhook-sink
resetting fault injection and sending healthy baseline traffic
injecting 20% error rate
generating error traffic for 70s
waiting for CheckoutApiFastBurnPage to fire and reach /page
fast-burn page alert fired in Prometheus and reached webhook-sink /page
```

### Notes

The live smoke test exercises the fast-burn page alert (CheckoutApiFastBurnPage) and Alertmanager routing to webhook-sink /page. Slower multi-hour and multi-day burn windows (6h, 24h, 72h) are verified by promtool unit tests rather than wall-clock waits.

## v0.1.0 verification

Verified GitHub Actions CI results from 2026-12-30.

- Release / PR: v0.1.0 (PR #1: https://github.com/justrunme/slo-burn-rate-monitoring/pull/1)
- Date: 2026-12-30
- Environment: GitHub Actions ubuntu-latest, Python 3.12, Docker Compose v2, Prometheus v2.54.1, Alertmanager v0.27.0
- CI run URL: https://github.com/justrunme/slo-burn-rate-monitoring/actions/runs/52806949882
- Jobs:
  - unit-and-rules: success (19 pytest tests passed, promtool check/test rules passed, amtool check-config passed, OpenSLO v1 and --compare fixture backtest verified)
  - compose-smoke: success

### Fixture comparison

Command:

```bash
slo-backtest --spec slo/checkout-api.yaml --fixture fixtures/checkout-30d.json --compare slo/checkout-api-relaxed.yaml --format table
```

Verified results:

- baseline: page_alerts_count=3, total_paging_minutes=395, ticket_alerts_count=4, total_ticket_minutes=1485, error_budget_consumed_pct=103.17, missed_incidents=0, mean_time_to_detect_minutes=135
- candidate (relaxed): page_alerts_count=2, total_paging_minutes=55 (-340), ticket_alerts_count=2, total_ticket_minutes=1070 (-415), missed_incidents=1 (slow_burn missed)

### Live Prometheus backtest

Job `compose-smoke` runs `slo-backtest` against `http://127.0.0.1:9090` over a 15m window after 20% fault injection.

Verified results:

- page_alerts_count=2
- ticket_alerts_count=2
- total_paging_minutes=2.33
- peak_burn=178.58
- live backtest reported 2 page alert(s)

### Scope note

Multi-day outage shapes are verified against deterministic fixtures and promtool tests. The live Prometheus backtest runs against a short 15-minute window generated during the Compose smoke run.

## v0.2.0 verification

v0.2.0 CI output is not recorded here yet. Capture the real GitHub Actions results after the pipeline runs.
