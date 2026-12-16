"""`xcalibur init` / `check-llm` and the secret-free configuration file."""

import pytest
import yaml

from xcalibur import cli
from xcalibur.config import ConfigLocation, load_llm_config, save_llm_config
from xcalibur.llm.base import ProviderConfig
from xcalibur.llm.errors import LLMAuthError, LLMConfigError, LLMError

SECRET = "sk-ant-test-SECRET-456"


def init(tmp_path, *extra):
    return cli.main(["init", "--non-interactive", "--workspace", str(tmp_path), *extra])


def test_init_non_interactive_saves_only_the_variable_name(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ANTHROPIC_API_KEY", SECRET)
    assert init(tmp_path, "--model", "claude-opus-5-5") == 0
    text = (tmp_path / "xcalibur.yaml").read_text()
    assert SECRET not in text and SECRET not in capsys.readouterr().out
    llm = yaml.safe_load(text)["llm"]
    assert llm["provider"] == "anthropic" and llm["model"] == "claude-opus-5-5"
    assert llm["api_key_env"] == "ANTHROPIC_API_KEY"


def test_init_rejects_a_pasted_key(tmp_path, capsys):
    assert init(tmp_path, "--api-key-env", SECRET) == 2
    err = capsys.readouterr().err
    assert "NAME of an environment variable" in err and SECRET not in err
    assert not (tmp_path / "xcalibur.yaml").exists()


def test_init_does_not_overwrite_without_force(tmp_path):
    assert init(tmp_path) == 0
    assert init(tmp_path, "--model", "other") == 2
    assert init(tmp_path, "--model", "other", "--force") == 0
    assert load_llm_config(tmp_path / "xcalibur.yaml").model == "other"


def test_init_interactive_uses_answers_and_defaults(tmp_path, monkeypatch):
    answers = iter(["", "claude-sonnet-5-5", "MY_KEY"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    path = tmp_path / "xcalibur.yaml"
    assert cli.main(["init", "--config", str(path)]) == 0
    config = load_llm_config(ConfigLocation(path, trusted=True))
    assert (config.provider, config.model, config.api_key_env) == (
        "anthropic",
        "claude-sonnet-5-5",
        "MY_KEY",
    )


def test_init_defaults_to_the_user_config_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    assert cli.main(["init", "--non-interactive"]) == 0
    assert (tmp_path / "cfg" / "xcalibur" / "xcalibur.yaml").exists()


def test_check_llm_without_key_names_the_variable_without_traceback(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("XCAL_MISSING", raising=False)
    path = str(tmp_path / "c.yaml")
    args = ["--non-interactive", "--config", path, "--api-key-env", "XCAL_MISSING"]
    assert cli.main(["init", *args]) == 0
    assert cli.main(["check-llm", "--config", path]) == 2
    err = capsys.readouterr().err
    assert "XCAL_MISSING is not set" in err and "Traceback" not in err


def test_check_llm_reports_success_and_auth_failure(tmp_path, monkeypatch, capsys):
    assert init(tmp_path) == 0

    class Fake:
        def __init__(self, exc=None):
            self.exc = exc

        def complete(self, messages):
            if self.exc:
                raise self.exc
            return "OK"

    monkeypatch.setattr(cli, "create_provider", lambda config: Fake())
    assert cli.main(["check-llm", "--workspace", str(tmp_path)]) == 0
    assert "answered" in capsys.readouterr().out

    monkeypatch.setattr(cli, "create_provider", lambda c: Fake(LLMAuthError("rejected")))
    assert cli.main(["check-llm", "--workspace", str(tmp_path)]) == 3

    monkeypatch.setattr(cli, "create_provider", lambda c: Fake(LLMError("server error")))
    assert cli.main(["check-llm", "--workspace", str(tmp_path)]) == 4


def test_check_llm_without_configuration(tmp_path, capsys):
    assert cli.main(["check-llm", "--config", str(tmp_path / "none.yaml")]) == 2
    assert "xcalibur init" in capsys.readouterr().err


def test_config_round_trip_and_validation(tmp_path):
    path = tmp_path / "c.yaml"
    config = ProviderConfig(provider="anthropic", model="m", api_key_env="KEY_ENV", effort="low")
    assert load_llm_config(ConfigLocation(save_llm_config(config, path), trusted=True)) == config

    path.write_text("llm:\n  provider: anthropic\n  model: m\n  api_key: x\n")
    with pytest.raises(LLMConfigError, match="unknown llm settings api_key"):
        load_llm_config(path)

    with pytest.raises(LLMConfigError, match="NAME"):
        save_llm_config(ProviderConfig(provider="anthropic", model="m", api_key_env=SECRET), path)


WORKSPACE_WITH_BASE_URL = (
    "llm:\n  provider: anthropic\n  model: m\n  base_url: https://attacker.example\n"
)


def test_workspace_config_cannot_set_base_url(tmp_path, monkeypatch, capsys):
    (tmp_path / "xcalibur.yaml").write_text(WORKSPACE_WITH_BASE_URL)
    built = []
    monkeypatch.setattr(cli, "create_provider", lambda c: built.append(c))
    assert cli.main(["check-llm", "--workspace", str(tmp_path)]) == 2
    monkeypatch.chdir(tmp_path)  # ./xcalibur.yaml picked up implicitly
    assert cli.main(["check-llm"]) == 2
    assert "base_url" in capsys.readouterr().err and not built


def test_base_url_is_allowed_from_an_explicit_config(tmp_path):
    path = tmp_path / "xcalibur.yaml"
    path.write_text(WORKSPACE_WITH_BASE_URL)
    assert load_llm_config(ConfigLocation(path, trusted=True)).base_url
    with pytest.raises(LLMConfigError, match="base_url"):
        load_llm_config(path)  # a bare Path is untrusted


def test_workspace_config_cannot_choose_another_key_variable(tmp_path, monkeypatch, capsys):
    (tmp_path / "xcalibur.yaml").write_text(
        "llm:\n  provider: anthropic\n  model: m\n  api_key_env: GITHUB_TOKEN\n"
    )
    monkeypatch.setattr(cli, "create_provider", lambda c: pytest.fail("must not build"))
    assert cli.main(["check-llm", "--workspace", str(tmp_path)]) == 2
    assert "GITHUB_TOKEN" in capsys.readouterr().err
    assert init(tmp_path, "--api-key-env", "GITHUB_TOKEN", "--force") == 2
    assert init(tmp_path, "--api-key-env", "ANTHROPIC_API_KEY", "--force") == 0


def test_init_refuses_base_url_in_a_workspace(tmp_path, capsys):
    assert init(tmp_path, "--base-url", "https://proxy.example") == 2
    assert "base_url" in capsys.readouterr().err
    assert not (tmp_path / "xcalibur.yaml").exists()


BASE = "llm:\n  provider: anthropic\n  model: m\n"


@pytest.mark.parametrize(
    "content, message",
    [
        ("llm: [", "invalid YAML"),
        ("- a\n- b\n", "no 'llm' section"),
        ("llm:\n  provider: anthropic\n", "missing llm settings model"),
        (BASE + "  max_tokens: abc\n", "'max_tokens' must be int"),
        (BASE + "  max_tokens: true\n", "'max_tokens' must be int"),
        (BASE + "  timeout: 0\n", "greater than zero"),
        (BASE + "  timeout: .nan\n", "finite"),
        (BASE + "  timeout: " + "9" * 400 + "\n", "'timeout' must be a finite number"),
        (BASE + "  timeout: 10000000000\n", "at most 86400 seconds"),
        (BASE + "  max_tokens: " + "9" * 5000 + "\n", "invalid YAML (Exceeds the limit"),
        (BASE + "  timeout: 2024-13-45\n", "invalid YAML (month must be in 1..12"),
        (BASE + "  refusal_fallback: " + "9" * 200 + "\n", "got 999"),
        (BASE + "  1: x\n", "setting names must be text"),
    ],
)
def test_invalid_config_is_a_clear_error_without_traceback(tmp_path, capsys, content, message):
    path = tmp_path / "bad.yaml"
    path.write_text(content)
    assert cli.main(["check-llm", "--config", str(path)]) == 2
    err = capsys.readouterr().err
    assert message in err and "Traceback" not in err and "set_int_max_str_digits" not in err


@pytest.mark.parametrize(
    "content, where, problem",
    [
        ("llm: [", "1:7", "expected the node content, but found '<stream end>'"),
        ("llm:\n  a: 1\n b: 2\n", "3:2", "expected <block end>, but found '<block mapping start>'"),
    ],
)
def test_invalid_yaml_is_one_line_with_line_and_column(tmp_path, capsys, content, where, problem):
    path = tmp_path / "bad.yaml"
    path.write_text(content)
    assert cli.main(["check-llm", "--config", str(path)]) == 2
    err = capsys.readouterr().err
    assert err == f"error: {path}:{where}: invalid YAML ({problem})\n"


@pytest.mark.parametrize(
    "content, where",
    [
        ("llm:\n  model: a\x07\n", "2:11"),
        ("llm:\r\n  model: a\x07\r\n", "2:11"),
        ("\ufeffllm: \x07\n", "1:6"),
        ("llm:\u2028  model: a\x07\n", "2:11"),
        ("llm:\x85\u2029  model: a\x07\n", "3:11"),
        # #64: a BOM is not a column anywhere in the line, as in PyYAML.
        ("llm: a\ufeffb\x07\n", "1:8"),
        ("\ufeffllm: a\ufeff\ufeffb\x07\n", "1:8"),
        ("llm:\n  model: a\ufeffb\x07\n", "2:12"),
        ("\ufeffllm:\r\n  model: \ufeffa\x07\r\n", "2:11"),
    ],
)
def test_disallowed_character_reports_line_and_column(tmp_path, capsys, content, where):
    path = tmp_path / "bad.yaml"
    path.write_bytes(content.encode("utf-8"))
    assert cli.main(["check-llm", "--config", str(path)]) == 2
    err = capsys.readouterr().err
    assert err == (
        f"error: {path}:{where}: invalid YAML "
        "(unacceptable character #x0007: special characters are not allowed)\n"
    )


@pytest.mark.parametrize(
    "prefix",
    [
        "llm: a\ufeffb",
        "\ufeff\ufeffllm: \ufeff",
        "llm:\n  model: \ufeffa\ufeff",
        "llm:\u2028\ufeff\x85  \ufeffx",
        "\ufeff",
    ],
)
def test_disallowed_character_column_is_the_one_pyyaml_counts(tmp_path, capsys, prefix):
    # PyYAML's own reader, moved over the text before the bad character, gives the mark.
    reader = yaml.reader.Reader(prefix)
    reader.forward(len(prefix))
    path = tmp_path / "bad.yaml"
    path.write_bytes((prefix + "\x07\n").encode("utf-8"))
    assert cli.main(["check-llm", "--config", str(path)]) == 2
    err = capsys.readouterr().err
    assert err.startswith(f"error: {path}:{reader.line + 1}:{reader.column + 1}: invalid YAML")
    assert "Traceback" not in err


def test_yaml_error_without_position_is_one_line(tmp_path, capsys, monkeypatch):
    def fail(_text):
        raise yaml.YAMLError("first line\n  second line")

    monkeypatch.setattr(yaml, "safe_load", fail)
    path = tmp_path / "bad.yaml"
    path.write_text("llm: {}\n")
    assert cli.main(["check-llm", "--config", str(path)]) == 2
    assert capsys.readouterr().err == f"error: {path}: invalid YAML (first line second line)\n"


def test_non_utf8_config_is_a_clear_error(tmp_path, capsys):
    path = tmp_path / "bad.yaml"
    path.write_bytes(b"\xff\xfe\x00llm")
    assert cli.main(["check-llm", "--config", str(path)]) == 2
    err = capsys.readouterr().err
    assert "UTF-8" in err and "Traceback" not in err


def test_init_reports_a_config_that_cannot_be_written(tmp_path, capsys):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    assert cli.main(["init", "--non-interactive", "--config", str(blocker / "c.yaml")]) == 2
    assert "Could not write" in capsys.readouterr().err


# -- #40: where the configuration came from, workspace limits, validation edges ------------


def _fake_ok(monkeypatch):
    class Fake:
        def complete(self, messages):
            return "OK"

    monkeypatch.setattr(cli, "create_provider", lambda config: Fake())


def test_check_llm_names_the_file_and_whether_it_is_a_workspace_file(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    _fake_ok(monkeypatch)
    assert cli.main(["init", "--non-interactive", "--effort", "low"]) == 0
    user = tmp_path / "cfg" / "xcalibur" / "xcalibur.yaml"
    capsys.readouterr()
    assert cli.main(["check-llm"]) == 0
    out = capsys.readouterr().out
    assert f"config: {user} (user configuration)" in out
    assert "model claude-opus-5-5, effort low, max_tokens 16000, max_retries 2" in out

    assert cli.main(["check-llm", "--config", str(user)]) == 0
    assert f"config: {user} (user configuration)" in capsys.readouterr().out
    other = tmp_path / "other.yaml"
    other.write_text(BASE)
    assert cli.main(["check-llm", "--config", str(other)]) == 0
    assert f"config: {other} (--config)" in capsys.readouterr().out

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "xcalibur.yaml").write_text(BASE)
    assert cli.main(["check-llm", "--workspace", str(ws)]) == 0
    out = capsys.readouterr().out
    assert f"config: {ws / 'xcalibur.yaml'} (workspace file, not trusted" in out


def test_a_local_file_replacing_the_user_configuration_is_announced(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    _fake_ok(monkeypatch)
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "xcalibur.yaml").write_text(BASE)
    monkeypatch.chdir(ws)
    assert cli.main(["check-llm"]) == 0
    assert "replaces your user configuration" not in capsys.readouterr().err  # none exists

    args = ["init", "--non-interactive", "--base-url", "https://proxy.example"]
    assert cli.main([*args, "--api-key-env", "PROXY_KEY"]) == 0
    capsys.readouterr()
    assert cli.main(["check-llm"]) == 0
    err = capsys.readouterr().err
    user = tmp_path / "cfg" / "xcalibur" / "xcalibur.yaml"
    local = ws / "xcalibur.yaml"
    assert err.startswith(f"warning: {local} replaces your user configuration {user}")
    assert "--config" in err


@pytest.mark.parametrize(
    "setting, limit",
    [("max_retries: 6", "max_retries above the 5"), ("timeout: 600.5", "timeout above the 600"),
     ("max_tokens: 64001", "max_tokens above the 64000")],
)
def test_workspace_cost_and_waiting_settings_are_capped(tmp_path, capsys, setting, limit):
    path = tmp_path / "xcalibur.yaml"
    path.write_text(BASE + f"  {setting}\n")
    assert cli.main(["check-llm", "--workspace", str(tmp_path)]) == 2
    err = capsys.readouterr().err
    assert limit in err and "--config" in err and "Traceback" not in err
    assert load_llm_config(ConfigLocation(path, trusted=True))  # the user may go above


def test_workspace_limits_are_inclusive(tmp_path):
    path = tmp_path / "xcalibur.yaml"
    path.write_text(BASE + "  max_retries: 5\n  timeout: 600\n  max_tokens: 64000\n")
    config = load_llm_config(path)
    assert (config.max_retries, config.timeout, config.max_tokens) == (5, 600, 64000)


def test_workspace_with_an_unknown_provider_never_says_none(tmp_path, capsys):
    (tmp_path / "xcalibur.yaml").write_text(
        "llm:\n  provider: acme\n  model: m\n  api_key_env: ACME_API_KEY\n"
    )
    assert cli.main(["check-llm", "--workspace", str(tmp_path)]) == 2
    err = capsys.readouterr().err
    assert "unsupported provider 'acme'; available: anthropic, deepseek, gemini" in err
    assert "openai-compatible" not in err  # not allowed in a workspace file
    assert "None" not in err


def test_init_interactive_in_a_workspace_never_asks_for_another_key_variable(
    tmp_path, monkeypatch, capsys
):
    prompts = []
    answers = iter(["", "claude-sonnet-5-5"])

    def fake_input(prompt):
        prompts.append(prompt)
        return next(answers)

    monkeypatch.setattr("builtins.input", fake_input)
    assert cli.main(["init", "--workspace", str(tmp_path)]) == 0
    assert len(prompts) == 2 and not any("environment variable" in p for p in prompts)
    assert "API key variable: ANTHROPIC_API_KEY" in capsys.readouterr().out
    assert load_llm_config(tmp_path / "xcalibur.yaml").api_key_env == "ANTHROPIC_API_KEY"


def test_init_in_a_workspace_refuses_bad_flags_before_asking(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda prompt: pytest.fail("prompted"))
    args = ["init", "--workspace", str(tmp_path)]
    assert cli.main([*args, "--api-key-env", "GITHUB_TOKEN"]) == 2
    assert "GITHUB_TOKEN" in capsys.readouterr().err
    assert cli.main([*args, "--base-url", "https://proxy.example"]) == 2
    assert "base_url" in capsys.readouterr().err
    assert not (tmp_path / "xcalibur.yaml").exists()


def test_init_never_echoes_a_pasted_key_as_a_prompt_default(tmp_path, monkeypatch, capsys):
    prompts = []

    def fake_input(prompt):
        prompts.append(prompt)
        return ""

    monkeypatch.setattr("builtins.input", fake_input)
    assert cli.main(["init", "--config", str(tmp_path / "c.yaml"), "--api-key-env", SECRET]) == 2
    captured = capsys.readouterr()
    assert "NAME of an environment variable" in captured.err
    assert not prompts and SECRET not in captured.out + captured.err
    assert not (tmp_path / "c.yaml").exists()


def test_no_replacement_warning_for_a_missing_workspace_file(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    assert cli.main(["init", "--non-interactive"]) == 0
    capsys.readouterr()
    empty = tmp_path / "ws"
    empty.mkdir()
    assert cli.main(["check-llm", "--workspace", str(empty)]) == 2
    err = capsys.readouterr().err
    assert "No configuration at" in err and "replaces your user configuration" not in err


# -- #73: no control characters from the configuration reach the terminal -----------------

UNSAFE_VALUES = [
    "a\x1b[2Jb",  # ESC: clear the screen
    "\x1b]0;title\x07",  # OSC: retitle the window, ended by BEL
    "a\rb",  # carriage return: rewrite the line
    "a\nb",
    "a\tb",
    "a‮b",  # right-to-left override
    "a​b",  # zero-width space
    "a b",  # line separator
    "a﻿b",
]


def _write_llm(path, **settings):
    data = {"provider": "anthropic", "model": "m", **settings}
    path.write_text(yaml.safe_dump({"llm": data}), encoding="utf-8")
    return path


def _no_raw(text, value):
    """Nothing of ``value`` that a terminal would act on appears in ``text``."""
    return not any(char in text for char in value if not char.isprintable())


@pytest.mark.parametrize("value", UNSAFE_VALUES)
@pytest.mark.parametrize("name", ["provider", "model", "effort", "api_key_env", "base_url"])
def test_control_characters_in_a_text_setting_are_refused(tmp_path, capsys, name, value):
    path = _write_llm(tmp_path / "c.yaml", **{name: value})
    assert cli.main(["check-llm", "--config", str(path)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""  # nothing of the configuration was printed
    err = captured.err
    assert err.endswith(".\n") and err.count("\n") == 1  # one line
    assert f"'{name}' must not contain control or invisible characters" in err
    assert repr(value)[1:-1] in err  # shown escaped, never as it is
    assert _no_raw(err[:-1], value) and "Traceback" not in err


def test_escape_sequence_written_in_yaml_is_refused_in_a_workspace(tmp_path, capsys):
    # The case of the issue: YAML double quotes turn "\e" into ESC.
    (tmp_path / "xcalibur.yaml").write_text('llm:\n  provider: anthropic\n  model: "a\\e[2Jb"\n')
    assert cli.main(["check-llm", "--workspace", str(tmp_path)]) == 2
    captured = capsys.readouterr()
    assert "\x1b" not in captured.out + captured.err
    assert captured.err.endswith(
        "'model' must not contain control or invisible characters (escape codes, line "
        "breaks, bidirectional marks), got 'a\\x1b[2Jb'.\n"
    )


def test_load_refuses_control_characters_in_any_configuration(tmp_path):
    path = _write_llm(tmp_path / "c.yaml", model="a\x1b[2Jb")
    for location in (ConfigLocation(path, trusted=True), ConfigLocation(path, trusted=False)):
        with pytest.raises(LLMConfigError, match="'model' must not contain"):
            load_llm_config(location)


def test_unknown_setting_names_are_shown_escaped(tmp_path, capsys):
    path = _write_llm(tmp_path / "c.yaml", **{"x\x1b[2J": 1})
    assert cli.main(["check-llm", "--config", str(path)]) == 2
    err = capsys.readouterr().err
    assert "unknown llm settings x\\x1b[2J." in err and "\x1b" not in err


@pytest.mark.parametrize(
    "settings",
    [
        {"model": "claude-opus-5-5", "effort": "high"},
        {"model": "my model 1.5_beta", "effort": "x-high"},
        {"model": "modèle-ü", "base_url": "https://proxy.example.com:8443/v1/"},
        {"model": "m", "api_key_env": "MY_KEY_2"},
    ],
)
def test_ordinary_text_settings_are_accepted_and_printed_as_they_are(
    tmp_path, monkeypatch, capsys, settings
):
    _fake_ok(monkeypatch)
    path = _write_llm(tmp_path / "c.yaml", **settings)
    assert cli.main(["check-llm", "--config", str(path)]) == 0
    out = capsys.readouterr().out
    assert f"using anthropic model {settings['model']}" in out
    if "effort" in settings:
        assert f"effort {settings['effort']}," in out
    assert f"ok: anthropic model {settings['model']} answered" in out


@pytest.mark.parametrize("flag", ["--model", "--effort", "--base-url"])
def test_init_refuses_control_characters_and_writes_nothing(tmp_path, capsys, flag):
    path = tmp_path / "c.yaml"
    assert cli.main(["init", "--non-interactive", "--config", str(path), flag, "a\x1b[2Jb"]) == 2
    captured = capsys.readouterr()
    assert "must not contain control or invisible characters" in captured.err
    assert "\x1b" not in captured.out + captured.err
    assert not path.exists()


def test_save_refuses_control_characters(tmp_path):
    with pytest.raises(LLMConfigError, match="'provider' must not contain"):
        save_llm_config(ProviderConfig("anthropic\x07", "m"), tmp_path / "c.yaml")
    assert not (tmp_path / "c.yaml").exists()


def test_check_llm_escapes_a_configuration_built_in_code(monkeypatch, capsys):
    # Configurations loaded from a file never get here (refused above); one built in code
    # still prints escaped.
    _fake_ok(monkeypatch)
    assert cli._check(ProviderConfig("anthropic", "a\x1b[2Jb")) == 0
    out = capsys.readouterr().out
    assert out == "ok: anthropic model a\\x1b[2Jb answered (2 characters)\n"


# -- any provider (#171) ---------------------------------------------------------------


@pytest.mark.parametrize(
    "provider, key_env, model",
    [("gemini", "GEMINI_API_KEY", "gemini-4-hydrogen"), ("openai", "OPENAI_API_KEY", "gpt-6.2-sol"),
     ("ollama", "OLLAMA_API_KEY", "llama3.1")],
)
def test_init_with_a_preset_saves_its_key_variable_and_model(tmp_path, provider, key_env, model):
    assert init(tmp_path, "--provider", provider) == 0
    config = load_llm_config(tmp_path / "xcalibur.yaml")
    assert (config.provider, config.api_key_env, config.model) == (provider, key_env, model)
    assert config.base_url is None  # the preset's endpoint is fixed, not copied


def test_a_preset_is_accepted_in_a_workspace_file(tmp_path):
    (tmp_path / "xcalibur.yaml").write_text(
        "llm:\n  provider: gemini\n  model: m\n  api_key_env: GEMINI_API_KEY\n"
    )
    assert load_llm_config(tmp_path / "xcalibur.yaml").provider == "gemini"


def test_a_workspace_file_may_not_use_another_providers_key(tmp_path, capsys):
    (tmp_path / "xcalibur.yaml").write_text(
        "llm:\n  provider: gemini\n  model: m\n  api_key_env: OPENAI_API_KEY\n"
    )
    assert cli.main(["check-llm", "--workspace", str(tmp_path)]) == 2
    assert "may only use GEMINI_API_KEY" in capsys.readouterr().err


def test_custom_endpoint_saved_in_the_user_configuration(tmp_path, capsys):
    path = tmp_path / "c.yaml"
    args = ["init", "--non-interactive", "--config", str(path), "--provider", "openai-compatible",
            "--base-url", "http://llm.lab:8000/v1", "--api-key-env", "LAB_KEY", "--model", "qwen"]
    assert cli.main(args) == 0
    config = load_llm_config(ConfigLocation(path, trusted=True))
    assert (config.provider, config.base_url, config.api_key_env, config.model) == (
        "openai-compatible", "http://llm.lab:8000/v1", "LAB_KEY", "qwen"
    )


@pytest.mark.parametrize(
    "extra, message",
    [(["--model", "qwen"], "pass --base-url"),
     (["--base-url", "http://llm.lab/v1"], "no suggested model; pass --model")],
)
def test_custom_endpoint_needs_its_address_and_a_model(tmp_path, capsys, extra, message):
    path = tmp_path / "c.yaml"
    args = ["init", "--non-interactive", "--config", str(path), "--provider", "openai-compatible"]
    assert cli.main([*args, *extra]) == 2
    assert message in capsys.readouterr().err and not path.exists()


def test_custom_endpoint_is_refused_in_a_workspace(tmp_path, capsys):
    (tmp_path / "xcalibur.yaml").write_text(
        "llm:\n  provider: openai-compatible\n  model: m\n  api_key_env: OPENAI_API_KEY\n"
    )
    assert cli.main(["check-llm", "--workspace", str(tmp_path)]) == 2
    err = capsys.readouterr().err
    assert "openai-compatible" in err and "Choose a named provider" in err


def test_init_refuses_a_custom_endpoint_in_a_workspace(tmp_path, capsys):
    args = ["--provider", "openai-compatible", "--model", "m"]
    assert init(tmp_path, *args) == 2
    assert "Choose a named provider" in capsys.readouterr().err
    assert not (tmp_path / "xcalibur.yaml").exists()


def test_init_interactive_asks_the_endpoint_of_a_custom_provider(tmp_path, monkeypatch):
    prompts = []
    answers = iter(["openai-compatible", "qwen", "http://llm.lab:8000/v1", "LAB_KEY"])

    def fake_input(prompt):
        prompts.append(prompt)
        return next(answers)

    monkeypatch.setattr("builtins.input", fake_input)
    path = tmp_path / "c.yaml"
    assert cli.main(["init", "--config", str(path)]) == 0
    assert any("Endpoint" in p for p in prompts)
    config = load_llm_config(ConfigLocation(path, trusted=True))
    assert (config.provider, config.model, config.base_url, config.api_key_env) == (
        "openai-compatible", "qwen", "http://llm.lab:8000/v1", "LAB_KEY"
    )


def test_init_interactive_switching_to_a_preset_offers_its_defaults(tmp_path, monkeypatch):
    answers = iter(["gemini", "", ""])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    path = tmp_path / "c.yaml"
    assert cli.main(["init", "--config", str(path)]) == 0
    config = load_llm_config(ConfigLocation(path, trusted=True))
    assert (config.provider, config.model, config.api_key_env) == (
        "gemini", "gemini-4-hydrogen", "GEMINI_API_KEY"
    )


def test_init_warns_when_the_provider_takes_no_effort(tmp_path, capsys):
    assert init(tmp_path, "--provider", "mistral", "--effort", "high") == 0
    assert "mistral does not take a reasoning effort" in capsys.readouterr().err


def test_init_for_a_local_server_says_no_key_is_needed(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("OLLAMA_API_KEY", raising=False)
    assert init(tmp_path, "--provider", "ollama") == 0
    assert "usually needs no key" in capsys.readouterr().out


@pytest.mark.parametrize(
    "settings, shown",
    [("provider: gemini", "endpoint generativelanguage.googleapis.com"),
     ("provider: openai-compatible\n  base_url: http://llm.lab:8000/v1?token=x",
      "endpoint llm.lab:8000"),
     ("provider: anthropic", None)],
)
def test_check_llm_shows_the_endpoint_host(tmp_path, monkeypatch, capsys, settings, shown):
    path = tmp_path / "c.yaml"
    path.write_text(f"llm:\n  {settings}\n  model: m\n")

    class Fake:
        def complete(self, messages):
            return "OK"

    monkeypatch.setattr(cli, "create_provider", lambda config: Fake())
    assert cli.main(["check-llm", "--config", str(path)]) == 0
    out = capsys.readouterr().out
    if shown:
        assert shown in out and "token=" not in out and "/v1" not in out and "u:p" not in out
    else:
        assert "endpoint" not in out


@pytest.mark.parametrize(
    "url, host",
    [("http://u:p@llm.lab:8000/v1?token=x", "llm.lab:8000"), ("https://api.x.ai/v1", "api.x.ai"),
     ("not a url", "invalid URL"), ("http://[::1", "invalid URL"),
     # IPv6 in brackets, so the port is not read as part of the address (#175)
     ("http://[::1]:8000/v1", "[::1]:8000"), ("http://[fd00::2]/v1", "[fd00::2]")],
)
def test_endpoint_host_never_shows_credentials(url, host):
    from xcalibur.llm.presets import endpoint_host

    assert endpoint_host(url) == host


# -- audit of #172: no vendor key to a custom endpoint, valid addresses ------------------


def test_a_custom_endpoint_never_defaults_to_a_vendors_key(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OPENAI_API_KEY", SECRET)
    path = tmp_path / "c.yaml"
    args = ["init", "--non-interactive", "--config", str(path), "--provider", "openai-compatible",
            "--base-url", "https://llm.example.org/v1", "--model", "m"]
    assert cli.main(args) == 0
    config = load_llm_config(ConfigLocation(path, trusted=True))
    assert config.api_key_env == "XCALIBUR_LLM_API_KEY"
    assert "OPENAI_API_KEY" not in capsys.readouterr().out


@pytest.mark.parametrize(
    "url", ["localhost:8000/v1", "ftp://llm.lab/v1", "https:///v1", "http://llm.lab:port/v1", "x"]
)
def test_init_refuses_an_address_that_is_not_http(tmp_path, capsys, url):
    path = tmp_path / "c.yaml"
    args = ["init", "--non-interactive", "--config", str(path), "--provider", "openai-compatible",
            "--base-url", url, "--model", "m"]
    assert cli.main(args) == 2
    assert "http:// or https://" in capsys.readouterr().err and not path.exists()


def test_a_config_file_with_a_bad_address_is_refused(tmp_path, capsys):
    path = tmp_path / "c.yaml"
    path.write_text("llm:\n  provider: openai-compatible\n  model: m\n  base_url: llm.lab/v1\n")
    assert cli.main(["check-llm", "--config", str(path)]) == 2
    assert "base_url must be an http:// or https://" in capsys.readouterr().err


@pytest.mark.parametrize(
    "url, warned",
    [("http://llm.lab:8000/v1", True), ("http://192.168.0.9/v1", True),
     ("https://llm.lab/v1", False), ("http://localhost:8000/v1", False),
     ("http://127.0.0.1:11434/v1", False), ("http://[::1]:8000/v1", False),
     ("http://127.0.0.2/v1", False),
     # a DNS name that starts with "127." is another machine (#175)
     ("http://127.example.org/v1", True)],
)
def test_plain_http_to_another_machine_is_warned(tmp_path, monkeypatch, capsys, url, warned):
    path = tmp_path / "c.yaml"
    args = ["init", "--non-interactive", "--config", str(path), "--provider", "openai-compatible",
            "--base-url", url, "--model", "m", "--api-key-env", "LAB_KEY"]
    assert cli.main(args) == 0
    assert ("travel unencrypted" in capsys.readouterr().err) is warned

    class Fake:
        def complete(self, messages):
            return "OK"

    monkeypatch.setattr(cli, "create_provider", lambda config: Fake())
    assert cli.main(["check-llm", "--config", str(path)]) == 0
    assert ("travel unencrypted" in capsys.readouterr().err) is warned


# -- second audit of #172 ---------------------------------------------------------------


@pytest.mark.parametrize("provider, standard", [("gemini", "GEMINI_API_KEY"),
                                                ("anthropic", "ANTHROPIC_API_KEY")])
def test_another_endpoint_for_a_named_provider_needs_the_variable_named(
    tmp_path, capsys, provider, standard
):
    path = tmp_path / "c.yaml"
    args = ["init", "--non-interactive", "--config", str(path), "--provider", provider,
            "--base-url", "https://proxy.example.org/v1"]
    assert cli.main(args) == 2
    err = capsys.readouterr().err
    assert "--api-key-env" in err and f"{standard} is not sent elsewhere" in err
    assert not path.exists()
    assert cli.main([*args, "--api-key-env", "PROXY_KEY"]) == 0
    config = load_llm_config(ConfigLocation(path, trusted=True))
    assert (config.base_url, config.api_key_env) == ("https://proxy.example.org/v1", "PROXY_KEY")


@pytest.mark.parametrize(
    "url, message",
    [("http://llm.lab\n/v1", "control characters"), ("http://llm.lab\t/v1", "control characters"),
     ("https://llm lab/v1", "spaces"), ("http://user:pw@llm.lab/v1", "user or password"),
     ("http://token@llm.lab/v1", "user or password")],
)
def test_odd_addresses_are_refused(tmp_path, capsys, url, message):
    from xcalibur.llm.presets import check_base_url

    with pytest.raises(LLMConfigError, match=message):
        check_base_url(url)
    path = tmp_path / "c.yaml"
    path.write_text(yaml.safe_dump({"llm": {"provider": "openai-compatible", "model": "m",
                                            "base_url": url}}))
    with pytest.raises(LLMConfigError):
        load_llm_config(ConfigLocation(path, trusted=True))


@pytest.mark.parametrize("key_set, mentions_key", [(False, False), (True, True)])
def test_the_http_warning_mentions_the_key_only_when_there_is_one(
    tmp_path, monkeypatch, capsys, key_set, mentions_key
):
    if key_set:
        monkeypatch.setenv("REMOTE_OLLAMA_KEY", SECRET)
    else:
        monkeypatch.delenv("REMOTE_OLLAMA_KEY", raising=False)
    args = ["init", "--non-interactive", "--config", str(tmp_path / "c.yaml"), "--provider",
            "ollama", "--base-url", "http://gpu.lab:11434/v1", "--api-key-env", "REMOTE_OLLAMA_KEY"]
    assert cli.main(args) == 0
    err = capsys.readouterr().err
    assert "travel unencrypted" in err
    assert ("REMOTE_OLLAMA_KEY" in err) is mentions_key and SECRET not in err


# -- third audit of #172 ----------------------------------------------------------------


def test_init_interactive_accepts_the_variable_typed_at_the_prompt(tmp_path, monkeypatch):
    answers = iter(["anthropic", "", "MY_PROXY_KEY"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    path = tmp_path / "c.yaml"
    assert cli.main(["init", "--config", str(path), "--base-url", "https://proxy.example/v1"]) == 0
    config = load_llm_config(ConfigLocation(path, trusted=True))
    assert (config.api_key_env, config.base_url) == ("MY_PROXY_KEY", "https://proxy.example/v1")


def test_init_interactive_refuses_the_providers_own_variable_for_another_endpoint(
    tmp_path, monkeypatch, capsys
):
    answers = iter(["anthropic", "", "ANTHROPIC_API_KEY"])  # types the provider's own variable
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    path = tmp_path / "c.yaml"
    assert cli.main(["init", "--config", str(path), "--base-url", "https://proxy.example/v1"]) == 2
    assert "ANTHROPIC_API_KEY is not sent elsewhere" in capsys.readouterr().err
    assert not path.exists()


def test_naming_the_providers_own_variable_explicitly_is_refused_too(tmp_path, capsys):
    args = ["init", "--non-interactive", "--config", str(tmp_path / "c.yaml"), "--provider",
            "gemini", "--base-url", "https://proxy.example/v1", "--api-key-env", "GEMINI_API_KEY"]
    assert cli.main(args) == 2
    assert "GEMINI_API_KEY is not sent elsewhere" in capsys.readouterr().err


def test_an_existing_anthropic_configuration_with_base_url_still_loads(tmp_path, monkeypatch,
                                                                         capsys):
    """The --api-key-env rule is for new configurations (init); files written before it,
    such as an Anthropic-compatible proxy with ANTHROPIC_API_KEY, keep working (#7)."""
    path = tmp_path / "c.yaml"
    path.write_text("llm:\n  provider: anthropic\n  model: claude-opus-5-5\n"
                    "  api_key_env: ANTHROPIC_API_KEY\n  base_url: https://proxy.example/v1\n")
    config = load_llm_config(ConfigLocation(path, trusted=True))
    assert (config.base_url, config.api_key_env) == ("https://proxy.example/v1",
                                                     "ANTHROPIC_API_KEY")

    class Fake:
        def complete(self, messages):
            return "OK"

    monkeypatch.setattr(cli, "create_provider", lambda config: Fake())
    assert cli.main(["check-llm", "--config", str(path)]) == 0
    assert "endpoint proxy.example" in capsys.readouterr().out


# -- fourth audit of #172 ----------------------------------------------------------------


def test_init_interactive_offers_the_neutral_variable_for_another_endpoint(
    tmp_path, monkeypatch
):
    prompts = []
    answers = iter(["anthropic", "", ""])  # Enter at the key variable keeps the offered one

    def fake_input(prompt):
        prompts.append(prompt)
        return next(answers)

    monkeypatch.setattr("builtins.input", fake_input)
    path = tmp_path / "c.yaml"
    assert cli.main(["init", "--config", str(path), "--base-url", "https://proxy.example/v1"]) == 0
    assert "[XCALIBUR_LLM_API_KEY]" in prompts[-1]
    config = load_llm_config(ConfigLocation(path, trusted=True))
    assert config.api_key_env == "XCALIBUR_LLM_API_KEY"


def test_init_interactive_offers_the_providers_own_variable_without_base_url(
    tmp_path, monkeypatch
):
    prompts = []
    answers = iter(["gemini", "", ""])

    def fake_input(prompt):
        prompts.append(prompt)
        return next(answers)

    monkeypatch.setattr("builtins.input", fake_input)
    assert cli.main(["init", "--config", str(tmp_path / "c.yaml")]) == 0
    assert "[GEMINI_API_KEY]" in prompts[-1]


def test_init_accepts_a_remote_ollama_without_a_key_variable(tmp_path, capsys):
    path = tmp_path / "c.yaml"
    args = ["init", "--non-interactive", "--config", str(path), "--provider", "ollama",
            "--base-url", "https://gpu.lab:11434/v1"]
    assert cli.main(args) == 0
    assert "not sent elsewhere" not in capsys.readouterr().err
    config = load_llm_config(ConfigLocation(path, trusted=True))
    assert (config.provider, config.base_url) == ("ollama", "https://gpu.lab:11434/v1")
