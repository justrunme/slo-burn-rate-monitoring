# Evidence

Pending CI verification run.

This file is a template for command output from the unit, rule, and Compose smoke jobs. Replace each section after CI has produced real logs.

## Unit and rule checks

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
Pending CI verification run.
```

## Compose live burn-rate smoke test

Command:

```bash
docker compose up -d --build
bash scripts/trigger-burn.sh
```

Output:

```
Pending CI verification run.
```

## Notes

Record the workflow run URL, commit SHA, and any failed assertion text here after the verification job finishes.
