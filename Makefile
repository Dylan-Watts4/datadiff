.PHONY: lint test bench bench-10m licences golden-update

export PATH := $(HOME)/.local/bin:$(PATH)

lint:
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy --strict datadiff/

test:
	uv run pytest -q

bench:
	uv run python -m bench.bench_1m

bench-10m:
	uv run python -m bench.bench_10m

licences:
	uv run pip-licenses --fail-on "GPL;AGPL;SSPL"
	uv run python tools/gen_notices.py

golden-update:
	uv run python tools/golden_update.py
