<div align="center">
  <img alt="XcaliburAI Banner" src="docs/assets/banner.svg" width="760">
</div>

<br/>

<div align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-AGPL--3.0-cc2c18?style=for-the-badge" alt="License"></a>
  <a href="CHANGELOG.md"><img src="https://img.shields.io/badge/version-0.0.0-e84d3a?style=for-the-badge" alt="Version"></a>
  <img src="https://img.shields.io/badge/status-pre--alpha-050505?style=for-the-badge&labelColor=cc2c18" alt="Status">
  <img src="https://img.shields.io/badge/python-3.11%2B-050505?style=for-the-badge&labelColor=e45c47" alt="Python">
  <a href="https://github.com/BrunoFOmena/XcaliburAI/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/BrunoFOmena/XcaliburAI/ci.yml?branch=main&style=for-the-badge&label=CI&labelColor=cc2c18&color=050505" alt="CI"></a>
</div>

<br/>

---

> **Status: pre-alpha (v0.0.0).** The core skeleton and the ECHOLAS domain contract exist; the pipeline itself and the LLM-driven agents are still being built. Nothing here is ready for production analysis.

# Quickstart

**1. Install (development):**
```bash
git clone https://github.com/BrunoFOmena/XcaliburAI.git && cd XcaliburAI
python -m venv .venv && source .venv/bin/activate
pip install -e . -e packages/xcalibur-echolas
```

**2. See what is installed:**
```bash
xcalibur version
xcalibur domains
```

**3. Plan a run (validates parameters, prints the workflow command, executes nothing):**
```bash
xcalibur plan echolas -i raw_data=./raw_data -i reference=./reference
```

**4. Configure your LLM provider (optional; needed by the upcoming agents):**
```bash
pip install -e ".[anthropic]"         # or ".[openai]" for every other provider
export ANTHROPIC_API_KEY=...          # the key stays in the environment, never in a file
xcalibur init                         # asks provider, model and the NAME of the key variable
xcalibur check-llm                    # sends a tiny test message and reports the result
```
For scripts and CI: `xcalibur init --non-interactive --model claude-opus-5-5 --api-key-env ANTHROPIC_API_KEY`.

Any provider with an API key works. `anthropic` has its own adapter; the others speak the OpenAI *Chat Completions* format (extra `openai`), with the endpoint and key variable already set:

| `--provider` | Key variable | Suggested model |
|---|---|---|
| `anthropic` | `ANTHROPIC_API_KEY` | `claude-opus-5-5` |
| `openai` | `OPENAI_API_KEY` | `gpt-6.2-sol` |
| `gemini` | `GEMINI_API_KEY` | `gemini-4-hydrogen` |
| `mistral` | `MISTRAL_API_KEY` | `mistral-large-4-0` |
| `groq` | `GROQ_API_KEY` | `llama-3.3-70b-versatile` |
| `deepseek` | `DEEPSEEK_API_KEY` | `deepseek-flash` |
| `xai` | `XAI_API_KEY` | `grok-4.7` |
| `openrouter` | `OPENROUTER_API_KEY` | `~openai/gpt-sol-latest` |
| `ollama` (local, no key) | `OLLAMA_API_KEY` | `llama3.1` |
| `openai-compatible` | `XCALIBUR_LLM_API_KEY`, or any with `--api-key-env` | any (`--model`) |

```bash
export GEMINI_API_KEY=...
xcalibur init --non-interactive --provider gemini
# any other compatible endpoint (LM Studio, vLLM, a gateway such as LiteLLM Proxy):
xcalibur init --non-interactive --provider openai-compatible \
  --base-url http://localhost:8000/v1 --api-key-env MY_LLM_KEY --model my-model
```
Suggested models change as providers release new ones; pass `--model` with any model your key can use. `--effort` is sent only to providers that take a reasoning effort (Anthropic, OpenAI, Gemini, Ollama, custom endpoints). Providers without API keys (Bedrock or Vertex AI with cloud credentials) are reached through a compatible gateway with `openai-compatible`. A custom endpoint never gets a vendor's key by default: its variable is `XCALIBUR_LLM_API_KEY` (the key itself; export it like the others) unless you name another, and pointing a named provider at another address (`--provider gemini --base-url https://my-proxy/v1`) needs another variable for the key too (`--api-key-env`, or at the prompt, which then offers `XCALIBUR_LLM_API_KEY`), so that provider's own key is never sent elsewhere. Ollama needs no key, so `--provider ollama --base-url https://gpu.lan:11434/v1` reaches an Ollama on another machine as it is. `--base-url` must be an `http://` or `https://` address without spaces or a `user:password@` part, and `init` and `check-llm` warn when plain `http` reaches another machine, since the requests (and the key, if any) would travel unencrypted.
The configuration is saved in `~/.config/xcalibur/xcalibur.yaml` (or `<workspace>/xcalibur.yaml` with `--workspace`).
It is read from `--config PATH`, then `--workspace DIR`, then `./xcalibur.yaml` if present, then the user file.
A workspace file cannot set `base_url` (so it cannot use `openai-compatible`; the named providers have a fixed endpoint) nor a key variable other than the provider's standard one (a cloned repository could otherwise send your key elsewhere, or another secret as the key). Its cost and waiting settings are capped: `max_tokens` ≤ 64000, `max_retries` ≤ 5, `timeout` ≤ 600 s (above that, set them in your user configuration or pass `--config`); `timeout` is at most 86400 s in any configuration. A workspace file replaces the user configuration as a whole, so `check-llm` and `chat` warn when one does. `xcalibur check-llm` prints the file in use, whether it is a workspace file, and the model and limits it will use; `/status` in the chat shows the file too.

**The goal** is to replace step 3 with a conversation:
```text
> Run the pipeline on my samples against the M2904 reference, show the population
  structure, and tell me which clade my new sample belongs to.
```

<br/>

# CLI Reference

```bash
xcalibur                                  # show help (also: xcalibur <command> -h)
xcalibur version                          # print the version
xcalibur domains                          # list installed domain packages
xcalibur init [--provider P] [--model M] [--api-key-env NAME] [--base-url URL] [--effort E]
              [--config FILE | --workspace DIR] [--non-interactive] [--force] [--check]
                                          # configure the LLM provider (no secrets saved)
xcalibur check-llm [--config FILE | --workspace DIR]
                                          # test the configured provider

xcalibur chat [--config FILE] [--workspace DIR] [--yes] [--max-steps N] [--json]
                                          # talk to the assistant; it plans, asks, runs, explains
xcalibur run <domain> -p KEY=VALUE -i NAME=PATH [--run-id ID] [--resume] [--profile NAME] [--json]
                                          # validate and run without the LLM, with provenance
xcalibur run <domain> ... --dry-run       # only plan (same as: xcalibur plan <domain> ...)
xcalibur plan <domain> -p KEY=VALUE -i NAME=PATH
                                          # validate and show the exact command; nothing runs
```

**`xcalibur chat`** opens a session with the configured LLM (`xcalibur init` first). The assistant uses tools to list domains, plan a run and read results. Before anything runs it shows the domain, every parameter, the inputs, the run directory and the exact command, and asks `Run it? [y/N]`; the default is always to ask, and only `--yes` (for automation) skips the question. Session commands: `/help`, `/status` (provider, model, workspace, what this session did), `/runs` (runs in the workspace and their status), `/exit` (or Ctrl+D). Ctrl+C during an answer stops only that answer and keeps the session; at an empty prompt it leaves the chat (exit code 130). Text from the model (parameters, inputs, the command, the answer) is shown with control characters escaped (`\x1b`, `\r`, ...), so it cannot hide part of the command you approve. In the confirmation a backslash is shown doubled (a path `a\b` reads `a\\b`), so a literal `\x1b` typed as text never looks like an escaped control character; the command that runs has the single backslash. In the assistant's answer backslashes are left as written. Every tool call is recorded in `<workspace>/sessions/<id>/audit.jsonl`. With `--json`, each answer is printed as one JSON object per line (prompts go to stderr); each entry of its `tool_calls` carries `outcome` (the `run_id` and `status` of a run) when the tool returned them. `--max-steps N` limits model calls per answer (default 8). `--config FILE` picks the LLM configuration (default: `<workspace>/xcalibur.yaml` if present, else the user configuration). After a run, the tool line shows the run's own status (`✗ run_pipeline: run c1 failed`). The conversation is not saved for later resumption yet.

**`xcalibur run`** is the deterministic path for scripts and CI: no LLM, the same validation the assistant uses, and provenance in `<workspace>/runs/<run_id>/` (`run-<id>.json`, or `run-<id>.attempt-<n>.json` for later attempts, `nextflow.log`, `nextflow_report.html`). The record lists the software the tasks used under `software`: each tool's version (`tools`), per process the conda packages or the container, and for containers the image id, digests and tool list. The workflow log is streamed to stderr while it runs; the result goes to stdout. `--json` prints `run_id`, `status`, `returncode`, `command`, `run_dir`, `log_path`, `record_path` and the files found for each declared output. An existing `--run-id` is refused unless `--resume` is given. Nextflow is checked before anything is printed or created, so without it `run` exits 1 and leaves the workspace untouched. Without `--run-id` an id is generated, and it is part of the command (`-with-report runs/<id>/...`): `plan` prints it on stderr, and passing `--run-id` is what makes a plan reproducible. `--profile NAME` picks a workflow profile (comma-separated), overriding the domain default.

`init` options: `--provider`, `--model`, `--api-key-env NAME` (the variable holding the key, never the key), `--base-url`, `--effort`, `--config FILE` or `--workspace DIR` (save in `<workspace>/xcalibur.yaml`; default: the user configuration), `--non-interactive`, `--force` (overwrite), `--check` (test after saving). `check-llm` reads the same `--config`/`--workspace`.

Common options: `--workspace DIR` (default: the current directory), `--nextflow PATH` (the Nextflow executable), `--no-color` (or `NO_COLOR=1`; colour is also off when the output is not a terminal).

| Exit code | Meaning |
|---|---|
| `0` | Success |
| `1` | The run failed or was cancelled (Ctrl+C or SIGTERM while Nextflow runs cancels the run), Nextflow is missing, or an unexpected error |
| `2` | Wrong usage or invalid parameters/inputs (nothing ran) |
| `130` | Interrupted: Ctrl+C outside a run, or a Ctrl+C or SIGTERM that arrived after Nextflow had already ended on its own, while xcalibur was finishing the run (the run keeps its real status, printed as usual; with `--json` it carries `"interrupted": "SIGINT"` or `"SIGTERM"`). A Ctrl+C while the outputs are listed afterwards also exits 130 with the run reported; a SIGTERM then ends the process with the system's default (143), the record already written |

Errors are one line on stderr, never a traceback (`XCALIBUR_DEBUG=1` shows it). With `--json`, every error (usage errors included) is also printed on stdout as `{"status": "error", "error": {"type": ..., "message": ...}}`, with the same exit code.

<br/>

# 🧠 Architecture

XcaliburAI is a multi-agent system built as a **small core plus domain packages**. The core knows nothing about any specific domain; a domain is a package that plugs in through a Python entry point.

* **Supervisor:** routes each message to the right domain and agent.
* **Domain registry:** discovers installed packages through the `xcalibur.domains` entry point.
* **Manifest validator:** every domain declares its inputs, parameters, ranges, and safe defaults. Requests are validated *before* anything runs, so an agent cannot silently pass bad parameters.
* **Execution layer:** one adapter per workflow engine (Nextflow first). Agents ask to "run this package with these parameters"; they never build shell commands.
* **Provenance:** versions, parameters, and the exact command are recorded for every run.
* **Local-first:** data stays in the workspace on your machine. You bring your own LLM provider; keys are read from environment variables and never stored.

<div align="center">
  <img alt="Core Architecture" src="docs/assets/architecture-core.svg" width="88%">
</div>

<br/>

More detail in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). The architecture pattern is inspired by [Lobster AI](https://github.com/the-omics-os/lobster); XcaliburAI is an independent implementation and **shares no code** with it.

<br/>

# 🧬 Domains

| Order | Domain | Scope | Status |
|---|---|---|---|
| 1 | **ECHOLAS** | *Leishmania* population genomics from short reads | 🔴 in progress |
| 2 | Human & clinical variants | WGS/WES, annotation, prioritization | ⚪ proposed |
| 3 | Bulk RNA-seq | Quantification, differential expression, enrichment | ⚪ proposed |
| 4 | Metagenomics & microbiome | Taxonomic and functional profiling | ⚪ proposed |

### ECHOLAS (current scope)

*Evolutionary Comparison and Hierarchical Organization on Leishmania Analysis.* Adaptive QC and trimming → alignment → joint variant calling → filtering → PCA and maximum-likelihood phylogeny, plus diversity, Fst, and clade divergence. It originates from [MCamposDA/ECHOLAS](https://github.com/MCamposDA/ECHOLAS), authored by a cofounder. The pipeline is included in [`packages/xcalibur-echolas`](packages/xcalibur-echolas) under its original MIT License ([notice](packages/xcalibur-echolas/src/xcalibur_echolas/workflow/NOTICE.md)).

### Expansion principles

- **Depth before breadth:** a new domain starts only when the previous one is solid.
- **Own implementation first.** [nf-core](https://nf-co.re) pipelines may serve as a starting point for future domains through a generic adapter, but our preference is implementing pipelines and agents ourselves.
- Adding a domain means adding a package. The core does not change. See [docs/DOMAIN_PACKAGES.md](docs/DOMAIN_PACKAGES.md).

<br/>

# 🛠️ Build Your Own Domain

A domain package is a small Python package with a `manifest.yaml`, its workflow, and its agents, registered like this:

```toml
[project.entry-points."xcalibur.domains"]
echolas = "xcalibur_echolas:plugin"
```

[`packages/xcalibur-echolas`](packages/xcalibur-echolas) is the reference example.

<br/>

# FAQ

<details>
<summary><b>Why agents over workflow engines instead of agents that call libraries?</b></summary>

Genomics pipelines are heavy, containerized, and need to be reproducible. Putting the agent *in front of* a workflow engine keeps the rigor of the pipeline while removing the expertise barrier of configuring and interpreting it.
</details>

<details>
<summary><b>Which LLMs can I use?</b></summary>

The core defines a provider-agnostic interface ([`xcalibur/llm`](src/xcalibur/llm/base.py)). Concrete providers arrive with the agent layer.
</details>

<details>
<summary><b>Can the agent break my data or invent parameters?</b></summary>

Parameters are validated against the domain manifest (types, ranges, choices, unknown keys rejected) before execution, and every run writes a provenance record. Treat results as plausible-but-verify until the project leaves pre-alpha.
</details>

<details>
<summary><b>How do I contribute?</b></summary>

Read [CONTRIBUTING.md](CONTRIBUTING.md). Pull requests always target `homolog`; `main` receives a PR from `homolog`, merged with a merge commit.
</details>

<details>
<summary><b>Which operating systems are supported?</b></summary>

Running workflows is supported on **Linux and macOS** only, as Nextflow itself. On Windows, use WSL: there `xcalibur run` and the assistant refuse to execute with a clear error, while `xcalibur plan` and `--dry-run` still work. Ctrl+C (SIGINT) or SIGTERM at any point of a run stops Nextflow and every process it started, marks the run `cancelled` and still writes `run-<id>.json`; pressing Ctrl+C again does not interrupt that cleanup. A Ctrl+C (or SIGTERM) that arrives after Nextflow has already ended on its own (while xcalibur finishes the run) does not change the run's status, which is recorded as it was, but it is not lost: `xcalibur run` still reports the run (with `--json`, its JSON with an `interrupted` field) and exits 130, the run log notes the late interruption, and in `xcalibur chat` the model and `audit.jsonl` (`outcome`) get the run's real status. Processes Nextflow leaves behind when it exits (for example a conda environment still being built after a failure) are stopped too.
</details>

<details>
<summary><b>What does cancelling a run not cover?</b></summary>

- **Containers started outside the run's process group.** Docker and Podman run a task's container outside the run's process group (under `dockerd`, or under `conmon`, which Podman starts in a session of its own even without its service), so xcalibur cannot stop it directly. Nextflow stops its task containers when it gets SIGTERM, but if it has to be killed (it did not exit within 10 s) a container can keep running: check `docker ps` (or `podman ps`, when Podman stands in for Docker) after cancelling a `-profile docker` run. This was already the case before cancellation became robust (#20).
- **A stop request while the engine version is read.** Before a run starts, xcalibur runs `nextflow -version` (a JVM start-up) with the cancel handler already installed. A Ctrl+C in the terminal also stops that command, so it returns at once; a signal sent only to xcalibur (`kill`, `docker stop`, a supervisor's SIGTERM) is honoured when the command returns (at most 30 s). Either way the run ends `cancelled` without starting Nextflow.
- **Zombies.** On Linux, processes of the run that already exited but were not reaped do not make xcalibur wait (a process whose main thread exited while other threads run still counts as running and is stopped). When xcalibur runs as PID 1 in a container, nothing reaps them: start the container with an init (`docker run --init`, or tini). On macOS they count until launchd reaps them, so the end of a run may wait up to 5 s.
- **A late stop request does not shorten the end of a run.** After Nextflow ended on its own, a Ctrl+C does not cut the reading of tool versions (at most 120 s) or the sweep of leftover processes (at most 5 s): both finish so the record is complete, and the interruption is reported right after.
- **Threads.** Signals cancel a run only when `NextflowEngine.run` is called from the main thread; code that runs workflows in other threads has to stop them itself.
- **Disk space.** With the default (conda) profile each run builds its tool environments under the run's `work/` directory, unless `NXF_CONDA_CACHEDIR` points to a shared cache: keep a few GB free in the workspace (a 3.9 GB `/tmp` on tmpfs filled up during one ECHOLAS run).
</details>

<br/>

# 🌿 Branching & Versioning

```
work branch ──PR──▶ homolog ──(merge + test)──▶ PR ──▶ main
```

- `homolog` is the integration and testing branch. Every work branch opens its PR against `homolog`: approve → merge → test.
- `main` is the stable, released line. It only receives PRs from `homolog`, merged with a merge commit; CI rejects anything else.
- Pull requests are mandatory, must close an open issue (`Closes #N`), need approval from the code owner, and must pass CI. Full flow in [CONTRIBUTING.md](CONTRIBUTING.md).
- Versions follow `MAJOR.MINOR.PATCH` ([Semantic Versioning](https://semver.org)); the project starts at **0.0.0**. Rules in [docs/VERSIONING.md](docs/VERSIONING.md), history in [CHANGELOG.md](CHANGELOG.md).

<br/>

# 👥 Cofounders

XcaliburAI is co-founded by two cofounders.

| Cofounder | Role | GitHub |
|---|---|---|
| Bruno F. Omena | CTO, code owner of the repository | [@BrunoFOmena](https://github.com/BrunoFOmena) |
| MCamposDA | CEO | [@MCamposDA](https://github.com/MCamposDA) |

The CTO manages the repository and its branches and is the code owner: pull requests, including the CEO's, need the CTO's approval. See [CONTRIBUTING.md](CONTRIBUTING.md).

<br/>

# 📄 License

[GNU Affero General Public License v3.0 or later](LICENSE). The core and official domain packages are open source. If you run a modified version as a network service, the AGPL requires you to offer its source to your users.
