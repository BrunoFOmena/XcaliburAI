.PHONY: install lint test check e2e llm

install:
	pip install -e ".[dev]" -e packages/xcalibur-echolas

lint:
	ruff check .

test:
	pytest

check: lint test

e2e:
	pytest -m e2e -v

# Calls the real model (needs ANTHROPIC_API_KEY; costs money). Issue #67.
llm:
	pytest -m llm -v
