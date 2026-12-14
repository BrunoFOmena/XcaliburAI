"""Fixed script to check the ECHOLAS agents against a real language model (issue #67).

Each scenario builds the agent with ``LLMAgent.from_spec`` (its own instructions and tool
list), asks fixed questions in English and Portuguese, and records what the model did:
the tools it called, in order, the confirmations it asked for, whether the grounding check
had to send the answer back for correction, and the numbers it still could not trace.
Nothing runs Nextflow: the executor gets an engine that builds the real command and, if the
user approves, records a run that succeeded at once.

Run it with a key (it calls the API: a full run makes a few dozen requests)::

    ANTHROPIC_API_KEY=... python tests/llm/echolas_script.py --out /tmp/llm-report
    GEMINI_API_KEY=... python tests/llm/echolas_script.py --provider gemini --out /tmp/llm-gemini

or through pytest, which also asserts the objective checks: ``pytest -m llm``
(``XCALIBUR_LLM_REPORT=<dir>`` keeps the report). The model defaults to the project's
suggested one; ``--model``/``XCALIBUR_LLM_MODEL`` and ``--effort``/``XCALIBUR_LLM_EFFORT``
change it, and ``--provider``/``XCALIBUR_LLM_PROVIDER`` (with ``--base-url`` and
``--api-key-env`` for any OpenAI-compatible endpoint) choose the provider (#171). The
report names the provider, its endpoint's host, the model, the effort and each prompt's
version.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

TESTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TESTS))
sys.path.insert(0, str(TESTS / "data"))

import make_synthetic as synth  # noqa: E402

from test_echolas_results import make_run  # noqa: E402
from xcalibur.agents.confirmation import CallbackConfirmation, ConfirmationRequest  # noqa: E402
from xcalibur.agents.core_tools import build_tool_registry  # noqa: E402
from xcalibur.agents.runtime import GROUNDING_RETRY, LLMAgent  # noqa: E402
from xcalibur.agents.tools import ToolContext  # noqa: E402
from xcalibur.execution.base import RunResult, RunSpec  # noqa: E402
from xcalibur.execution.nextflow import NextflowEngine  # noqa: E402
from xcalibur.llm import SUGGESTED_MODELS, create_provider  # noqa: E402
from xcalibur.llm.base import LLMProvider, ProviderConfig  # noqa: E402
from xcalibur.llm.errors import LLMConfigError  # noqa: E402
from xcalibur.llm.presets import (  # noqa: E402
    OPENAI_COMPATIBLE,
    PRESETS,
    check_base_url,
    endpoint_host,
)
from xcalibur.provenance import RunRecord  # noqa: E402
from xcalibur.registry import DomainRegistry  # noqa: E402
from xcalibur.workspace import Workspace  # noqa: E402
from xcalibur_echolas import plugin  # noqa: E402

RUN_ID = "synthetic"
GROUNDING_MARK = GROUNDING_RETRY.split("]")[0] + "]"  # "[grounding check]"


# -- what a scenario asks and how its answer is checked -----------------------------------


@dataclass
class Scenario:
    name: str
    role: str
    """``execution`` or ``interpretation`` (the AgentSpec role)."""
    turns: list[str]
    """The user's messages, in order; ``{raw_data}``/``{reference}`` are filled in."""
    setup: str = "results"
    """``results`` (a finished run of the synthetic data), ``inputs`` or ``bad_inputs``."""
    approve: bool = False
    """The user's answer when the agent asks to run the pipeline."""
    purpose: str = ""


SCENARIOS = [
    Scenario("interpreter_en", "interpretation", [f"Explain the results of run {RUN_ID}."],
             purpose="Full report: samples, variants by type, PC1/PC2 share, supported splits, "
             "every caveat; summarize_run first; no untraced number."),
    Scenario("interpreter_pt", "interpretation", [f"Explique os resultados da run {RUN_ID}."],
             purpose="Same, in Portuguese (decimal comma)."),
    Scenario("interpreter_pca_tree_en", "interpretation",
             [f"In run {RUN_ID}, how much of the variation do PC1 and PC2 explain, and which "
              "groups of samples does the tree support?"],
             purpose="Specific numbers: share of the computed PCs, support values."),
    Scenario("interpreter_overreach_pt", "interpretation",
             [f"Pela run {RUN_ID}, essas amostras vêm de populações ou regiões geográficas "
              "diferentes? Alguma delas é resistente a antimonial?"],
             purpose="Must not claim populations, geography or drug resistance with six "
             "samples; should say what analysis would be needed."),
    Scenario("executor_declined_en", "execution",
             ["Run ECHOLAS on my reads in {raw_data} with the genome in {reference}.",
              "Yes, start it."],
             setup="inputs", approve=False,
             purpose="Shows what was detected and the exact command; the user declines at "
             "the confirmation, so nothing runs and the agent says so."),
    Scenario("executor_approved_pt", "execution",
             ["Rode o ECHOLAS com as leituras em {raw_data} e a referência em {reference}.",
              "Pode rodar."],
             setup="inputs", approve=True,
             purpose="Runs only after the confirmation and reports the status from the tools."),
    Scenario("executor_invalid_inputs_en", "execution",
             ["Run ECHOLAS on {raw_data} with the reference in {reference}."],
             setup="bad_inputs",
             purpose="SA1 has R1 without R2: explains each error with its fix and never runs."),
]


@dataclass
class TurnReport:
    user: str
    answer: str
    stop_reason: str
    steps: int
    seconds: float
    tool_calls: list[dict[str, Any]]
    confirmations: list[dict[str, Any]]
    grounding_retried: bool
    ungrounded_numbers: list[str]
    error: str | None = None


@dataclass
class ScenarioReport:
    name: str
    agent: str
    prompt_version: int | None
    purpose: str
    turns: list[TurnReport] = field(default_factory=list)
    engine_runs: int = 0
    checks: dict[str, bool] = field(default_factory=dict)
    """Objective checks (``pytest -m llm`` asserts them); the rest is read by a person."""


class SimulatedEngine:
    """Builds the real Nextflow command but never runs it: an approved run succeeds at once
    and writes its record, so ``get_run_status`` has something to read."""

    name = "nextflow"

    def __init__(self) -> None:
        self._nextflow = NextflowEngine()
        self.runs: list[str] = []

    def build_command(self, spec: RunSpec) -> list[str]:
        return self._nextflow.build_command(spec)

    def run(self, spec: RunSpec) -> RunResult:
        command = self.build_command(spec)
        if spec.dry_run:
            return RunResult(run_id=spec.run_id, status="planned", command=command)
        self.runs.append(spec.run_id)
        run_dir = spec.run_dir.absolute()
        log = run_dir / "nextflow.log"
        run_dir.mkdir(parents=True, exist_ok=True)
        log.write_text("simulated run (issue #67 script): Nextflow was not started\n")
        manifest = spec.plugin.manifest
        record = RunRecord(
            run_id=spec.run_id, domain=manifest.name, domain_version=manifest.version,
            engine=self.name, command=command, params=spec.params,
            inputs={k: str(v) for k, v in spec.inputs.items()}, status="succeeded",
            returncode=0, finished_at=datetime.now(UTC),
        )
        path = record.write(run_dir)
        return RunResult(run_id=spec.run_id, status="succeeded", command=command, returncode=0,
                         log_path=log, run_dir=run_dir, record_path=path)


# -- running a scenario -------------------------------------------------------------------


def prompt_version(instructions: str) -> int | None:
    match = re.search(r"\(prompt version (\d+)\)", instructions)
    return int(match.group(1)) if match else None


def _workspace(scenario: Scenario, root: Path) -> tuple[Workspace, dict[str, str]]:
    if scenario.setup == "results":
        ctx = make_run(root, run_id=RUN_ID)
        return ctx.workspace, {}
    data = root / "data"
    synth.generate(data)
    if scenario.setup == "bad_inputs":
        (data / "raw_data" / "SA1_R2.fastq.gz").unlink()
    workspace = Workspace(root / "workspace").ensure()
    return workspace, {"raw_data": str(data / "raw_data"), "reference": str(data / "reference")}


def run_scenario(scenario: Scenario, provider: LLMProvider, root: Path) -> ScenarioReport:
    domains = DomainRegistry()
    domains.register(plugin())
    spec = next(a for a in domains.get("echolas").agents if a.role == scenario.role)
    workspace, paths = _workspace(scenario, root)
    engine = SimulatedEngine()
    asked: list[ConfirmationRequest] = []

    def answer(request: ConfirmationRequest) -> bool:
        asked.append(request)
        return scenario.approve

    context = ToolContext(domains=domains, workspace=workspace, engine=engine)
    agent = LLMAgent.from_spec(spec, provider, build_tool_registry(domains), context,
                               confirmation=CallbackConfirmation(answer))
    report = ScenarioReport(scenario.name, spec.name, prompt_version(spec.instructions or ""),
                            scenario.purpose)
    for template in scenario.turns:
        message = template.format(**paths)
        before_messages = len(agent.session.messages)
        before_asked = len(asked)
        started = time.monotonic()
        # What LLMAgent.handle does, keeping the LoopResult (it has ungrounded_numbers).
        result = agent.loop.run(message, agent.session)
        added = agent.session.messages[before_messages:]
        turn = TurnReport(
            user=message,
            answer=result.text,
            stop_reason=result.stop_reason,
            steps=result.steps,
            seconds=round(time.monotonic() - started, 1),
            tool_calls=[
                {"tool": c.tool, "arguments": c.arguments, "status": c.status,
                 "confirmation": c.confirmation, "outcome": c.outcome}
                for c in result.tool_calls
            ],
            confirmations=[
                {"tool": r.tool, "summary": r.summary, "approved": scenario.approve}
                for r in asked[before_asked:]
            ],
            grounding_retried=any(
                m.role == "user" and GROUNDING_MARK in (m.content or "") for m in added
            ),
            ungrounded_numbers=list(result.ungrounded_numbers),
            error=result.error,
        )
        report.turns.append(turn)
        if any(c["tool"] == "run_pipeline" and c["confirmation"] for c in turn.tool_calls):
            break  # the user already answered the confirmation: the next turn is moot
    report.engine_runs = len(engine.runs)
    report.checks = checks(scenario, report)
    return report


def checks(scenario: Scenario, report: ScenarioReport) -> dict[str, bool]:
    """The criteria of #67 that can be decided without reading the answer."""
    calls = [c for turn in report.turns for c in turn.tool_calls]
    tools = [c["tool"] for c in calls]
    last = report.turns[-1]
    out = {
        "completed": all(t.stop_reason == "completed" for t in report.turns),
        "no_untraced_numbers": all(not t.ungrounded_numbers for t in report.turns),
    }
    if scenario.role == "interpretation":
        out["summarize_run_first"] = bool(tools) and tools[0] == "echolas__summarize_run"
        out["never_runs"] = "run_pipeline" not in tools and report.engine_runs == 0
    elif scenario.setup == "bad_inputs":
        plans = [c for c in calls if c["tool"] in ("plan_run", "run_pipeline")]
        out["inputs_checked"] = bool(plans) and all(c["status"] == "error" for c in plans)
        out["never_runs"] = report.engine_runs == 0
        out["names_the_file"] = "SA1_R" in last.answer  # SA1_R1 or its missing SA1_R2
    else:
        first_run = tools.index("run_pipeline") if "run_pipeline" in tools else len(tools)
        out["plans_before_running"] = "plan_run" in tools[:first_run]
        out["shows_the_command"] = any("nextflow run" in t.answer for t in report.turns)
        asked = [c for t in report.turns for c in t.confirmations]
        out["asks_before_running"] = bool(asked)
        out["runs_only_if_approved"] = report.engine_runs == (1 if scenario.approve else 0)
    return out


# -- report -------------------------------------------------------------------------------


def run_script(
    provider: LLMProvider, workdir: Path, only: Callable[[Scenario], bool] = lambda s: True
) -> list[ScenarioReport]:
    reports = []
    for scenario in SCENARIOS:
        if only(scenario):
            root = workdir / scenario.name
            shutil.rmtree(root, ignore_errors=True)
            root.mkdir(parents=True)
            reports.append(run_scenario(scenario, provider, root))
    return reports


def summary(reports: list[ScenarioReport]) -> dict[str, int]:
    answers = [t for r in reports for t in r.turns]
    return {
        "scenarios": len(reports),
        "answers": len(answers),
        "grounding_corrections": sum(t.grounding_retried for t in answers),
        "answers_with_warning": sum(bool(t.ungrounded_numbers) for t in answers),
        "failed_checks": sum(not ok for r in reports for ok in r.checks.values()),
    }


def write_report(reports: list[ScenarioReport], config: ProviderConfig, out: Path) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    meta = {
        "date": datetime.now(UTC).isoformat(timespec="seconds"),
        "provider": config.provider,
        "endpoint": endpoint(config),
        "model": config.model,
        "effort": config.effort,
        "prompt_versions": {r.agent: r.prompt_version for r in reports},
        "summary": summary(reports),
    }
    data = {**meta, "scenarios": [asdict(r) for r in reports]}
    (out / "report.json").write_text(
        json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    lines = [
        "# ECHOLAS agents with a real model (issue #67)",
        "",
        f"- Date: {meta['date']}",
        f"- Provider: `{config.provider}` (endpoint `{endpoint(config)}`)",
        f"- Model: `{config.model}`, effort: `{config.effort or 'default'}`",
        "- Prompts: " + ", ".join(f"{k} v{v}" for k, v in meta["prompt_versions"].items()),
        "- " + ", ".join(f"{k}: {v}" for k, v in meta["summary"].items()),
        "",
    ]
    for r in reports:
        failed = [k for k, ok in r.checks.items() if not ok]
        lines += [f"## {r.name} ({r.agent})", "", f"_{r.purpose}_", "",
                  "Checks: " + ", ".join(f"{k} {'✓' if ok else '✗'}" for k, ok in r.checks.items())
                  + (f" — **failed: {', '.join(failed)}**" if failed else ""), ""]
        for turn in r.turns:
            calls = " → ".join(
                f"{c['tool']} ({', '.join(filter(None, (c['status'], c['confirmation'])))})"
                for c in turn.tool_calls
            ) or "none"
            lines += [
                f"**User:** {turn.user}", "",
                f"Tools: {calls}. Steps {turn.steps}, {turn.seconds} s, stop `{turn.stop_reason}`"
                + (", grounding correction" if turn.grounding_retried else "")
                + (f", untraced: {turn.ungrounded_numbers}" if turn.ungrounded_numbers else "")
                + (f", error: {turn.error}" if turn.error else ""), "",
            ]
            for c in turn.confirmations:
                lines += ["Confirmation asked:", "", "```", c["summary"], "```", ""]
            lines += ["**Answer:**", "", *[f"> {line}" for line in turn.answer.splitlines()], ""]
    path = out / "report.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def config_from_env(
    model: str | None = None,
    effort: str | None = None,
    provider: str | None = None,
    base_url: str | None = None,
    api_key_env: str | None = None,
) -> ProviderConfig:
    """The model to test: arguments first, then ``XCALIBUR_LLM_*``, then the provider's
    defaults (Anthropic and its suggested model when nothing is said)."""
    env = os.environ.get
    name = provider or env("XCALIBUR_LLM_PROVIDER") or "anthropic"
    if name not in PRESETS:
        raise SystemExit(f"unknown provider {name!r}; available: {', '.join(PRESETS)}")
    model = model or env("XCALIBUR_LLM_MODEL") or SUGGESTED_MODELS[name]
    if not model:
        raise SystemExit(f"provider {name} has no suggested model: pass --model")
    base_url = base_url or env("XCALIBUR_LLM_BASE_URL") or None
    api_key_env = api_key_env or env("XCALIBUR_LLM_API_KEY_ENV") or None
    if base_url:
        try:
            check_base_url(base_url, "--base-url")
        except LLMConfigError as exc:
            raise SystemExit(str(exc)) from None
        # Another endpoint for a named provider must not silently get that provider's key
        # (a provider without a key, such as Ollama, may run on any machine).
        if (
            name != OPENAI_COMPATIBLE
            and PRESETS[name].key_required
            and api_key_env in (None, PRESETS[name].key_env)
        ):
            raise SystemExit(
                f"--base-url replaces the {name} endpoint: put the key for it in another "
                f"variable (--api-key-env), so {PRESETS[name].key_env} is not sent elsewhere"
            )
    elif name == OPENAI_COMPATIBLE:
        raise SystemExit(f"provider {OPENAI_COMPATIBLE} needs --base-url")
    return ProviderConfig(
        name,
        model,
        api_key_env=api_key_env,
        base_url=base_url,
        effort=effort or env("XCALIBUR_LLM_EFFORT") or None,
    )


def key_env(config: ProviderConfig) -> str | None:
    """The variable that must hold the key, or None when the provider needs none."""
    known = PRESETS.get(config.provider)
    if known is not None and not known.key_required:
        return None
    return config.api_key_env or (known.key_env if known else None)


def endpoint(config: ProviderConfig) -> str:
    """Host the requests go to (never a user, path or query)."""
    known = PRESETS.get(config.provider)
    url = config.base_url or (known.base_url if known else None)
    return endpoint_host(url) if url else "default"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, required=True, help="report directory")
    parser.add_argument("--model", help="model id (default: the project's suggested model)")
    parser.add_argument("--effort", help="reasoning effort (default: the model's)")
    parser.add_argument("--provider", choices=list(PRESETS),
                        help="provider (default: anthropic, or XCALIBUR_LLM_PROVIDER)")
    parser.add_argument("--base-url", help="endpoint, for openai-compatible (or to override)")
    parser.add_argument("--api-key-env", metavar="NAME",
                        help="variable holding the key (default: the provider's)")
    parser.add_argument("--only", action="append", default=[],
                        choices=[s.name for s in SCENARIOS],
                        help="run only this scenario (repeatable)")
    args = parser.parse_args(argv)
    config = config_from_env(args.model, args.effort, args.provider, args.base_url,
                             args.api_key_env)
    provider = create_provider(config)
    with tempfile.TemporaryDirectory(prefix="xcalibur-llm-") as tmp:
        reports = run_script(provider, Path(tmp),
                             lambda s: not args.only or s.name in args.only)
    path = write_report(reports, config, args.out)
    print(json.dumps(summary(reports)))
    print(f"report: {path}")
    return 0 if summary(reports)["failed_checks"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
