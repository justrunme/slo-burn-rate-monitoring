#!/usr/bin/env bash
# Drive a live fast-burn page against the Compose stack.
#
# Prometheus is configured with a 5s scrape interval and a 5s evaluation
# interval. The fast-burn alert compares 5m and 1h error ratios. In Prometheus,
# rate() uses the samples present in the lookback window, so two or more scrapes
# that already show a 20% error rate are enough for both windows to exceed the
# 14.4x threshold. The alert has no pending "for" duration, so a short demo can
# fire without waiting a full hour of wall clock time.

set -euo pipefail

CHECKOUT_URL="${CHECKOUT_URL:-http://127.0.0.1:8000}"
PROMETHEUS_URL="${PROMETHEUS_URL:-http://127.0.0.1:9090}"
WEBHOOK_URL="${WEBHOOK_URL:-http://127.0.0.1:8085}"
TRAFFIC_SECONDS="${TRAFFIC_SECONDS:-70}"
ALERT_WAIT_SECONDS="${ALERT_WAIT_SECONDS:-90}"

wait_for_http() {
  local url="$1"
  local attempts="${2:-60}"
  local i
  for i in $(seq 1 "${attempts}"); do
    if curl -fsS "${url}" >/dev/null 2>&1; then
      return 0
    fi
    sleep 1
  done
  echo "timed out waiting for ${url}" >&2
  return 1
}

send_traffic() {
  local seconds="$1"
  local deadline=$((SECONDS + seconds))
  while (( SECONDS < deadline )); do
    curl -sS -o /dev/null "${CHECKOUT_URL}/checkout" || true
  done
}

echo "waiting for checkout-api, Prometheus, and webhook-sink"
wait_for_http "${CHECKOUT_URL}/healthz"
wait_for_http "${PROMETHEUS_URL}/-/ready"
wait_for_http "${WEBHOOK_URL}/healthz"

echo "resetting fault injection and sending healthy baseline traffic"
curl -fsS -X POST "${CHECKOUT_URL}/admin/fault" \
  -H "Content-Type: application/json" \
  -d '{"error_rate": 0.0, "latency_ms": 0}' >/dev/null
send_traffic 15

echo "injecting 20% error rate"
curl -fsS -X POST "${CHECKOUT_URL}/admin/fault" \
  -H "Content-Type: application/json" \
  -d '{"error_rate": 0.2, "latency_ms": 0}' >/dev/null

echo "generating error traffic for ${TRAFFIC_SECONDS}s"
send_traffic "${TRAFFIC_SECONDS}"

echo "waiting for CheckoutApiFastBurnPage to fire and reach /page"
deadline=$((SECONDS + ALERT_WAIT_SECONDS))
alert_ok=0
webhook_ok=0
while (( SECONDS < deadline )); do
  alerts_json="$(curl -fsS "${PROMETHEUS_URL}/api/v1/alerts")"
  received_json="$(curl -fsS "${WEBHOOK_URL}/received")"
  if python3 - "${alerts_json}" <<'PY'
import json
import sys

payload = json.loads(sys.argv[1])
alerts = payload.get("data", {}).get("alerts", [])
for alert in alerts:
    labels = alert.get("labels", {})
    if (
        labels.get("alertname") == "CheckoutApiFastBurnPage"
        and labels.get("severity") == "page"
        and labels.get("tier") == "fast_burn_page"
        and alert.get("state") == "firing"
    ):
        sys.exit(0)
sys.exit(1)
PY
  then
    alert_ok=1
  fi
  if python3 - "${received_json}" <<'PY'
import json
import sys

payload = json.loads(sys.argv[1])
pages = payload.get("page", [])
for item in pages:
    alerts = item.get("alerts", []) if isinstance(item, dict) else []
    for alert in alerts:
        labels = alert.get("labels", {})
        if (
            labels.get("alertname") == "CheckoutApiFastBurnPage"
            and labels.get("severity") == "page"
        ):
            sys.exit(0)
sys.exit(1)
PY
  then
    webhook_ok=1
  fi
  if (( alert_ok == 1 && webhook_ok == 1 )); then
    echo "fast-burn page alert fired in Prometheus and reached webhook-sink /page"
    exit 0
  fi
  sleep 2
done

echo "fast-burn verification failed" >&2
echo "alert_ok=${alert_ok} webhook_ok=${webhook_ok}" >&2
echo "Prometheus alerts:" >&2
curl -fsS "${PROMETHEUS_URL}/api/v1/alerts" >&2 || true
echo >&2
echo "webhook-sink /received:" >&2
curl -fsS "${WEBHOOK_URL}/received" >&2 || true
echo >&2
exit 1
