"""End-to-end smoke test: the full ECHOLAS pipeline on synthetic data (issue #11).

Runs ``xcalibur run echolas --profile test`` for real (Nextflow + conda/micromamba, or the
ECHOLAS image with ``XCALIBUR_E2E_PROFILE=test,docker``) on the
dataset from ``tests/data/make_synthetic.py`` and checks that the filtered VCF holds exactly
the inserted variants with the right genotypes, and that the PCA and the tree are produced
and separate the two clades.

Not part of the default ``pytest`` run. Run it with ``pytest -m e2e`` (see CONTRIBUTING.md).

Environment:
    XCALIBUR_E2E_REQUIRED=1   fail, instead of skip, when Nextflow or micromamba is missing
    XCALIBUR_E2E_PROFILE      workflow profile(s) (default "test"; "test,docker" runs every
                              step in the ECHOLAS image, which must be built: issue #4)
    XCALIBUR_E2E_WORKDIR      keep the data and workspace there (the CI uploads it on failure);
                              must be new, empty or left by an earlier run of this test
    XCALIBUR_E2E_TIMEOUT      seconds before the run is stopped (default 900)
    XCALIBUR_E2E_SEED         seed of the synthetic dataset (default: make_synthetic.SEED);
                              any seed must pass, the CI runs the default one (#115)
    NXF_CONDA_CACHEDIR        where Nextflow keeps the conda environments (cache it)
"""

from __future__ import annotations

import gzip
import json
import os
import re
import shutil
import signal
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

DATA_DIR = Path(__file__).resolve().parents[1] / "data"
sys.path.insert(0, str(DATA_DIR))
import make_synthetic as synth  # noqa: E402

pytestmark = pytest.mark.e2e

DEFAULT_TIMEOUT = 900  # 15 minutes, the target of issue #11
GRACE = 60  # seconds xcalibur gets to stop Nextflow after SIGTERM
MARKER = ".xcalibur-e2e"  # marks a work directory this test may wipe
# What this test writes in its work directory; anything else there is someone's file.
OWN = {MARKER, "data", "workspace", "xcalibur.stderr.log"}
PROFILE = os.environ.get("XCALIBUR_E2E_PROFILE", "test")
USES_DOCKER = "docker" in PROFILE.split(",")


@pytest.fixture(autouse=True)
def _no_network():
    """Lift the suite's network block: conda environments are downloaded. (The block only
    patches this Python process; it is lifted so the intent is explicit.)"""


def _require_tools() -> None:
    needed = ("nextflow", "docker") if USES_DOCKER else ("nextflow", "micromamba")
    missing = [tool for tool in needed if shutil.which(tool) is None]
    if not missing:
        return
    message = f"end-to-end test needs {', '.join(missing)} on PATH"
    if os.environ.get("XCALIBUR_E2E_REQUIRED") == "1":
        pytest.fail(message)
    pytest.skip(message)


def _prepare_workdir(root: Path) -> None:
    """Make ``root`` an empty work directory for this run, marked as the test's own.

    Only a directory this test created earlier is wiped, never one picked by mistake:
    it must hold the marker and, at its top level, nothing but what the test writes
    (``OWN``). Files added there later are someone's, so the directory is refused, not
    wiped. Only the top level is checked: ``data/`` and ``workspace/`` are the test's own
    and are wiped with whatever is inside them.
    """
    if root.exists() and not root.is_dir():
        pytest.fail(f"XCALIBUR_E2E_WORKDIR={root} is a file, not a directory; pick a directory")
    if root.exists() and any(root.iterdir()):
        if not (root / MARKER).is_file():
            pytest.fail(f"{root} is not empty and was not created by this test; pick another")
        extra = sorted(p.name for p in root.iterdir() if p.name not in OWN)
        if extra:
            pytest.fail(
                f"{root} was created by this test but now also holds {', '.join(extra)}; "
                "move them away or pick another directory"
            )
        shutil.rmtree(root)
    root.mkdir(parents=True, exist_ok=True)
    (root / MARKER).write_text("created by tests/e2e/test_echolas_e2e.py; safe to delete\n")


def _seed() -> int:
    value = os.environ.get("XCALIBUR_E2E_SEED", "").strip()
    if not value:
        return synth.SEED
    try:
        return int(value)
    except ValueError:
        pytest.fail(f"XCALIBUR_E2E_SEED={value!r} is not an integer")


@pytest.fixture(scope="module")
def run(tmp_path_factory) -> dict:
    """Generate the data, run the pipeline once and return the paths."""
    _require_tools()
    base = os.environ.get("XCALIBUR_E2E_WORKDIR")
    root = Path(base) if base else tmp_path_factory.mktemp("e2e")
    _prepare_workdir(root)
    data = root / "data"
    variants = synth.generate(data, seed=_seed())
    workspace = root / "workspace"

    command = [
        sys.executable, "-c", "from xcalibur.cli import main; raise SystemExit(main())",
        "run", "echolas", "--profile", PROFILE, "--run-id", "smoke", "--json", "--no-color",
        "--workspace", str(workspace),
        "-i", f"raw_data={data / 'raw_data'}", "-i", f"reference={data / 'reference'}",
    ]  # fmt: skip
    timeout = int(os.environ.get("XCALIBUR_E2E_TIMEOUT", DEFAULT_TIMEOUT))
    with (root / "xcalibur.stderr.log").open("w") as err:
        proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=err, text=True)  # noqa: S603
        try:
            stdout, _ = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.send_signal(signal.SIGTERM)  # xcalibur stops Nextflow and its children
            try:
                proc.communicate(timeout=GRACE)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            pytest.fail(f"pipeline did not finish within {timeout}s (see {root})")

    run_dir = workspace / "runs" / "smoke"
    log = run_dir / "nextflow.log"
    tail = "\n".join(log.read_text().splitlines()[-40:]) if log.exists() else "(no log)"
    assert proc.returncode == 0, f"xcalibur run exited {proc.returncode}\n{tail}"
    result = json.loads(stdout)
    return {"result": result, "run_dir": run_dir, "variants": variants, "log_tail": tail,
            "raw_data": data / "raw_data"}


def _find(run_dir: Path, pattern: str) -> Path:
    matches = sorted(run_dir.glob(pattern))
    assert matches, f"no {pattern} in {run_dir}"
    return matches[0]


def _read_vcf(path: Path) -> tuple[list[str], dict[tuple[str, int, str, str], dict[str, str]]]:
    samples: list[str] = []
    calls = {}
    with gzip.open(path, "rt") as fh:  # BGZF is valid gzip
        for line in fh:
            if line.startswith("##"):
                continue
            fields = line.rstrip("\n").split("\t")
            if line.startswith("#"):
                samples = fields[9:]
                continue
            fmt = fields[8].split(":")
            genotypes = {
                s: dict(zip(fmt, v.split(":"), strict=False))["GT"].replace("|", "/")
                for s, v in zip(samples, fields[9:], strict=True)
            }
            calls[(fields[0], int(fields[1]), fields[3], fields[4])] = genotypes
    return samples, calls


def test_run_succeeds_with_every_output(run):
    result = run["result"]
    assert result["status"] == "succeeded"
    assert result["missing_outputs"] == [], run["log_tail"]
    record = json.loads(Path(result["record_path"]).read_text())
    assert record["status"] == "succeeded"
    command = record["command"]
    assert command[command.index("-profile") + 1] == PROFILE


def test_record_lists_the_tools_at_their_pinned_versions(run):
    """Issue #70: the record says which tool versions ran, in both profiles."""
    envs = Path(__file__).resolve().parents[2] / (
        "packages/xcalibur-echolas/src/xcalibur_echolas/workflow/envs")
    pinned = {}
    for name in ("echolas.yml", "echolas-pca.yml"):
        for dep in yaml.safe_load((envs / name).read_text())["dependencies"]:
            package, _, version = dep.partition("=")
            if version:
                pinned[package] = version
    software = json.loads(Path(run["result"]["record_path"]).read_text())["software"]
    tools = software["tools"]
    # Every step ran: the synthetic data take every trimming path (#77), fastp included.
    assert set(pinned) <= set(tools), software["notes"]
    for package, version in tools.items():
        assert pinned.get(package) == version, f"{package} ran {version}, not the pinned one"
    assert software["processes"]["PCA_PHYLOGENY:RUN_PCA"]
    if USES_DOCKER:
        (container,) = software["containers"]
        assert container["image"].startswith("ghcr.io/brunofomena/xcalibur-echolas:")
        assert container["id"].startswith("sha256:")


def test_auto_mode_takes_every_trimming_path(run):
    """Issue #77: each sample's quality profile leads AUTO down a different path; SA2's
    R2 is worse than its R1, and the lower mate decides (#48)."""
    trimmed = run["run_dir"] / "results" / "trimmed"
    expected = {s: p.trimming for s, p in synth.PROFILES.items()}
    assert sorted(p.name for p in trimmed.iterdir()) == sorted(set(expected.values()))
    found: dict[str, str] = {}
    for folder in trimmed.iterdir():
        for path in folder.glob("*.fastq.gz"):
            sample = re.sub(r"(_R[12])?_(paired|trimmed)\.fastq\.gz$", "", path.name)
            found[sample] = folder.name
    assert found == expected


def _reads(path: Path) -> int:
    with gzip.open(path, "rt") as handle:
        return sum(1 for _ in handle) // 4


def test_conservative_path_keeps_pairs_that_read_into_the_adapter(run):
    """#92, #106: SB1 has short-insert pairs; without keepBothReads Trimmomatic kept only
    their R1, in the unpaired output, and the pipeline lost them (17% of SB1's pairs)."""
    profile = synth.PROFILES["SB1"]
    assert profile.trimming == "pe_conservative" and profile.short_inserts > 0
    raw = _reads(run["raw_data"] / "SB1_R1.fastq.gz")
    short = raw - round(raw / (1 + profile.short_inserts))
    trimmed = run["run_dir"] / "results" / "trimmed" / "pe_conservative"
    kept = [_reads(trimmed / f"SB1_R{mate}_paired.fastq.gz") for mate in (1, 2)]
    assert kept[0] == kept[1]
    assert raw - kept[0] < short / 10, (raw, short, kept)  # the short pairs are kept


def test_vcf_has_exactly_the_inserted_variants(run):
    samples, calls = _read_vcf(_find(run["run_dir"], "results/filtering/final/strain_PASS.vcf.gz"))
    assert sorted(samples) == sorted(synth.SAMPLES)

    expected = {(v.contig, v.pos, v.ref, v.alt): v for v in run["variants"]}
    missing = sorted(set(expected) - set(calls))
    extra = sorted(set(calls) - set(expected))
    assert not missing, f"inserted variants not in the final VCF: {missing}"
    assert not extra, f"variants in the final VCF that were never inserted: {extra}"

    wrong = []
    for key, variant in expected.items():
        for sample in synth.SAMPLES:
            want = "1/1" if sample in variant.samples else "0/0"
            if calls[key][sample] != want:
                wrong.append((key, sample, calls[key][sample], want))
    assert not wrong, f"wrong genotypes (site, sample, got, expected): {wrong}"


def test_pca_separates_the_clades(run):
    pdf = _find(run["run_dir"], "results/pca/**/strain_PC1_PC2.pdf")
    assert pdf.read_bytes()[:4] == b"%PDF"
    eigenvec = _find(run["run_dir"], "results/pca/**/strain.eigenvec")
    pc1 = {}
    for line in eigenvec.read_text().splitlines():
        fields = line.split()
        if fields and fields[0] != "#FID":
            pc1[fields[1]] = float(fields[2])
    assert sorted(pc1) == sorted(synth.SAMPLES)
    signs = {clade: {pc1[s] > 0 for s in members} for clade, members in synth.CLADES.items()}
    assert all(len(s) == 1 for s in signs.values()), f"PC1 mixes the clades: {pc1}"
    assert signs["A"] != signs["B"], f"PC1 does not separate the clades: {pc1}"


def _leaf_sets(newick: str) -> tuple[set[str], list[set[str]]]:
    """All leaf names, and the leaf set below each internal node, of a Newick tree."""
    # Drop branch lengths (":0.01") and internal-node labels (support values after ")").
    text = re.sub(r":[^,();]*", "", newick.strip().rstrip(";"))
    text = re.sub(r"\)[^,();]+", ")", text)
    stack: list[set[str]] = [set()]
    clades: list[set[str]] = []
    for token in re.findall(r"[(),]|[^(),]+", text):
        if token == "(":
            stack.append(set())
        elif token == ")":
            clade = stack.pop()
            clades.append(clade)
            stack[-1] |= clade
        elif token != "," and token.strip():  # spaces between tokens are not leaves
            stack[-1].add(token.strip().strip("'"))
    return stack[0], clades


def test_tree_has_every_sample_and_both_clades(run):
    tree = _find(run["run_dir"], "results/phylogeny/tree/**/strain_tree.treefile")
    leaves, clades = _leaf_sets(tree.read_text())
    assert leaves == set(synth.SAMPLES)
    # IQ-TREE writes an unrooted tree: a clade shows up as one side of a split.
    splits = clades + [leaves - c for c in clades]
    for clade, members in synth.CLADES.items():
        assert set(members) in splits, f"clade {clade} is not a split of: {tree.read_text()}"


def _leaf_lengths(newick: str) -> dict[str, float]:
    """Length of each leaf's terminal branch in a Newick tree."""
    return {
        name.strip().strip("'"): float(length)
        for name, length in re.findall(r"[(,]\s*([^(),:;]+):([0-9.eE+-]+)", newick)
    }


def test_private_snps_give_terminal_branches_of_the_same_order(run):
    """Issue #52: without the invariant sites, a sample with a private SNP could get a
    terminal branch near zero (about 2e-6 against 0.04 for the others)."""
    tree = _find(run["run_dir"], "results/phylogeny/tree/**/strain_tree.treefile").read_text()
    lengths = _leaf_lengths(tree)
    private = {
        v.samples[0]
        for v in run["variants"]
        if v.kind == "snp" and len(v.samples) == 1
    }
    assert private, "the synthetic dataset has no private SNP"
    terminal = {s: lengths[s] for s in private}
    assert min(terminal.values()) > 1e-5, f"a private SNP got no terminal branch: {tree}"
    assert max(terminal.values()) / min(terminal.values()) < 10, f"branches differ: {tree}"
    constant = _find(run["run_dir"], "results/phylogeny/constant_sites.txt").read_text()
    assert sum(int(n) for n in constant.split(",")) > len(run["variants"])


def test_constant_sites_are_the_callable_positions(run):
    """Issue #125: the tree's constant sites are the callable positions with no variant.
    The synthetic samples cover nearly the whole genome, so nearly all of it counts."""
    summary = _find(run["run_dir"], "results/phylogeny/callable_sites.tsv").read_text()
    sites = dict(line.split("\t") for line in summary.splitlines())
    constant = _find(run["run_dir"], "results/phylogeny/constant_sites.txt").read_text()
    assert sites["constant_sites_acgt"] == constant.strip()
    genome, callable_ = int(sites["reference_acgt_positions"]), int(sites["callable_positions"])
    assert 0.9 * genome < callable_ < genome  # contig ends have low coverage
    assert int(sites["constant_sites"]) == callable_ - int(sites["callable_positions_in_joint_vcf"])
    assert sites["min_samples_per_site"] == "5"  # 6 samples, at most 20% missing


def test_tasks_run_with_pipefail(run):
    """#150: every task script Nextflow wrote runs with pipefail."""
    scripts = list((run["run_dir"] / "work").glob("*/*/.command.sh"))
    assert scripts, "no task scripts in the work directory"
    shebangs = {s.read_text().splitlines()[0] for s in scripts}
    assert shebangs == {"#!/bin/bash -euo pipefail"}, shebangs
