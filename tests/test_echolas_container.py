"""ECHOLAS reproducible environment (issue #4): pins, locks, image and profile agree;
the image is published on each release with its base pinned by digest (#71)."""

import re
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest
import yaml

from xcalibur.version import __version__
from xcalibur_echolas import plugin

PKG = Path(__file__).resolve().parents[1] / "packages" / "xcalibur-echolas"
WORKFLOW = PKG / "src" / "xcalibur_echolas" / "workflow"
ENVS = WORKFLOW / "envs"
DOCKER = PKG / "docker"
ENV_NAMES = ("echolas", "echolas-pca")
IMAGE = "ghcr.io/brunofomena/xcalibur-echolas"


def env_pins(name: str) -> dict[str, str]:
    data = yaml.safe_load((ENVS / f"{name}.yml").read_text(encoding="utf-8"))
    assert data["name"] == name
    pins = {}
    for dep in data["dependencies"]:
        package, _, version = dep.partition("=")
        if version:
            pins[package] = version
    return pins


def directives() -> dict[str, list[tuple[str, str]]]:
    """Process name -> [(package, version)] from every `conda` directive."""
    out: dict[str, list[tuple[str, str]]] = {}
    for module in (WORKFLOW / "modules").glob("*.nf"):
        text = module.read_text(encoding="utf-8")
        for match in re.finditer(r'process\s+(\w+)\s*\{(.*?)\n\}', text, re.S):
            conda = re.search(r'conda\s+"([^"]+)"', match.group(2))
            if conda:
                specs = [s.split("::")[-1] for s in conda.group(1).split()]
                out[match.group(1)] = [tuple(s.partition("=")[::2]) for s in specs]
    return out


def test_every_conda_directive_is_pinned_exactly():
    found = directives()
    assert found, "no conda directives found"
    for process, specs in found.items():
        for package, version in specs:
            assert re.fullmatch(r"[0-9][\w.]*", version), f"{process}: {package} is not pinned"


def test_directives_and_environment_files_use_the_same_versions():
    main, pca = env_pins("echolas"), env_pins("echolas-pca")
    assert not set(main) & set(pca), "a package is pinned in both environments"
    used: set[str] = set()
    for process, specs in directives().items():
        env = pca if process == "RUN_PCA" else main
        for package, version in specs:
            assert env.get(package) == version, (
                f"{process} pins {package}={version}, the environment has {env.get(package)}")
            used.add(package)
    assert used == set(main) | set(pca), "environment files pin tools no process uses"


def test_locks_are_explicit_and_hold_the_pinned_versions():
    for name in ENV_NAMES:
        lock = (ENVS / f"{name}.linux-64.lock").read_text(encoding="utf-8")
        urls = [line for line in lock.splitlines() if line and not line.startswith(("#", "@"))]
        assert "@EXPLICIT" in lock and urls
        assert all(re.search(r"#[0-9a-f]{32}$", url) for url in urls), "every URL needs an md5"
        for package, version in env_pins(name).items():
            assert any(f"/{package}-{version}-" in url for url in urls), (
                f"{name} lock has no {package}={version}; run docker/lock.sh")


def test_image_tag_is_the_package_version_in_manifest_and_profile():
    version = tomllib.loads((PKG / "pyproject.toml").read_text(encoding="utf-8"))["project"][
        "version"]
    expected = f"{IMAGE}:{version}"
    assert plugin().manifest.workflow.container == expected
    config = (WORKFLOW / "nextflow.config").read_text(encoding="utf-8")
    docker = re.search(r"^    docker \{(.*?)^    \}", config, re.S | re.M)
    assert docker, "nextflow.config has no docker profile"
    assert f"container = '{expected}'" in docker.group(1)
    assert "conda.enabled = false" in docker.group(1)
    assert "docker.enabled = true" in docker.group(1)
    assert "withName: 'RUN_PCA'" in docker.group(1)
    assert "beforeScript" not in docker.group(1)  # it would run outside the container


def test_pca_step_gets_its_environment_in_front_of_the_image_path():
    dockerfile = (DOCKER / "Dockerfile").read_text(encoding="utf-8")
    image_path = re.search(r"^ENV PATH=(\S+)", dockerfile, re.M).group(1)
    assert "$" not in image_path, "write the image PATH out in full"
    config = (WORKFLOW / "nextflow.config").read_text(encoding="utf-8")
    pca_path = re.search(r"containerOptions = '--env PATH=(\S+)'", config).group(1)
    assert pca_path == f"/opt/conda/envs/echolas-pca/bin:{image_path}"


def test_dockerfile_installs_both_locks_and_checks_the_tools():
    dockerfile = (DOCKER / "Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"^FROM \S+:\S+", dockerfile, re.M), "base image needs a fixed tag"
    for name in ENV_NAMES:
        assert f"micromamba create -y -n {name} -f ${{ECHOLAS_HOME}}/envs/{name}.linux-64.lock" \
            in dockerfile
    assert "check-tools.sh" in dockerfile


def test_check_tools_covers_every_pinned_package():
    script = (DOCKER / "check-tools.sh").read_text(encoding="utf-8")
    cases = set(re.findall(r"^\s+([\w-]+)\)\s", script, re.M))
    for name in ENV_NAMES:
        missing = set(env_pins(name)) - cases
        assert not missing, f"check-tools.sh has no version check for {sorted(missing)}"


def test_environment_files_ship_with_the_package():
    data = tomllib.loads((PKG / "pyproject.toml").read_text(encoding="utf-8"))
    globs = data["tool"]["setuptools"]["package-data"]["xcalibur_echolas"]
    assert "workflow/**/*" in globs  # covers workflow/envs/*


# -- #71: the base pinned by digest, the image published on each release -----------------

ROOT = Path(__file__).resolve().parents[1]
RELEASE = ROOT / ".github" / "workflows" / "release-image.yml"
META = ROOT / ".github" / "scripts" / "release-image-meta.sh"
needs_bash = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


def test_the_base_image_is_pinned_by_digest():
    dockerfile = (DOCKER / "Dockerfile").read_text(encoding="utf-8")
    bases = re.findall(r"^FROM\s+(\S+)", dockerfile, re.M)
    assert len(bases) == 1
    assert re.fullmatch(r"mambaorg/micromamba:[\w.-]+@sha256:[0-9a-f]{64}", bases[0]), bases[0]


def test_the_image_names_its_version_commit_and_repository():
    dockerfile = (DOCKER / "Dockerfile").read_text(encoding="utf-8")
    for label, value in [
        ("source", '"https://github.com/BrunoFOmena/XcaliburAI"'),
        ("version", '"${VERSION}"'),
        ("revision", '"${REVISION}"'),
    ]:
        assert f"org.opencontainers.image.{label}={value}" in dockerfile


def test_releases_publish_the_image_the_pipeline_asks_for():
    workflow = yaml.safe_load(RELEASE.read_text(encoding="utf-8"))
    triggers = workflow.get("on", workflow.get(True))  # PyYAML reads the key `on` as True
    assert set(triggers) == {"release", "workflow_dispatch"}  # never a push or a PR
    assert triggers["release"] == {"types": ["published"]}
    assert workflow["permissions"] == {"contents": "write", "packages": "write"}
    steps = workflow["jobs"]["publish"]["steps"]
    uses = {step["uses"].split("@")[0]: step for step in steps if "uses" in step}
    assert uses["docker/login-action"]["with"]["registry"] == IMAGE.split("/")[0]
    build = uses["docker/build-push-action"]["with"]
    assert build["push"] is True and "cache-from" not in build
    assert build["file"] == "packages/xcalibur-echolas/docker/Dockerfile"
    assert build["tags"] == "${{ steps.meta.outputs.image }}"
    assert "VERSION=${{ steps.meta.outputs.version }}" in build["build-args"]
    script = "\n".join(step.get("run", "") for step in steps)
    assert 'release-image-meta.sh "$TAG"' in script
    assert "git merge-base --is-ancestor HEAD origin/main" in script
    assert "check-tools.sh" in script and "gh release edit" in script


def docker_actions(workflow: Path) -> dict[str, set[str]]:
    """Major versions of each docker/* action a workflow uses, by action."""
    found: dict[str, set[str]] = {}
    for action, ref in re.findall(r"uses:\s*(docker/[\w-]+)@(\S+)", workflow.read_text("utf-8")):
        found.setdefault(action, set()).add(ref.split(".")[0])
    return found


def test_the_release_uses_the_docker_actions_the_ci_tests():
    # The release workflow runs only on a release, so no PR exercises it (#134): it must use
    # the majors of setup-buildx and build-push that the CI's image build runs on every PR.
    release = docker_actions(RELEASE)
    ci = docker_actions(ROOT / ".github" / "workflows" / "ci.yml")
    for action in ("docker/setup-buildx-action", "docker/build-push-action"):
        assert len(release[action]) == 1, release[action]
        assert release[action] == ci[action], action


def meta(tag: str, root: Path = ROOT) -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603 - fixed script, test arguments
        ["bash", str(META), tag], cwd=root, capture_output=True, text=True
    )


@needs_bash
def test_release_meta_gives_the_manifest_image_for_the_package_version():
    result = meta(f"v{__version__}")
    assert result.returncode == 0, result.stderr
    assert result.stdout == f"version={__version__}\nimage={IMAGE}:{__version__}\n"


@needs_bash
@pytest.mark.parametrize(
    "tag", [__version__, "v1.2", "v1.2.3-rc.1", "vX.Y.Z", f"v{__version__}\nimage=x:1", ""]
)
def test_release_meta_refuses_a_tag_that_is_not_a_version(tag):
    result = meta(tag)
    assert result.returncode != 0 and result.stdout == ""


@needs_bash
def test_release_meta_refuses_a_version_the_package_does_not_have():
    major = int(__version__.split(".")[0])
    result = meta(f"v{major + 1}.0.0")
    assert result.returncode == 1 and result.stdout == ""
    assert "src/xcalibur/version.py says" in result.stderr


@needs_bash
def test_release_meta_refuses_a_manifest_image_with_another_tag(tmp_path):
    for relative in ("src/xcalibur/version.py",
                     "packages/xcalibur-echolas/src/xcalibur_echolas/manifest.yaml"):
        (tmp_path / relative).parent.mkdir(parents=True)
        shutil.copy(ROOT / relative, tmp_path / relative)
    manifest = tmp_path / "packages/xcalibur-echolas/src/xcalibur_echolas/manifest.yaml"
    manifest.write_text(manifest.read_text().replace(f"{IMAGE}:{__version__}", f"{IMAGE}:9.9.9"))
    result = meta(f"v{__version__}", root=tmp_path)
    assert result.returncode == 1 and "is not tagged" in result.stderr
