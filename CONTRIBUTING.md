# Contributing to XcaliburAI

## Branch model

```
work branch ──PR──▶ homolog ──(merge + test)──▶ PR ──▶ main
```

| Branch | Purpose | Receives PRs from |
|---|---|---|
| `main` | Stable, released line | **Only `homolog`** |
| `homolog` | Integration and testing | Every work branch (`feat/*`, `fix/*`, `docs/*`, `chore/*`) |

### Flow, step by step

1. **PR to `homolog`.** Cut a work branch from `homolog` and open the PR against `homolog`. Get it **approved**, then **merge with a merge commit**.
2. **Test on `homolog`.** The change is tested there (CI plus manual checks). Only when the test result is **approved** may it go to `main`.
3. **PR to `main`.** Open a PR from `homolog` into `main` (`gh pr create --base main --head homolog`). It carries **everything** that is in `homolog`, so confirm beforehand that all of it was tested and approved, and list `Closes #N` for every issue it carries.
4. **Merge with a merge commit.** After approval, merge using a *merge commit*, so `main` and `homolog` keep a shared history and the next promotion has no conflicts.

**Every PR is merged with a merge commit** (work PRs into `homolog` and promotion PRs into `main`). Never use *squash* or *rebase* merge.

### Rules enforced by CI (`branch-policy`)

- PRs into `main` must come from the `homolog` branch of this repository, and must carry at least one new commit.
- `main` and `promote/*` can never be merged into `homolog`, not even through an intermediate branch: a PR into `homolog` fails if it brings any commit that is in `main` but not in `homolog` (for example a work branch that ran `git merge origin/main`, or one cut from `main`); the error lists the offending commits (`.github/scripts/check-homolog-pr.sh`, #33). Cut work branches from `homolog` and never merge `main` into them. The only exception was a one-time sync (PR #29, `git merge -s ours`, no content change) that realigned the history left by the old cherry-pick flow.
- PRs into `main` can only be merged with the `e2e` job green: it is a required check on `main` (#49), next to `branch-policy`, `lint`, `test` and `issue-link`. It is not required on `homolog`. If it fails for a reason outside the change (for example a conda download error), re-run the job; do not merge around it.
- Never push directly to `main` or `homolog`; both are protected.
- Never commit directly to `main` (not even hotfixes): everything goes through `homolog` first, so the next promotion has no conflicts.
- Branches are not deleted automatically; `main` and `homolog` are never deleted.

## Every PR closes an issue

**Every pull request must reference an open issue with a closing keyword** in its description (`Closes #12`, `Fixes #12` or `Resolves #12`). The `issue-link` check fails the PR otherwise, and it is required on `main` and `homolog`.

- The issue must exist, be an issue (not a PR) and be open.
- GitHub closes the issue automatically only when the change reaches the default branch (`main`). So the issue stays open while the work is in `homolog`, and the **promotion PR into `main` must list `Closes #N` for every issue it carries**.
- Dependabot PRs are exempt.
- Need a task with no issue yet? Open the issue first (use the [issue template](.github/ISSUE_TEMPLATE/issue.md)), then the PR.

## Reviews

Every PR needs **one approving review** from someone other than its author, a review from a code owner (see [CODEOWNERS](.github/CODEOWNERS)), all conversations resolved, and green CI.

- The **CTO** (@BrunoFOmena) is the code owner and manages the branches. Every PR from anyone else, including the CEO, needs the CTO's approval.
- The CTO can merge without a second approval (repository administrator).
- The **CEO** (@MCamposDA) and any future contributor need the CTO's approval.

## Issues

Issues follow the template in [.github/ISSUE_TEMPLATE/issue.md](.github/ISSUE_TEMPLATE/issue.md) and carry a title prefix, a priority label (`P0`, `P1`, `P2`) and a milestone.

| Prefix | Purpose |
|---|---|
| `[FEATURE]` | New feature |
| `[BUG]` | Bug fix |
| `[REFACTOR]` | Code refactoring |
| `[DOCS]` | Documentation |
| `[TEST]` | Tests: implementation or improvement |
| `[CHORE]` | Maintenance and operational tasks |
| `[IMPROVEMENT]` | Improvement of an existing feature |
| `[SECURITY]` | Security fix or improvement |

Example: `[FEATURE] Implement user authentication via JWT`

## Commits and versions

- Use clear, imperative commit messages (`Add manifest validator`). Conventional prefixes (`feat:`, `fix:`, `docs:`, `chore:`) are welcome.
- Versioning is `MAJOR.MINOR.PATCH` ([Semantic Versioning](https://semver.org)), starting at **0.0.0**. The single source of truth is `src/xcalibur/version.py`; releases are tagged `vX.Y.Z` on `main`. Full rules in [docs/VERSIONING.md](docs/VERSIONING.md).
- Record user-visible changes in [CHANGELOG.md](CHANGELOG.md) under `Unreleased`.

## Development

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]" -e packages/xcalibur-echolas
make check      # ruff + pytest
```

### Tests with the real bcftools

A few tests run pipeline commands with the real `bcftools` (marked `bcftools`: the SNP
filters, the constant sites). Without `bcftools` on `PATH` they are skipped; point
`XCALIBUR_TEST_BCFTOOLS` at a binary to run them, ideally the version the modules pin:

```bash
XCALIBUR_TEST_BCFTOOLS=/path/to/bcftools pytest -m bcftools
```

The `e2e` CI job runs them after the pipeline with the pipeline's own `bcftools`, and sets
`XCALIBUR_TEST_BCFTOOLS_REQUIRED=1`, which makes a missing `bcftools` fail instead of skip (#152). The
step requires every module to pin the same `bcftools` version and fails otherwise (#168).

### Agents against a real model

`tests/llm/` checks the ECHOLAS agents with a real language model (issue #67): a fixed script
(`tests/llm/echolas_script.py`) asks the interpreter about a finished run of the synthetic
data and the executor to run it (valid inputs, declined and approved; invalid inputs), in
English and Portuguese, and records the tools each agent called, the confirmations it asked
for, the grounding corrections and any number it could not trace. Nextflow never runs: an
approved run is simulated. It calls the provider's API, which costs money, so it is not part of
`pytest`/`make check` nor of the CI, and is skipped without the provider's key
(`ANTHROPIC_API_KEY` by default):

```bash
export ANTHROPIC_API_KEY=...                 # never written anywhere
XCALIBUR_LLM_REPORT=/tmp/llm-report make llm  # pytest -m llm -v; fails without the key
python tests/llm/echolas_script.py --out /tmp/llm-report --only interpreter_pt  # one scenario

# another provider (#171): any name of `xcalibur init --provider`
GEMINI_API_KEY=... python tests/llm/echolas_script.py --provider gemini --out /tmp/llm-gemini
XCALIBUR_LLM_PROVIDER=gemini GEMINI_API_KEY=... make llm
# any OpenAI-compatible endpoint
python tests/llm/echolas_script.py --provider openai-compatible \
  --base-url http://localhost:8000/v1 --api-key-env MY_LLM_KEY --model my-model --out /tmp/llm-lab
```

The model defaults to the project's suggested one (`XCALIBUR_LLM_MODEL`, `XCALIBUR_LLM_EFFORT`
or `--model`/`--effort` change it), and the report names the provider, its endpoint's host, the model, the effort and the version
of each prompt. Run it again after changing a prompt in `prompts/*.md` (and bump its version).
The provider is chosen with `--provider`/`XCALIBUR_LLM_PROVIDER` (`--base-url`/
`XCALIBUR_LLM_BASE_URL` and `--api-key-env`/`XCALIBUR_LLM_API_KEY_ENV` for a custom endpoint;
a `--base-url` for a named provider, such as a proxy, needs `--api-key-env` too, so that
provider's own key is never sent elsewhere). Mind the two similar names:
`XCALIBUR_LLM_API_KEY_ENV` holds the NAME of the key's variable, while
`XCALIBUR_LLM_API_KEY` is the default variable holding the key of an `openai-compatible`
endpoint.
Passing on one provider says the infrastructure works there; how well the prompts are
followed is model-specific, so judge the prompts on the project's suggested model. `make llm` sets
`XCALIBUR_TEST_LLM_REQUIRED=1`, so it fails instead of skipping when the key is missing. The
script's logic (scenarios, checks, report) is tested offline with a scripted provider in
`tests/llm/test_echolas_script.py`, which runs in `pytest` and the CI.

### End-to-end test

`tests/e2e/` runs the whole ECHOLAS pipeline on a tiny synthetic dataset (6 samples, 3 contigs,
7.5 kb, known SNPs and indels) and checks the final VCF, the PCA and the tree. It needs
Nextflow, Java and micromamba, downloads the conda environments the first time and is not part
of `pytest`/`make check`:

```bash
export NXF_CONDA_CACHEDIR=~/.cache/xcalibur-e2e/conda   # keeps the environments between runs
make e2e                                               # = pytest -m e2e -v
```

The pipeline runs with the `test` profile (`nextflow.config`), which only caps CPU, memory and
time so it fits a CI runner; it is a test profile, not for real data. The data never goes to the
repository: `tests/data/make_synthetic.py` writes it with a fixed seed (byte-identical on every
run) and `tests/data/synthetic_truth.tsv` lists the inserted variants. The `e2e` CI job runs after
`lint` and `test`, is skipped for PRs into `homolog` that only change documentation, always runs
for `homolog` → `main`, and uploads the run directory when it fails. It is a required check on
`main` (#49). Timeouts: the job stops at 25 minutes, the pipeline at 600 s with a warm cache and
900 s without one (`XCALIBUR_E2E_TIMEOUT`; 900 s by default when run locally).
It installs Nextflow (the release's `-dist` file) and micromamba only if their SHA-256 matches the
one pinned in `ci.yml` (`.github/scripts/fetch-verified.sh`; `NXF_VER` and `NXF_SHA256` are set once
for the whole workflow); when bumping `NXF_VER` or `MICROMAMBA_VERSION`, update the checksum too. Without a full cache, the job first fetches the packages of every conda directive, one environment at a time (`.github/scripts/prefetch-conda-packages.sh`): Nextflow creates the environments in parallel, and two of them fetching the same package into micromamba's shared package folder now and then corrupted it (#107). Locally, with a cold cache, you can run the same script before `make e2e` (`bash .github/scripts/prefetch-conda-packages.sh packages/xcalibur-echolas/src/xcalibur_echolas/workflow`). "Documentation" means `docs/`, `LICENSE`, the issue
template and any `.md` outside `src/` (`.github/scripts/code-paths.sh`); a `.md` under `src/` ships
with a package (the agents' prompts) and runs the pipeline jobs. With `XCALIBUR_E2E_WORKDIR`, the test
wipes the directory only if an earlier run of the test created it and nothing else was added at its
top level (`data/` and `workspace/` are the test's own and are wiped whole).

The VCF check is exact: every inserted variant with its genotypes, and nothing else. Any seed must
pass it, so the generator keeps its own noise from looking like a variant: a sample never gets the
same sequencing error (same position, same base) in two reads (#115). Before, two reads with the
same error at a contig end, where coverage is low, were called as a heterozygous SNP with seed 2.
To run the pipeline on another dataset, set `XCALIBUR_E2E_SEED` (the CI runs the default seed):

```bash
XCALIBUR_E2E_SEED=2 make e2e
```

## Originality

XcaliburAI is an independent implementation. Do not copy code from other projects (including Lobster AI or nf-core) into this repository. Architectural ideas are fine; code is not. If you adapt anything, say so in the PR and check the license first.
