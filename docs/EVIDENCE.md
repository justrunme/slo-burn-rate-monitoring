# Evidence

Verified GitHub Actions CI run from 2026-12-30.

- Date: 2026-12-30
- Environment: GitHub Actions ubuntu-latest, Docker Compose v2, Prometheus v2.54.1, Alertmanager v0.27.0, Grafana 11.2.0
- CI run URL: https://github.com/justrunme/slo-burn-rate-monitoring/actions/runs/52790322247
- Jobs: unit-and-rules success, compose-smoke success

## Unit and rule checks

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

## Compose live burn-rate smoke test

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

## Notes

The live smoke test exercises the fast-burn page alert (CheckoutApiFastBurnPage) and Alertmanager routing to webhook-sink /page. Slower multi-hour and multi-day burn windows (6h, 24h, 72h) are verified by promtool unit tests rather than wall-clock waits.
