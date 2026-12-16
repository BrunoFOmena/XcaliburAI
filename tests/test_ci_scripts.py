"""CI helper scripts in .github/scripts (issue #51): checksums, docs filter, conda cache."""

import hashlib
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

SCRIPTS = Path(__file__).resolve().parents[1] / ".github" / "scripts"

pytestmark = pytest.mark.skipif(
    shutil.which("bash") is None or shutil.which("curl") is None, reason="needs bash and curl"
)


needs_sha256sum = pytest.mark.skipif(shutil.which("sha256sum") is None, reason="needs sha256sum")


def script(
    name: str, *args: str, stdin: str | None = None, env: dict | None = None
) -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603 - fixed script, test arguments
        ["bash", str(SCRIPTS / name), *args], input=stdin, capture_output=True, text=True,
        env=env,
    )


# -- fetch-verified.sh --------------------------------------------------------------------


@needs_sha256sum
def test_download_with_the_right_checksum_is_installed(tmp_path):
    source = tmp_path / "tool"
    source.write_bytes(b"#!/bin/sh\necho hi\n")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    dest = tmp_path / "bin-tool"
    done = script("fetch-verified.sh", source.as_uri(), digest, str(dest))
    assert done.returncode == 0, done.stderr
    assert dest.read_bytes() == source.read_bytes() and dest.stat().st_mode & 0o111


@needs_sha256sum
def test_download_with_a_wrong_checksum_fails_and_installs_nothing(tmp_path):
    source = tmp_path / "tool"
    source.write_bytes(b"tampered")
    dest = tmp_path / "bin-tool"
    done = script("fetch-verified.sh", source.as_uri(), "0" * 64, str(dest))
    assert done.returncode == 1
    assert "checksum mismatch" in done.stderr
    assert hashlib.sha256(b"tampered").hexdigest() in done.stderr
    assert not dest.exists() and list(tmp_path.iterdir()) == [source]


@needs_sha256sum
def test_failed_download_fails(tmp_path):
    done = script("fetch-verified.sh", (tmp_path / "missing").as_uri(), "0" * 64,
                  str(tmp_path / "dest"))
    assert done.returncode != 0 and not (tmp_path / "dest").exists()


# -- code-paths.sh ------------------------------------------------------------------------


def test_documentation_paths_are_dropped():
    changed = "\n".join([
        "README.md",
        "docs/AGENT_RUNTIME.md",
        "docs/img/flow.png",
        "LICENSE",
        ".github/ISSUE_TEMPLATE/bug.md",
        "packages/xcalibur-echolas/README.md",
        "",
    ])  # fmt: skip
    done = script("code-paths.sh", stdin=changed)
    assert done.returncode == 0 and done.stdout == ""


def test_code_and_packaged_markdown_are_kept():
    changed = "\n".join([
        "README.md",
        "src/xcalibur/cli.py",
        "packages/xcalibur-echolas/src/xcalibur_echolas/prompts/executor.md",
        "packages/xcalibur-echolas/src/xcalibur_echolas/workflow/README.md",
        ".github/workflows/ci.yml",
        "LICENSE.txt",
    ])  # fmt: skip
    done = script("code-paths.sh", stdin=changed)
    assert done.stdout.splitlines() == [
        "src/xcalibur/cli.py",
        "packages/xcalibur-echolas/src/xcalibur_echolas/prompts/executor.md",
        "packages/xcalibur-echolas/src/xcalibur_echolas/workflow/README.md",
        ".github/workflows/ci.yml",
        "LICENSE.txt",
    ]


# -- prune-conda-cache.sh -----------------------------------------------------------------


def make_cache(tmp_path: Path, *names: str, folder: str = "conda cache") -> Path:
    cache = tmp_path / folder
    for name in names:
        (cache / name / "conda-meta").mkdir(parents=True)
    return cache


def task(root: Path, digest: str, text: str) -> None:
    folder = root / "workspace" / "runs" / "smoke" / "work" / digest[:2] / digest[2:]
    folder.mkdir(parents=True)
    (folder / ".command.run").write_text(text)


def test_environments_the_run_did_not_activate_are_removed(tmp_path):
    cache = make_cache(tmp_path, "env-new1", "env-new2", "env-old")
    root = tmp_path / "run"
    hook = 'eval "$(micromamba shell hook)"\n'
    task(root, "ab1234", f"{hook}micromamba activate {cache}/env-new1\n")
    task(root, "cd5678", f"micromamba activate '{cache}/env-new2'\n")
    task(root, "ef9012", "echo no conda here\n")
    done = script("prune-conda-cache.sh", str(cache), str(root))
    assert done.returncode == 0, done.stderr
    assert sorted(p.name for p in cache.iterdir()) == ["env-new1", "env-new2"]
    assert "kept 2, removed 1" in done.stdout


@pytest.mark.parametrize("folder", ["cache-é", "conda cache ünïcode"])
def test_a_non_ascii_cache_path_keeps_the_environment_in_use(tmp_path, folder):
    """The name used to be cut at ${#cache} characters with cut -c, which counts bytes in
    GNU coreutils: on a non-ASCII path every environment was removed (audit of #114).
    A byte-counting cut goes first on PATH, as GNU's, since some systems ship one that
    counts characters (uutils), where the old script happened to work."""
    real_cut = shutil.which("cut")
    assert real_cut
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "cut").write_text(f'#!/bin/sh\nLC_ALL=C exec {real_cut} "$@"\n')
    (bin_dir / "cut").chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "LC_ALL": "C.UTF-8"}
    cache = make_cache(tmp_path, "env-a", "env-old", folder=folder)
    root = tmp_path / "run"
    task(root, "ab1234", f"micromamba activate {cache}/env-a\n")
    done = script("prune-conda-cache.sh", str(cache), str(root), env=env)
    assert done.returncode == 0, done.stderr
    assert sorted(p.name for p in cache.iterdir()) == ["env-a"]


def test_the_real_task_line_with_an_escaped_space_is_understood(tmp_path):
    """Nextflow writes `eval "$(micromamba shell hook --shell bash)" && micromamba activate
    <path>`, and may escape a space in the path as a backslash-space."""
    cache = make_cache(tmp_path, "env-a", "env-old")
    root = tmp_path / "run"
    escaped = str(cache).replace(" ", "\\ ")
    line = f'eval "$(micromamba shell hook --shell bash)" && micromamba activate {escaped}/env-a\n'
    task(root, "ab1234", line)
    done = script("prune-conda-cache.sh", str(cache), str(root))
    assert done.returncode == 0, done.stderr
    assert sorted(p.name for p in cache.iterdir()) == ["env-a"]


def test_names_that_match_no_entry_remove_nothing(tmp_path):
    """Second guard: the tasks name environments, but none is in the cache."""
    cache = make_cache(tmp_path, "env-a", "env-b")
    root = tmp_path / "run"
    task(root, "ab1234", f"micromamba activate {cache}/env-zzz\n")
    done = script("prune-conda-cache.sh", str(cache), str(root))
    assert done.returncode == 0 and "matches what the tasks activated" in done.stdout
    assert sorted(p.name for p in cache.iterdir()) == ["env-a", "env-b"]


def test_nothing_is_removed_when_no_task_uses_the_cache(tmp_path):
    cache = make_cache(tmp_path, "env-a", "env-b")
    root = tmp_path / "run"
    task(root, "ab1234", "micromamba activate /somewhere/else/env-a\n")
    done = script("prune-conda-cache.sh", str(cache), str(root))
    assert done.returncode == 0 and "nothing removed" in done.stdout
    assert sorted(p.name for p in cache.iterdir()) == ["env-a", "env-b"]


def test_task_scripts_without_a_final_newline_are_not_joined(tmp_path):
    """`cat` joined the last line of one script to the first of the next, so the first
    environment's name got the next line glued to it and the environment was removed."""
    cache = make_cache(tmp_path, "env-a", "env-b", "env-old")
    root = tmp_path / "run"
    task(root, "ab1234", f"micromamba activate {cache}/env-a")
    task(root, "cd5678", f"micromamba activate {cache}/env-b")
    done = script("prune-conda-cache.sh", str(cache), str(root))
    assert done.returncode == 0, done.stderr
    assert sorted(p.name for p in cache.iterdir()) == ["env-a", "env-b"]


def test_an_empty_cache_is_not_an_error(tmp_path):
    """The script leaves before expanding the empty list of entries, which `set -u` rejects
    in bash before 4.4."""
    cache = make_cache(tmp_path)
    cache.mkdir()
    root = tmp_path / "run"
    task(root, "ab1234", f"micromamba activate {cache}/env-a\n")
    done = script("prune-conda-cache.sh", str(cache), str(root))
    assert done.returncode == 0, done.stderr
    assert "is empty; nothing to prune" in done.stdout


def test_missing_cache_is_not_an_error(tmp_path):
    done = script("prune-conda-cache.sh", str(tmp_path / "none"), str(tmp_path))
    assert done.returncode == 0 and "nothing to prune" in done.stdout


# -- prefetch-conda-packages.sh (#107) ----------------------------------------------------

WORKFLOW = (
    Path(__file__).resolve().parents[1]
    / "packages" / "xcalibur-echolas" / "src" / "xcalibur_echolas" / "workflow"
)


def fake_micromamba(tmp_path: Path, fail_first: int = 0) -> dict:
    """A micromamba on PATH that logs each call (one line, tab-separated arguments) and
    fails its first ``fail_first`` calls; with an overlap marker to catch parallel calls."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log, busy, count = tmp_path / "calls.log", tmp_path / "busy", tmp_path / "count"
    (bin_dir / "micromamba").write_text(
        "#!/usr/bin/env bash\n"
        f'[ -e "{busy}" ] && echo OVERLAP >> "{log}"\n'
        f'touch "{busy}"\n'
        f'n=$(( $(cat "{count}" 2>/dev/null || echo 0) + 1 )); echo $n > "{count}"\n'
        f'(IFS=$\'\\t\'; echo "$*") >> "{log}"\n'
        f'rm -f "{busy}"\n'
        f'[ "$n" -le {fail_first} ] && exit 1\n'
        "exit 0\n"
    )
    (bin_dir / "micromamba").chmod(0o755)
    return {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}


def calls(tmp_path: Path) -> list[list[str]]:
    log = tmp_path / "calls.log"
    return [line.split("\t") for line in log.read_text().splitlines()] if log.exists() else []


def directives() -> set[str]:
    found = set()
    for nf in WORKFLOW.rglob("*.nf"):
        found |= set(re.findall(r'^\s*conda\s+"([^"]+)"', nf.read_text(), re.M))
    return found


def test_every_directive_is_fetched_once_like_nextflow_creates_it(tmp_path):
    env = fake_micromamba(tmp_path)
    done = script("prefetch-conda-packages.sh", str(WORKFLOW), env=env)
    assert done.returncode == 0, done.stderr
    made = calls(tmp_path)
    assert ["OVERLAP"] not in made  # one at a time
    fetched = set()
    for args in made:
        # Nextflow: micromamba create --yes --quiet --prefix ENV -c conda-forge -c bioconda SPEC
        assert args[:4] == ["create", "--yes", "--quiet", "--download-only"]
        assert args[4] == "--prefix"
        assert args[6:10] == ["-c", "conda-forge", "-c", "bioconda"]
        fetched.add(" ".join(args[10:]))
    assert len(made) == len(fetched) == len(directives())
    assert fetched == directives()
    assert "bioconda::gatk4=4.6.2.0" in fetched  # shares openjdk with Picard: the race seen


def test_a_failed_fetch_is_tried_once_more(tmp_path):
    env = fake_micromamba(tmp_path, fail_first=1)
    done = script("prefetch-conda-packages.sh", str(WORKFLOW), env=env)
    assert done.returncode == 0, done.stderr
    assert "trying once more" in done.stderr
    made = calls(tmp_path)
    assert made[0] == made[1] and len(made) == len(directives()) + 1


def test_two_failures_fail_the_step(tmp_path):
    env = fake_micromamba(tmp_path, fail_first=2)
    done = script("prefetch-conda-packages.sh", str(WORKFLOW), env=env)
    assert done.returncode == 1
    assert "could not fetch the packages of" in done.stderr
    assert len(calls(tmp_path)) == 2


def test_a_workflow_without_conda_fetches_nothing(tmp_path):
    (tmp_path / "wf").mkdir()
    (tmp_path / "wf" / "main.nf").write_text('process P {\n    script: "true"\n}\n')
    env = fake_micromamba(tmp_path)
    done = script("prefetch-conda-packages.sh", str(tmp_path / "wf"), env=env)
    assert done.returncode == 0 and "nothing to fetch" in done.stdout
    assert calls(tmp_path) == []


def test_the_e2e_job_fetches_before_the_run_when_the_cache_is_not_full():
    ci = yaml.safe_load((SCRIPTS.parent / "workflows" / "ci.yml").read_text())
    steps = ci["jobs"]["e2e"]["steps"]
    names = [step.get("name") for step in steps]
    fetch = steps[names.index("Fetch the conda packages one environment at a time")]
    assert names.index("Fetch the conda packages one environment at a time") < names.index(
        "Run the end-to-end test"
    )
    assert "steps.cache.outputs.cache-hit != 'true'" in fetch["if"]
    assert "prefetch-conda-packages.sh" in fetch["run"]
    assert "xcalibur_echolas/workflow" in fetch["run"]


# -- ci.yml -------------------------------------------------------------------------------


def test_failure_uploads_keep_hidden_files():
    """upload-artifact skips hidden files by default, and with them .nextflow.log (#51)."""
    ci = (SCRIPTS.parent / "workflows" / "ci.yml").read_text()
    uploads = re.findall(r"uses: actions/upload-artifact@\S+\n((?:\s{8,}.*\n)+)", ci)
    assert len(uploads) == 2
    assert all("include-hidden-files: true" in block for block in uploads)


def test_nextflow_is_pinned_once_for_both_jobs():
    """One NXF_VER/NXF_SHA256 for the workflow, so a bump cannot leave a job behind."""
    ci = yaml.safe_load((SCRIPTS.parent / "workflows" / "ci.yml").read_text())
    assert set(ci["env"]) >= {"NXF_VER", "NXF_SHA256"}
    for job in ci["jobs"].values():
        assert not {"NXF_VER", "NXF_SHA256"} & set(job.get("env", {})), job.get("name")


def scope_step(job: str) -> str:
    ci = yaml.safe_load((SCRIPTS.parent / "workflows" / "ci.yml").read_text())
    return next(s for s in ci["jobs"][job]["steps"] if s.get("id") == "scope")["run"]


def run_scope(tmp_path: Path, job: str, git: str) -> dict[str, str]:
    """Runs a job's `scope` step as the runner does (`bash -e`), on a PR to homolog, with a
    fake git; returns what the step wrote to GITHUB_OUTPUT."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    (bin_dir / "git").write_text(f"#!/bin/sh\n{git}\n")
    (bin_dir / "git").chmod(0o755)
    output, env_file = tmp_path / "output", tmp_path / "env"
    env = {
        **os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "EVENT": "pull_request", "BASE": "homolog", "BASE_SHA": "base", "HEAD_SHA": "head",
        "GITHUB_OUTPUT": str(output), "GITHUB_ENV": str(env_file), "RUNNER_TEMP": str(tmp_path),
    }
    step = tmp_path / "step.sh"
    step.write_text(scope_step(job))
    done = subprocess.run(  # noqa: S603 - the workflow's own step
        ["bash", "-e", str(step)], cwd=SCRIPTS.parents[1], env=env,
        capture_output=True, text=True,
    )
    assert done.returncode == 0, done.stderr
    return dict(line.split("=", 1) for line in output.read_text().splitlines())


@pytest.mark.parametrize("job", ["e2e", "container"])
def test_the_scope_step_runs_the_pipeline_when_files_cannot_be_listed(tmp_path, job):
    """Without pipefail a failing git diff looked like a documentation-only change."""
    assert run_scope(tmp_path, job, "exit 128")["run"] == "true"


@pytest.mark.parametrize("job", ["e2e", "container"])
def test_the_scope_step_skips_a_documentation_only_change(tmp_path, job):
    """The other side of the same step: the fake git works, so it is what decides."""
    assert run_scope(tmp_path, job, "echo docs/GUIDE.md")["run"] == "false"
    assert run_scope(tmp_path / "code", job, "echo src/xcalibur/cli.py")["run"] == "true"


def test_the_e2e_job_runs_the_bcftools_tests_with_the_pinned_version():
    """#152: the tests marked bcftools skip in the test jobs; the e2e job must run them,
    with the bcftools the pipeline pins, and fail if it is missing."""
    ci = yaml.safe_load((SCRIPTS.parent / "workflows" / "ci.yml").read_text())
    steps = ci["jobs"]["e2e"]["steps"]
    names = [s.get("name") for s in steps]
    step = steps[names.index("Run the tests that need the real bcftools")]
    assert names.index(step["name"]) > names.index("Run the end-to-end test")
    assert step["env"]["XCALIBUR_TEST_BCFTOOLS_REQUIRED"] == "1"
    assert step["if"] == "steps.scope.outputs.run == 'true'"
    # Before the pruning of the conda cache, which may drop the bcftools environment.
    assert names.index(step["name"]) < names.index("Drop conda environments the run did not use")
    assert "pytest -m bcftools" in step["run"]


def run_bcftools_step(tmp_path, pins: dict[str, str], version: str = "1.19"):
    """Runs the e2e job's bcftools step on fake modules, a fake conda cache and a fake
    pytest that prints the bcftools it was given."""
    ci = yaml.safe_load((SCRIPTS.parent / "workflows" / "ci.yml").read_text())
    steps = ci["jobs"]["e2e"]["steps"]
    step = next(s for s in steps if s.get("name") == "Run the tests that need the real bcftools")
    modules = tmp_path / "packages/xcalibur-echolas/src/xcalibur_echolas/workflow/modules"
    modules.mkdir(parents=True)
    for name, pin in pins.items():
        (modules / name).write_text(f'process P {{\n    conda "bioconda::bcftools={pin}"\n}}\n')
    env_bin = tmp_path / "conda" / "env-1" / "bin"
    env_bin.mkdir(parents=True)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for path, body in ((env_bin / "bcftools", f"echo 'bcftools {version}'"),
                       (bin_dir / "pytest", 'echo "pytest $* with $XCALIBUR_TEST_BCFTOOLS"')):
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
           "NXF_CONDA_CACHEDIR": str(tmp_path / "conda"), **step["env"]}
    env.pop("XCALIBUR_TEST_BCFTOOLS", None)
    (tmp_path / "step.sh").write_text(step["run"])
    return subprocess.run(  # noqa: S603 - the workflow's own step
        ["bash", "-e", str(tmp_path / "step.sh")], cwd=tmp_path, env=env,
        capture_output=True, text=True,
    ), env_bin / "bcftools"


def test_the_bcftools_step_finds_the_pinned_bcftools(tmp_path):
    done, bcftools = run_bcftools_step(tmp_path, {"a.nf": "1.19", "b.nf": "1.19"})
    assert done.returncode == 0, done.stderr
    assert f"bcftools 1.19: {bcftools}" in done.stdout
    assert f"pytest -m bcftools -rA with {bcftools}" in done.stdout


def test_the_bcftools_step_passes_no_other_version_on(tmp_path):
    # The step itself does not fail here: with no binary passed on, the bcftools fixture
    # fails the tests (XCALIBUR_TEST_BCFTOOLS_REQUIRED=1), so only that is checked.
    done, _ = run_bcftools_step(tmp_path, {"a.nf": "1.19"}, version="1.22")
    assert "bcftools 1.19: not found" in done.stdout
    assert "pytest -m bcftools -rA with \n" in done.stdout  # the fixture then fails


@pytest.mark.parametrize("pins", [{"a.nf": "1.19", "b.nf": "1.22"}, {"a.nf": "latest"}])
def test_the_bcftools_step_needs_a_single_pinned_version(tmp_path, pins):
    """#168: a module with another pin would leave the tests on a version it does not use."""
    done, _ = run_bcftools_step(tmp_path, pins)
    assert done.returncode != 0
    assert "must pin a single bcftools version" in done.stdout
    assert "pytest" not in done.stdout
