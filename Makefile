PYTHON ?= python3
COMPOSE ?= docker compose

.PHONY: generate test up trigger-burn down smoke install backtest

install:
	$(PYTHON) -m pip install -e .

generate:
	$(PYTHON) scripts/generate_rules.py

test:
	$(PYTHON) scripts/generate_rules.py --check
	$(PYTHON) -m pytest -q tests
	@if command -v docker >/dev/null 2>&1; then \
		docker run --rm --entrypoint promtool -v "$(CURDIR)/prometheus:/prometheus:ro" -w /prometheus prom/prometheus:v2.54.1 check rules rules/slo-rules.yml; \
		docker run --rm --entrypoint promtool -v "$(CURDIR)/prometheus:/prometheus:ro" -w /prometheus prom/prometheus:v2.54.1 test rules tests/slo-rules-test.yml; \
		docker run --rm --entrypoint amtool -v "$(CURDIR)/alertmanager:/alertmanager:ro" prom/alertmanager:v0.27.0 check-config /alertmanager/alertmanager.yml; \
	elif command -v promtool >/dev/null 2>&1 && command -v amtool >/dev/null 2>&1; then \
		promtool check rules prometheus/rules/slo-rules.yml; \
		promtool test rules prometheus/tests/slo-rules-test.yml; \
		amtool check-config alertmanager/alertmanager.yml; \
	else \
		echo "docker, promtool, or amtool is required for rule checks"; \
		exit 1; \
	fi

up:
	$(COMPOSE) up -d --build

trigger-burn:
	bash scripts/trigger-burn.sh

down:
	$(COMPOSE) down -v

backtest:
	$(PYTHON) -m slo_backtest --spec slo/checkout-api.yaml --fixture fixtures/checkout-30d.json --compare slo/checkout-api-relaxed.yaml

smoke: up trigger-burn
