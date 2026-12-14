.PHONY: setup lint format test test-unit broker-up broker-down experiment build

setup:
	uv sync --locked

lint:
	uv run --locked ruff check src experiments tests migrations demo infrastructure
	uv run --locked ruff format --check src experiments tests migrations demo infrastructure

format:
	uv run --locked ruff format src experiments tests migrations demo infrastructure

test-unit:
	uv run --locked pytest -m "not mqtt and not registry and not gateway and not processor and not api" -q

# Full suite deliberately fails if the local broker has not been started.
test:
	uv run --locked pytest -q

broker-up:
	docker compose -f tests/compose.yaml up -d --wait

broker-down:
	docker compose -f tests/compose.yaml down

experiment:
	uv run --locked python -m experiments.mqtt_clients --clients 100

build:
	uv build

.PHONY: registry-init registry-up registry-reconcile registry-down
registry-init:
	uv run --locked python -m medical_iot.registry init

registry-up: registry-init
	docker compose -f tests/registry/compose.yaml up -d --wait
	uv run --locked python -m medical_iot.registry migrate
	uv run --locked python -m medical_iot.registry reconcile

registry-reconcile:
	uv run --locked python -m medical_iot.registry reconcile

registry-down:
	docker compose -f tests/registry/compose.yaml down

.PHONY: gateway-up gateway-down gateway-run
gateway-up: registry-up
	uv run --locked python -m medical_iot.gateway init
	docker compose -f tests/gateway/compose.yaml up -d --wait

gateway-down:
	docker compose -f tests/gateway/compose.yaml down

gateway-run:
	uv run --locked python -m medical_iot.gateway run --seconds 60

.PHONY: processor-up processor-run receipts-run
processor-up: gateway-up
	uv run --locked python -m medical_iot.processor init

processor-run:
	uv run --locked python -m medical_iot.processor consume --seconds 60

receipts-run:
	uv run --locked python -m medical_iot.processor relay --seconds 60

.PHONY: health-up health-run notifications-run
health-up: processor-up
	uv run --locked python -m medical_iot.health init

health-run:
	uv run --locked python -m medical_iot.health consume --seconds 60

notifications-run:
	uv run --locked python -m medical_iot.health notify --seconds 60

.PHONY: api-up api-down api-run registry-api-run notifications-api-run
api-up: health-up
	uv run --locked python -m medical_iot.api init
	docker compose -f tests/api/compose.yaml up -d
	uv run --locked python -m medical_iot.api wait

api-down:
	docker compose -f tests/api/compose.yaml down

api-run:
	uv run --locked uvicorn medical_iot.api.app:create_app --factory --host 127.0.0.1 --port 18083 --no-access-log --limit-concurrency 32

registry-api-run:
	uv run --locked uvicorn medical_iot.registry.app:create_app --factory --host 127.0.0.1 --port 18081 --no-access-log --limit-concurrency 16

notifications-api-run:
	uv run --locked uvicorn medical_iot.health.app:create_app --factory --host 127.0.0.1 --port 18082 --no-access-log --limit-concurrency 16

.PHONY: monitoring-up monitoring-down monitoring-run
monitoring-up:
	docker compose -f monitoring/compose.yaml up -d
monitoring-down:
	docker compose -f monitoring/compose.yaml down
monitoring-run:
	uv run --locked python -m medical_iot.monitoring

.PHONY: demo-build demo-up demo-down demo-status demo-reconcile demo-smoke demo-recover
demo-build:
	uv export --locked --no-dev --no-emit-project -o demo/requirements.txt > /dev/null
	docker build -t medical-iot-demo:11 -f demo/Dockerfile .

demo-up: demo-build
	uv run --locked python demo/run.py up

demo-down demo-status demo-reconcile demo-smoke demo-recover:
	uv run --locked python demo/run.py $(@:demo-%=%)

.PHONY: demo-restart
demo-restart:
	uv run --locked python demo/run.py restart
	$(MAKE) demo-smoke

.PHONY: kind-up kind-status kind-down kind-watch kind-verify
kind-up kind-status kind-down:
	bash infrastructure/kind.sh $(@:kind-%=%)

kind-watch:
	uv run --locked python infrastructure/scaling.py watch

kind-verify:
	$(MAKE) demo-smoke
	uv run --locked python infrastructure/scaling.py verify
	$(MAKE) demo-smoke
	uv run --locked python monitoring/verify.py
