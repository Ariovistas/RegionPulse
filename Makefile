# Convenience targets. Everything also works with the plain commands shown in the README.
PY ?= python3
VENV ?= .venv
BIN := $(VENV)/bin

.PHONY: install lint test test-js demo trials bench iac up docker-build docker-up clean

install:
	$(PY) -m venv $(VENV)
	$(BIN)/pip install -e ".[dev]"

lint:
	$(BIN)/ruff check .

test:
	$(BIN)/pytest -q

test-js:
	node --test tests/web/*.test.js

demo:
	./scripts/demo.sh

trials:
	$(BIN)/regionpulse trials --count 200 --seed 7 --out demo-output/trials

bench:
	$(BIN)/regionpulse bench --out demo-output/bench

iac:
	$(BIN)/regionpulse iac check --dir infra

up:
	$(BIN)/regionpulse local up --data-dir .regionpulse --seed-days 7

docker-build:
	docker build -t regionpulse:local .

docker-up:
	docker compose up --build lab

clean:
	rm -rf demo-output .regionpulse .pytest_cache .ruff_cache
