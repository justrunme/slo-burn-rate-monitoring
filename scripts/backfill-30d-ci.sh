#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WORKDIR="${WORKDIR:-/tmp/slo-backfill-30d}"
TSDB_DIR="${WORKDIR}/prometheus"
METRICS_FILE="${WORKDIR}/metrics.om"
INCIDENTS_FILE="${WORKDIR}/incidents.json"
CONTAINER_NAME="slo-backfill-prom-$$"
PROM_IMAGE="prom/prometheus:v2.54.1"
PROM_PORT="${PROM_PORT:-9091}"

cleanup() {
  docker rm -f "${CONTAINER_NAME}" >/dev/null 2>&1 || true
}
trap cleanup EXIT

rm -rf "${WORKDIR}"
mkdir -p "${TSDB_DIR}"

slo-backtest gen-openmetrics \
  --output "${METRICS_FILE}" \
  --incidents-out "${INCIDENTS_FILE}" \
  --days 30

docker run --rm --entrypoint promtool \
  --user "$(id -u):$(id -g)" \
  -v "${WORKDIR}:/data" \
  -v "${TSDB_DIR}:/prometheus" \
  "${PROM_IMAGE}" \
  tsdb create-blocks-from openmetrics /data/metrics.om /prometheus

docker run -d --name "${CONTAINER_NAME}" \
  --user "$(id -u):$(id -g)" \
  -p "127.0.0.1:${PROM_PORT}:9090" \
  -v "${TSDB_DIR}:/prometheus" \
  "${PROM_IMAGE}" \
  --config.file=/etc/prometheus/prometheus.yml \
  --storage.tsdb.path=/prometheus \
  --storage.tsdb.retention.time=45d \
  --web.listen-address=0.0.0.0:9090

ready=0
for _ in $(seq 1 60); do
  if curl -fsS "http://127.0.0.1:${PROM_PORT}/-/ready" >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 1
done
if [[ "${ready}" -ne 1 ]]; then
  echo "Prometheus did not become ready on port ${PROM_PORT}" >&2
  docker logs "${CONTAINER_NAME}" >&2 || true
  exit 1
fi

TABLE_OUT="${WORKDIR}/backtest-table.txt"
slo-backtest \
  --spec "${ROOT}/slo/checkout-api.yaml" \
  --spec "${ROOT}/slo/checkout-openslo.yaml" \
  --prometheus-url "http://127.0.0.1:${PROM_PORT}" \
  --window 30d \
  --step 5m \
  --incidents "${INCIDENTS_FILE}" \
  --format table | tee "${TABLE_OUT}"

slo-backtest tune \
  --spec "${ROOT}/slo/checkout-api.yaml" \
  --prometheus-url "http://127.0.0.1:${PROM_PORT}" \
  --window 30d \
  --step 5m \
  --incidents "${INCIDENTS_FILE}" \
  --format table

python3 - <<PY
from pathlib import Path
import re
import sys

text = Path("${TABLE_OUT}").read_text(encoding="utf-8")
page_matches = [int(value) for value in re.findall(r"page_alerts_count\s+(\d+)", text)]
missed_matches = [int(value) for value in re.findall(r"missed_incidents\s+(\d+)", text)]
if not page_matches:
    print("page_alerts_count missing from live 30d backtest output", file=sys.stderr)
    sys.exit(1)
if not missed_matches:
    print("missed_incidents missing from live 30d backtest output", file=sys.stderr)
    sys.exit(1)
pages = sum(page_matches)
missed = sum(missed_matches)
if pages < 2:
    print(f"expected at least 2 page alerts on live 30d data, got {pages}", file=sys.stderr)
    sys.exit(1)
if missed != 0:
    print(f"expected 0 missed incidents on live 30d data, got {missed}", file=sys.stderr)
    sys.exit(1)
print(f"live 30d backtest reported {pages} page alert(s) and {missed} missed incident(s)")
PY
