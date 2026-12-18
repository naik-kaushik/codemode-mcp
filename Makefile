.PHONY: lint test bench report bench-generic reset-db

PYTHON := uv run python
MODEL ?= gemini-2.5-flash
SUITE ?= bench/suites/langgraph_docs.json
OUT ?= results/generic.jsonl
REPORT ?= results/generic.md

lint:
	uv run ruff check .

test:
	uv run pytest -q

bench:
	$(PYTHON) -m bench.runner --mode both --model $(MODEL) --out results/raw.jsonl

report:
	$(PYTHON) -m bench.report

bench-generic:
	$(PYTHON) -m bench.run_generic --suite $(SUITE) --model $(MODEL) --out $(OUT) --report $(REPORT) \
		$(if $(UPSTREAM),--upstream "$(UPSTREAM)") \
		$(if $(UPSTREAM_URL),--upstream-url "$(UPSTREAM_URL)")

reset-db:
	$(PYTHON) -c "from pathlib import Path; from bench.seed import reset_db; reset_db(Path('bench/mock.db'))"
