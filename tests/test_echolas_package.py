import re
from pathlib import Path

import pytest

from xcalibur.manifest import ManifestError
from xcalibur_echolas import plugin

PLUGIN = plugin()
WORKFLOW_DIR = PLUGIN.workflow_path.parent
MODULES = ("trimming_qc", "alignment_variant", "genotyping", "variant_filtering", "pca_phylogeny")


def _config_params() -> dict[str, str]:
    """Read the ``params { ... }`` block of nextflow.config as name -> default."""
    text = (WORKFLOW_DIR / "nextflow.config").read_text(encoding="utf-8")
    block = re.search(r"^params\s*\{(.*?)^\}", text, re.S | re.M)
    assert block, "nextflow.config has no params block"
    return dict(re.findall(r"^\s*(\w+)\s*=\s*'([^']*)'", block.group(1), re.M))


def _workflow_sources() -> str:
    files = [PLUGIN.workflow_path, *(WORKFLOW_DIR / "modules").glob("*.nf")]
    return "\n".join(f.read_text(encoding="utf-8") for f in files)


def test_echolas_manifest_loads_and_resolves_defaults():
    assert PLUGIN.name == "echolas"
    assert PLUGIN.manifest.resolve_params({}) == {"mode": "AUTO"}
    assert {a.role for a in PLUGIN.agents} == {"execution", "interpretation"}


def test_mode_accepts_only_the_implemented_value():
    assert PLUGIN.manifest.resolve_params({"mode": "AUTO"}) == {"mode": "AUTO"}
    with pytest.raises(ManifestError):
        PLUGIN.manifest.resolve_params({"mode": "AGGRESSIVE"})


def test_workflow_files_are_installed():
    assert PLUGIN.workflow_path.is_file()
    assert (WORKFLOW_DIR / "nextflow.config").is_file()
    for module in MODULES:
        assert (WORKFLOW_DIR / "modules" / f"{module}.nf").is_file()


def test_manifest_and_nextflow_params_match():
    config = _config_params()
    manifest_params = {p.name: p.default for p in PLUGIN.manifest.params}
    input_names = {i.name for i in PLUGIN.manifest.inputs}

    # Every manifest param exists in the pipeline with the same default.
    for name, default in manifest_params.items():
        assert config.get(name) == default, f"param '{name}' differs from nextflow.config"
    # Every input is passed to Nextflow as a param of the same name.
    assert input_names <= set(config), "manifest inputs missing from nextflow.config params"
    # The pipeline has no parameter the manifest does not declare.
    assert set(config) == set(manifest_params) | input_names
    used = set(re.findall(r"\bparams\.(\w+)", _workflow_sources()))
    assert used <= set(config), f"undeclared params used by the workflow: {used - set(config)}"


def test_inputs_are_not_hardcoded_directories():
    main = PLUGIN.workflow_path.read_text(encoding="utf-8")
    assert '"raw_data/' not in main and '"reference/' not in main
    assert "${params.raw_data}" in main and "${params.reference}" in main


def test_scripts_used_by_modules_exist():
    referenced = re.findall(r"\$\{projectDir\}/scripts/([\w.\-]+)", _workflow_sources())
    assert referenced, "modules should resolve helper scripts from ${projectDir}/scripts"
    for name in referenced:
        assert (WORKFLOW_DIR / "scripts" / name).is_file(), f"missing script {name}"
    # No module may still point at a scripts/ folder relative to the launch directory.
    assert not re.search(r'fromPath\("scripts/', _workflow_sources())


def test_mit_notice_and_attribution_are_shipped():
    notice = (WORKFLOW_DIR / "NOTICE.md").read_text(encoding="utf-8")
    assert "MIT License" in notice
    assert "https://github.com/MCamposDA/ECHOLAS" in notice


# The shell directive in any form: `shell '...'`, `shell = [...]`, `shell=[...]`. A
# `shell:` section is a kind of script block, not the directive.
SHELL_DIRECTIVE = r"^\s*shell\b(?!\s*:)"


def _process_shell() -> list[str]:
    text = (WORKFLOW_DIR / "nextflow.config").read_text(encoding="utf-8")
    block = re.search(r"^process\s*\{(.*?)^\}", text, re.S | re.M)
    assert block, "nextflow.config has no process block"
    shell = re.search(r"^\s*shell\s*=\s*\[(.*?)\]", block.group(1), re.M)
    assert shell, "nextflow.config sets no process.shell"
    return re.findall(r"'([^']*)'", shell.group(1))


def test_processes_run_with_pipefail():
    """#150: Nextflow's default `bash -ue` reports only the last command of a pipe, so a
    failing `bwa mem | samtools sort` could pass an empty BAM on."""
    assert _process_shell() == ["/bin/bash", "-euo", "pipefail"]
    # No process sets its own shell and loses the option, in its module or through a
    # withName block of the config.
    assert not re.search(SHELL_DIRECTIVE, _workflow_sources(), re.M)
    config = (WORKFLOW_DIR / "nextflow.config").read_text(encoding="utf-8")
    assert len(re.findall(SHELL_DIRECTIVE, config, re.M)) == 1


@pytest.mark.parametrize("line, directive", [
    ("    shell '/bin/sh'", True), ("    shell = ['/bin/sh']", True),
    ("    shell=['/bin/sh']", True), ("    shell:", False), ("    shellcheck", False),
])
def test_the_shell_override_check_sees_every_form(line, directive):
    assert bool(re.search(SHELL_DIRECTIVE, line, re.M)) is directive


def test_a_failure_inside_a_pipe_fails_under_the_process_shell():
    import shutil
    import subprocess

    if shutil.which("bash") is None:
        pytest.skip("needs bash")
    flags = _process_shell()[1:]
    script = "false | cat > /dev/null"
    assert subprocess.run(["bash", "-ue", "-c", script]).returncode == 0  # noqa: S603, S607
    assert subprocess.run(["bash", *flags, "-c", script]).returncode != 0  # noqa: S603, S607


def _fastqc_parse_script(zipfile: Path) -> str:
    """The script of FASTQC_PARSE as Nextflow runs it: `$zipfile` filled in, `\\$` unescaped."""
    module = (WORKFLOW_DIR / "modules" / "trimming_qc.nf").read_text(encoding="utf-8")
    process = re.search(r"process FASTQC_PARSE \{(.*?)\n\}", module, re.S).group(1)
    script = re.search(r'script:\s*"""(.*?)"""', process, re.S).group(1)
    return script.replace("$zipfile", str(zipfile)).replace("\\$", "$")


def test_a_corrupt_fastqc_report_fails_the_task(tmp_path):
    """#150/#168: a real process script with a command failing inside its pipe. Under
    `bash -ue` a corrupt zip gave a mean quality of 0 (aggressive trimming); under the
    process shell the task fails."""
    import shutil
    import subprocess
    import zipfile

    if shutil.which("bash") is None or shutil.which("unzip") is None:
        pytest.skip("needs bash and unzip")
    good = tmp_path / "s_1_fastqc.zip"
    with zipfile.ZipFile(good, "w") as z:
        z.writestr("s_1_fastqc/fastqc_data.txt", ">>Per base sequence quality\tpass\n"
                   "#Base\tMean\n1\t30.0\n2\t34.0\n>>END_MODULE\n")
    corrupt = tmp_path / "corrupt_fastqc.zip"
    corrupt.write_bytes(good.read_bytes()[:40])
    flags = _process_shell()[1:]

    def run(shell_flags, zip_path):
        return subprocess.run(  # noqa: S603, S607 - the module's own script
            ["bash", *shell_flags, "-c", _fastqc_parse_script(zip_path)],
            capture_output=True, text=True, cwd=tmp_path)

    done = run(flags, good)
    assert (done.returncode, done.stdout.strip()) == (0, "32")
    assert run(["-ue"], corrupt).stdout.strip() == "0"  # the failure Nextflow did not see
    assert run(flags, corrupt).returncode != 0
