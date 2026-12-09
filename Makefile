.PHONY: check test lint types live native screenshots format

check: lint types test

test:
	uv run pytest --cov --cov-report=term-missing

lint:
	uv run ruff check src tests
	uv run ruff format --check src tests

types:
	uv run mypy

live:
	uv run pytest -m live

native:
	uv run pytest -m native

screenshots:
	uv run python scripts/screenshots.py $(OUT)

format:
	uv run ruff check --fix src tests
	uv run ruff format src tests
