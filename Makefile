.PHONY: lint test bench report reset-db

PYTHON := uv run python

lint:
	uv run ruff check .

test:
	uv run pytest -q

bench:
	$(PYTHON) -m bench.runner --mode both --out results/raw.jsonl

report:
	$(PYTHON) -m bench.report

reset-db:
	$(PYTHON) -c "from pathlib import Path; from bench.seed import reset_db; reset_db(Path('bench/mock.db'))"
