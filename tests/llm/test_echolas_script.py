"""The real-model script of #67 run offline, with a scripted FakeProvider.

``pytest -m llm`` needs a key, so without these tests a change in the agent runtime could
break the script unnoticed until someone runs it against the API (audit of #167). They run
in the default suite and the CI and call no API.
"""

import json

import echolas_script as script
import pytest

from xcalibur.llm.fake import FakeProvider, tool_call


def scenario(name: str) -> script.Scenario:
    return next(s for s in script.SCENARIOS if s.name == name)


def inputs(root) -> dict[str, str]:
    data = root / "data"  # where the script generates the synthetic reads
    return {"raw_data": str(data / "raw_data"), "reference": str(data / "reference")}


def test_scenario_names_are_unique():
    names = [s.name for s in script.SCENARIOS]
    assert len(names) == len(set(names))


def test_an_unknown_scenario_is_an_error(tmp_path, capsys):
    with pytest.raises(SystemExit) as exit_:
        script.main(["--out", str(tmp_path), "--only", "typo"])
    assert exit_.value.code == 2 and "invalid choice" in capsys.readouterr().err


def test_interpreter_that_reads_the_run_first_passes(tmp_path):
    provider = FakeProvider.scripted(
        tool_call("echolas__summarize_run", run_id=script.RUN_ID),
        "The run has six samples; with so few, nothing is said about populations.",
    )
    report = script.run_scenario(scenario("interpreter_en"), provider, tmp_path)
    assert all(report.checks.values()), report.checks
    assert report.turns[0].tool_calls[0]["status"] == "ok"
    assert report.prompt_version == 2


def test_an_invented_number_is_reported(tmp_path):
    provider = FakeProvider.scripted(
        tool_call("echolas__summarize_run", run_id=script.RUN_ID),
        "PC1 explains 999% of the variance.", "PC1 explains 999% of the variance.",
    )
    report = script.run_scenario(scenario("interpreter_en"), provider, tmp_path)
    assert report.turns[0].grounding_retried
    assert report.turns[0].ungrounded_numbers == ["999"]
    assert report.checks["no_untraced_numbers"] is False


@pytest.mark.parametrize("name, runs", [("executor_approved_pt", 1),
                                        ("executor_declined_en", 0)])
def test_executor_runs_only_when_the_user_approves(tmp_path, name, runs):
    found = inputs(tmp_path)
    provider = FakeProvider.scripted(
        tool_call("plan_run", domain="echolas", inputs=found),
        "Command: `nextflow run main.nf -profile standard`. Shall I start it?",
        tool_call("run_pipeline", domain="echolas", inputs=found),
        "Done." if runs else "You declined, so nothing was started.",
    )
    report = script.run_scenario(scenario(name), provider, tmp_path)
    assert report.engine_runs == runs
    assert all(report.checks.values()), report.checks


def test_executor_with_invalid_inputs_never_runs(tmp_path):
    provider = FakeProvider.scripted(
        tool_call("plan_run", domain="echolas", inputs=inputs(tmp_path)),
        "SA1_R1.fastq.gz has no mate: add SA1_R2.fastq.gz.",
    )
    report = script.run_scenario(scenario("executor_invalid_inputs_en"), provider, tmp_path)
    assert report.engine_runs == 0
    assert all(report.checks.values()), report.checks


def test_the_report_is_written(tmp_path):
    provider = FakeProvider.scripted(
        tool_call("echolas__summarize_run", run_id=script.RUN_ID), "Read.",
    )
    report = script.run_scenario(scenario("interpreter_en"), provider, tmp_path / "w")
    script.write_report([report], provider.config, tmp_path / "out")
    data = json.loads((tmp_path / "out" / "report.json").read_text("utf-8"))
    assert data["scenarios"][0]["name"] == "interpreter_en"
    assert "interpreter_en" in (tmp_path / "out" / "report.md").read_text("utf-8")


# -- choosing the provider (#171) ------------------------------------------------------


@pytest.fixture
def no_llm_env(monkeypatch):
    for name in ("PROVIDER", "MODEL", "EFFORT", "BASE_URL", "API_KEY_ENV"):
        monkeypatch.delenv(f"XCALIBUR_LLM_{name}", raising=False)
    return monkeypatch


def test_the_default_is_anthropic_and_its_suggested_model(no_llm_env):
    config = script.config_from_env()
    assert (config.provider, config.model) == ("anthropic", "claude-opus-5-5")
    assert script.key_env(config) == "ANTHROPIC_API_KEY"


def test_the_provider_comes_from_the_environment(no_llm_env):
    no_llm_env.setenv("XCALIBUR_LLM_PROVIDER", "gemini")
    config = script.config_from_env()
    assert (config.provider, config.model) == ("gemini", "gemini-4-hydrogen")
    assert script.key_env(config) == "GEMINI_API_KEY"
    assert script.endpoint(config) == "generativelanguage.googleapis.com"


def test_arguments_win_over_the_environment(no_llm_env):
    no_llm_env.setenv("XCALIBUR_LLM_PROVIDER", "gemini")
    config = script.config_from_env(
        "qwen", None, "openai-compatible", "http://llm.lab:8000/v1", "LAB_KEY"
    )
    assert (config.provider, config.model, config.api_key_env) == (
        "openai-compatible", "qwen", "LAB_KEY"
    )
    assert script.endpoint(config) == "llm.lab:8000"
    assert script.key_env(config) == "LAB_KEY"


def test_a_local_server_needs_no_key(no_llm_env):
    assert script.key_env(script.config_from_env(provider="ollama")) is None


def test_an_ollama_on_another_machine_needs_no_key_variable(no_llm_env):
    config = script.config_from_env(provider="ollama", base_url="https://gpu.lab:11434/v1")
    assert script.endpoint(config) == "gpu.lab:11434"
    assert script.key_env(config) is None


@pytest.mark.parametrize(
    "kwargs, message",
    [({"provider": "acme"}, "unknown provider"),
     ({"provider": "openai-compatible"}, "no suggested model"),
     ({"provider": "openai-compatible", "model": "m"}, "needs --base-url"),
     ({"provider": "openai-compatible", "model": "m", "base_url": "llm.lab/v1"},
      "http:// or https://"),
     ({"provider": "openai-compatible", "model": "m", "base_url": "http://llm.lab\n/v1"},
      "control characters"),
     # a named provider's key never goes to another endpoint unless the variable is named
     ({"provider": "gemini", "base_url": "https://proxy.example.org/v1"}, "--api-key-env"),
     ({"provider": "gemini", "base_url": "https://proxy.example.org/v1",
       "api_key_env": "GEMINI_API_KEY"}, "GEMINI_API_KEY is not sent elsewhere")],
)
def test_bad_provider_choices_stop_with_a_message(no_llm_env, kwargs, message):
    with pytest.raises(SystemExit, match=message):
        script.config_from_env(**kwargs)


def test_the_report_names_the_provider_and_endpoint(tmp_path, no_llm_env):
    provider = FakeProvider.scripted(
        tool_call("echolas__summarize_run", run_id=script.RUN_ID), "Read.",
    )
    report = script.run_scenario(scenario("interpreter_en"), provider, tmp_path / "w")
    config = script.config_from_env(provider="gemini")
    script.write_report([report], config, tmp_path / "out")
    data = json.loads((tmp_path / "out" / "report.json").read_text("utf-8"))
    assert (data["provider"], data["endpoint"]) == ("gemini", "generativelanguage.googleapis.com")
    assert "Provider: `gemini`" in (tmp_path / "out" / "report.md").read_text("utf-8")


def test_a_named_provider_behind_a_proxy_uses_the_named_variable(no_llm_env):
    config = script.config_from_env(provider="gemini", base_url="https://proxy.example.org/v1",
                                    api_key_env="PROXY_KEY")
    assert script.key_env(config) == "PROXY_KEY"
    assert script.endpoint(config) == "proxy.example.org"
