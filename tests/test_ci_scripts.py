"""CI helper scripts in .github/scripts (issue #51): checksums, docs filter, conda cache."""

import hashlib
import re
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / ".github" / "scripts"

pytestmark = pytest.mark.skipif(
    shutil.which("bash") is None or shutil.which("curl") is None, reason="needs bash and curl"
)


def script(name: str, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603 - fixed script, test arguments
        ["bash", str(SCRIPTS / name), *args], input=stdin, capture_output=True, text=True
    )


# -- fetch-verified.sh --------------------------------------------------------------------


def test_download_with_the_right_checksum_is_installed(tmp_path):
    source = tmp_path / "tool"
    source.write_bytes(b"#!/bin/sh\necho hi\n")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    dest = tmp_path / "bin-tool"
    done = script("fetch-verified.sh", source.as_uri(), digest, str(dest))
    assert done.returncode == 0, done.stderr
    assert dest.read_bytes() == source.read_bytes() and dest.stat().st_mode & 0o111


def test_download_with_a_wrong_checksum_fails_and_installs_nothing(tmp_path):
    source = tmp_path / "tool"
    source.write_bytes(b"tampered")
    dest = tmp_path / "bin-tool"
    done = script("fetch-verified.sh", source.as_uri(), "0" * 64, str(dest))
    assert done.returncode == 1
    assert "checksum mismatch" in done.stderr
    assert hashlib.sha256(b"tampered").hexdigest() in done.stderr
    assert not dest.exists() and list(tmp_path.iterdir()) == [source]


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


def make_cache(tmp_path: Path, *names: str) -> Path:
    cache = tmp_path / "conda cache"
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


def test_nothing_is_removed_when_no_task_uses_the_cache(tmp_path):
    cache = make_cache(tmp_path, "env-a", "env-b")
    root = tmp_path / "run"
    task(root, "ab1234", "micromamba activate /somewhere/else/env-a\n")
    done = script("prune-conda-cache.sh", str(cache), str(root))
    assert done.returncode == 0 and "nothing removed" in done.stdout
    assert sorted(p.name for p in cache.iterdir()) == ["env-a", "env-b"]


def test_missing_cache_is_not_an_error(tmp_path):
    done = script("prune-conda-cache.sh", str(tmp_path / "none"), str(tmp_path))
    assert done.returncode == 0 and "nothing to prune" in done.stdout


# -- ci.yml -------------------------------------------------------------------------------


def test_failure_uploads_keep_hidden_files():
    """upload-artifact skips hidden files by default, and with them .nextflow.log (#51)."""
    ci = (SCRIPTS.parent / "workflows" / "ci.yml").read_text()
    uploads = re.findall(r"uses: actions/upload-artifact@\S+\n((?:\s{8,}.*\n)+)", ci)
    assert len(uploads) == 2
    assert all("include-hidden-files: true" in block for block in uploads)

