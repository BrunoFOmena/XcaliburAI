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
    assert "`scripts/vcf_generate_fasta2.sh` (#123)" in scientific and "IUPAC" in scientific
    assert "`modules/variant_filtering.nf` (#124)" in scientific


# -- genotypes in the alignment (issue #123) ------------------------------------------------

FASTA_SCRIPT = WORKFLOW_DIR / "scripts" / "vcf_generate_fasta2.sh"
# Stands in for bcftools on a "VCF" that already holds the query output
# (CHROM POS REF ALT GT...): `view -H` lists the records, `query` prints them.
FAKE_BCFTOOLS_QUERY = """#!/bin/sh
for last; do :; done
cat "$last"
"""


def alignment(tmp_path: Path, records: list[str], samples: list[str],
              stderr: list[str] | None = None) -> dict[str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    fake = bin_dir / "bcftools"
    fake.write_text(FAKE_BCFTOOLS_QUERY)
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    vcf = tmp_path / "records.tsv"
    vcf.write_text("".join(f"{r}\n" for r in records))
    names = tmp_path / "samples.list"
    names.write_text("".join(f"{s}\n" for s in samples))
    out = tmp_path / "fasta"
    done = subprocess.run(  # noqa: S603 - fixed arguments
        ["bash", str(FASTA_SCRIPT), str(vcf), "-", str(names), str(out)],
        capture_output=True, text=True, env={"PATH": f"{bin_dir}:/usr/bin:/bin"},
    )
    assert done.returncode == 0, done.stderr
    if stderr is not None:
        stderr.append(done.stderr)
    return {s: (out / f"{s}.fasta").read_text().splitlines()[1] for s in samples}


def test_heterozygotes_are_iupac_codes_not_the_alt_allele(tmp_path):
    # Before #123, 0/1 was written as the ALT base, the same as 1/1.
    records = [
        "c\t1\tA\tG\t0/0\t0/1\t1/1\t./.\t1|0",
        "c\t2\tC\tT\t0/1\t0|0\t1/1\t./1\t0/0",
        "c\t3\tg\tc,a\t1/2\t2/2\t0/2\t1/1\t0/0",  # soft-masked, multiallelic
    ]
    seqs = alignment(tmp_path, records, ["S1", "S2", "S3", "S4", "S5"])
    assert seqs == {"S1": "AYM", "S2": "RCA", "S3": "GTR", "S4": "NNC", "S5": "RCG"}


@pytest.mark.parametrize("pair, code", [("A,G", "R"), ("C,T", "Y"), ("C,G", "S"),
                                        ("A,T", "W"), ("G,T", "K"), ("A,C", "M")])
def test_every_pair_of_bases_has_its_code_in_both_orders(tmp_path, pair, code):
    ref, alt = pair.split(",")
    records = [f"c\t1\t{ref}\t{alt}\t0/1", f"c\t2\t{alt}\t{ref}\t1|0"]
    assert alignment(tmp_path, records, ["S"]) == {"S": code * 2}


def test_every_record_is_one_column_even_for_indels(tmp_path):
    # An ALT longer than one base was written whole and shifted the sample's sequence.
    records = ["c\t1\tA\tAT\t0/0\t1/1\t0/1", "c\t2\tC\tT\t1/1\t0/0\t0/1"]
    seqs = alignment(tmp_path, records, ["S1", "S2", "S3"])
    assert seqs == {"S1": "AT", "S2": "NC", "S3": "NY"}
    assert len({len(s) for s in seqs.values()}) == 1


def test_genotypes_that_are_not_diploid_are_n_with_a_warning(tmp_path):
    """#144: calls are diploid; a haploid or triploid genotype means the ploidy changed,
    so it is written as N and counted on stderr instead of vanishing silently."""
    records = ["c\t1\tA\tG\t1\t0\t0/1/1\t.\t1/1"]
    err: list[str] = []
    seqs = alignment(tmp_path, records, ["S1", "S2", "S3", "S4", "S5"], stderr=err)
    assert seqs == {"S1": "N", "S2": "N", "S3": "N", "S4": "N", "S5": "G"}
    assert "3 genotype(s) without exactly 2 alleles" in err[0]  # "." is missing, not one


def test_diploid_genotypes_give_no_warning(tmp_path):
    err: list[str] = []
    alignment(tmp_path, ["c\t1\tA\tG\t0/1\t./.\t1|1"], ["S1", "S2", "S3"], stderr=err)
    assert err == [""]


def test_a_reference_base_that_is_not_acgt_is_n_except_for_the_alt(tmp_path):
    # REF N (#144): 0/0 and 0/1 have no base to write; 1/1 is the ALT base.
    records = ["c\t1\tN\tA\t0/0\t0/1\t1/1"]
    assert alignment(tmp_path, records, ["S1", "S2", "S3"]) == {"S1": "N", "S2": "N", "S3": "A"}
