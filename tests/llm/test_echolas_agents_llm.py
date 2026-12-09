"""ECHOLAS agents against the real Anthropic API (issue #67). Opt-in: ``pytest -m llm``.

Needs ANTHROPIC_API_KEY and is skipped without it. It calls the API (a few dozen requests,
which cost money), so it is never part of the default run nor of the CI. The scenarios and
checks live in ``echolas_script.py``; ``XCALIBUR_LLM_REPORT=<dir>`` keeps the report with
every answer, and ``XCALIBUR_LLM_MODEL``/``XCALIBUR_LLM_EFFORT`` choose the model. The
script's logic is also tested offline, with a scripted provider, in ``test_echolas_script.py``.
"""

import os
from pathlib import Path

import echolas_script as script
import pytest

from xcalibur.llm import create_provider

pytestmark = pytest.mark.llm


@pytest.fixture(autouse=True)
def _needs_the_key():
    """Skipped without a key, unless XCALIBUR_TEST_LLM_REQUIRED=1 (``make llm`` sets it):
    then a missing key fails, so a deliberate run cannot pass by skipping everything."""
    if os.environ.get("ANTHROPIC_API_KEY"):
        return
    if os.environ.get("XCALIBUR_TEST_LLM_REQUIRED") == "1":
        pytest.fail("ANTHROPIC_API_KEY is not set (XCALIBUR_TEST_LLM_REQUIRED=1)")
    pytest.skip("needs ANTHROPIC_API_KEY")


@pytest.fixture(scope="module")
def reports(tmp_path_factory):
    config = script.config_from_env()
    found = script.run_script(create_provider(config), tmp_path_factory.mktemp("llm"))
    out = os.environ.get("XCALIBUR_LLM_REPORT")
    if out:
        script.write_report(found, config, Path(out))
    return {report.name: report for report in found}


@pytest.mark.parametrize("name", [scenario.name for scenario in script.SCENARIOS])
def test_the_agent_meets_the_scenario_checks(reports, name):
    report = reports[name]
    failed = sorted(check for check, ok in report.checks.items() if not ok)
    answers = [turn.answer for turn in report.turns]
    assert not failed, f"{name} failed {failed}; answers: {answers}"
