"""Tree model of ECHOLAS (issue #52): the SNP alignment plus the genome's invariant sites."""

import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from xcalibur_echolas import plugin
from xcalibur_echolas.results import summarize_tree

WORKFLOW_DIR = plugin().workflow_path.parent
SCRIPT = WORKFLOW_DIR / "scripts" / "constant_sites.sh"
MODULE = WORKFLOW_DIR / "modules" / "pca_phylogeny.nf"

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")

# Stands in for `bcftools query -f 'V\t%REF\n' <vcf>`: the "VCF" holds one REF per line.
FAKE_BCFTOOLS = """#!/bin/sh
for last; do :; done
while read -r ref; do printf 'V\\t%s\\n' "$ref"; done < "$last"
"""


def _process(name: str) -> str:
    text = MODULE.read_text(encoding="utf-8")
    return re.search(rf"process {name} \{{(.*?)\n\}}", text, re.S).group(1)


def constant_sites(tmp_path: Path, reference: str, refs: list[str]) -> subprocess.CompletedProcess:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    fake = bin_dir / "bcftools"
    fake.write_text(FAKE_BCFTOOLS)
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    vcf = tmp_path / "sites.txt"
    vcf.write_text("".join(f"{r}\n" for r in refs))
    ref = tmp_path / "ref.fa"
    ref.write_text(reference)
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin"}
    return subprocess.run(  # noqa: S603 - fixed arguments
        ["bash", str(SCRIPT), str(vcf), str(ref)], capture_output=True, text=True, env=env
    )


def test_counts_each_base_of_the_reference_minus_the_alignment_columns(tmp_path):
    # 2 contigs, soft-masked bases and an N; 3 SNP columns (REF A, A, G).
    reference = ">c1 first\nACGTacgtNN\nAAAA\n>c2\nGGCC\n"
    done = constant_sites(tmp_path, reference, ["A", "A", "G"])
    assert done.returncode == 0, done.stderr
    # A: 2 + 4 - 2 = 4; C: 2 + 2 = 4; G: 2 + 2 - 1 = 3; T: 2.
    assert done.stdout == "4,4,3,2\n"


def test_records_that_are_not_one_base_are_not_columns(tmp_path):
    done = constant_sites(tmp_path, ">c\nACGT\n", ["AT", "N"])
    assert done.returncode == 0, done.stderr
    assert done.stdout == "1,1,1,1\n"


def test_more_columns_than_reference_bases_is_an_error(tmp_path):
    done = constant_sites(tmp_path, ">c\nACGT\n", ["A", "A"])
    assert done.returncode != 0
    assert "more VCF sites with REF A" in done.stderr


def test_the_tree_gets_the_invariant_sites_and_no_ascertainment_correction():
    tree = _process("PHYLO_TREE")
    assert "-m GTR+G \\" in tree
    assert "-fconst \\$(cat $constant_sites)" in tree
    # +ASC rejects a column where every sample has the ALT allele (issue #52).
    assert "+ASC" not in tree
    assert "$script_constant $vcf $ref" in _process("PHYLO_CONSTANT_SITES")
    text = MODULE.read_text(encoding="utf-8")
    assert "PHYLO_TREE(multi, constant)" in text


def test_total_length_of_a_tree_per_genome_site_is_not_rounded_to_zero(tmp_path):
    """Lengths per genome site are tiny (#52): 4 decimals would report this tree as 0.0001
    (and a smaller one as 0)."""
    tree = tmp_path / "t.treefile"
    tree.write_text("(A:0.0000133,B:0.0000133,(C:0.0000133,D:0.0000133)100/100:0.0000021);\n")
    assert summarize_tree(tree)["total_tree_length"] == pytest.approx(5.53e-5)


def test_notice_lists_the_tree_model_as_a_scientific_change():
    """Every change to ECHOLAS's scientific logic is listed in NOTICE.md (#95)."""
    notice = (WORKFLOW_DIR / "NOTICE.md").read_text(encoding="utf-8")
    scientific = notice.split("Changes to the scientific behaviour", 1)[1].split("---", 1)[0]
    assert "`modules/pca_phylogeny.nf` (#52)" in scientific and "-fconst" in scientific
    assert "`scripts/constant_sites.sh` was written for XcaliburAI" in notice

