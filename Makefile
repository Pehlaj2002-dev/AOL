.DEFAULT_GOAL := help
.PHONY: help setup db-up db-down db-reset migrate migrate-status lint format test eval check uv docker

UV_TARGETS := setup migrate migrate-status lint format test eval
DOCKER_TARGETS := db-up db-down db-reset
$(UV_TARGETS): uv
$(DOCKER_TARGETS): docker

uv:
	@command -v uv >/dev/null || (echo "uv not found: install it from https://docs.astral.sh/uv/" >&2; exit 1)

docker:
	@command -v docker >/dev/null || (echo "docker not found: install Docker Desktop or OrbStack" >&2; exit 1)

help:  ## List targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-15s %s\n", $$1, $$2}'

setup:  ## Install dependencies and git hooks
	uv sync
	uv run pre-commit install

db-up:  ## Start local Postgres + pgvector and wait until it is ready
	docker compose up -d --wait

db-down:  ## Stop local Postgres (keeps data)
	docker compose down

db-reset:  ## Delete local data, restart Postgres and re-apply migrations
	docker compose down -v
	docker compose up -d --wait
	$(MAKE) migrate

migrate:  ## Apply pending files in supabase/migrations
	uv run python scripts/migrate.py

migrate-status:  ## List applied and pending migrations
	uv run python scripts/migrate.py --status

lint:  ## ruff check + ruff format --check + mypy
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy

format:  ## Auto-fix lint issues and format code
	uv run ruff check --fix .
	uv run ruff format .

test:  ## Run offline unit tests
	uv run pytest

eval:  ## Run evals/queries.yaml and score it: make eval TAG=name
	@test -n "$(TAG)" || (echo "usage: make eval TAG=<name>" >&2; exit 1)
	uv run aol eval --tag $(TAG)

check: lint test  ## What CI runs
