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

# Calls the real model (needs the provider's API key; costs money). Issues #67, #171.
# Another provider: XCALIBUR_LLM_PROVIDER=gemini GEMINI_API_KEY=... make llm
llm:
	XCALIBUR_TEST_LLM_REQUIRED=1 pytest -m llm -v
