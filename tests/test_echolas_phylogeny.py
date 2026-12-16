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


def require_bash() -> None:
    """Only the tests that run a script need bash; the NOTICE and rounding tests do not."""
    if shutil.which("bash") is None:
        pytest.skip("needs bash")


# Stands in for `bcftools query`: each "VCF" already holds the query's output, one record
# per line. GVCF lines: CHROM POS END ALT GT MIN_DP; joint VCF lines: CHROM POS REF.
FAKE_BCFTOOLS = """#!/bin/sh
for last; do :; done
cat "$last"
"""
NOTICE = WORKFLOW_DIR / "NOTICE.md"
FILTERS = WORKFLOW_DIR / "modules" / "variant_filtering.nf"


def _process(name: str, module: Path = MODULE) -> str:
    text = module.read_text(encoding="utf-8")
    return re.search(rf"process {name} \{{(.*?)\n\}}", text, re.S).group(1)


def block(chrom: str, start: int, end: int | None, min_dp: int = 30, gt: str = "0/0",
          alt: str = "<NON_REF>") -> str:
    return f"{chrom}\t{start}\t{'.' if end is None else end}\t{alt}\t{gt}\t{min_dp}"


def constant_sites(tmp_path: Path, reference: str, gvcfs: list[list[str]],
                   joint: list[str] = (), max_missing: str = "0.2",
                   bcftools: str | None = None,
                   tmpdir: str | None = None) -> tuple[subprocess.CompletedProcess, dict]:
    """Runs the script; with ``bcftools`` unset, on query output through a fake bcftools."""
    require_bash()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    if bcftools:
        (bin_dir / "bcftools").unlink(missing_ok=True)
        (bin_dir / "bcftools").symlink_to(bcftools)
    else:
        fake = bin_dir / "bcftools"
        fake.write_text(FAKE_BCFTOOLS)
        fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
        paths = []
        for i, lines in enumerate(gvcfs):
            paths.append(tmp_path / f"s{i}.g.vcf.gz")
            paths[-1].write_text("".join(f"{line}\n" for line in lines))
        (tmp_path / "joint.vcf.gz").write_text("".join(f"{line}\n" for line in joint))
        gvcfs = paths
    ref = tmp_path / "ref.fa"
    ref.write_text(reference)
    summary = tmp_path / "callable_sites.tsv"
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin"}
    if tmpdir is not None:
        env["TMPDIR"] = tmpdir
    done = subprocess.run(  # noqa: S603 - fixed arguments
        ["bash", str(SCRIPT), str(ref), str(tmp_path / "joint.vcf.gz"), "10", max_missing,
         str(summary), *map(str, gvcfs)],
        capture_output=True, text=True, env=env, cwd=tmp_path,
    )
    values = {}
    if summary.exists():
        values = dict(line.split("\t") for line in summary.read_text().splitlines())
    return done, values


def test_counts_bases_callable_in_every_sample_minus_the_joint_vcf_records(tmp_path):
    # 2 contigs with soft-masked bases and Ns. S1 is callable everywhere; S2 only on
    # c1:1-10, so with 2 samples and max 20% missing only c1:1-10 counts. The joint VCF
    # has a SNP at 3 and a deletion of TAC at 4-6: positions 3-6 are not invariant.
    reference = ">c1 first\nACGTacgtAC\nGTACGTACGT\n>c2\nAAAANNAAAA\n"
    s1 = [block("c1", 1, 20), block("c2", 1, 10)]
    s2 = [block("c1", 1, 10, min_dp=12), block("c1", 11, 20, min_dp=3)]
    done, summary = constant_sites(tmp_path, reference, [s1, s2],
                                   joint=["c1\t3\tG", "c1\t4\tTAC"])
    assert done.returncode == 0, done.stderr
    # c1:1-2 and 7-10: A C | G T A C
    assert done.stdout == "2,2,1,1\n"
    assert summary == {
        "samples": "2", "min_dp": "10", "max_missing": "0.2", "min_samples_per_site": "2",
        "reference_acgt_positions": "28", "callable_positions": "10",
        "callable_positions_in_joint_vcf": "4", "constant_sites": "6",
        "constant_sites_acgt": "2,2,1,1",
    }


def test_a_site_may_miss_in_the_share_of_samples_the_tree_filter_allows(tmp_path):
    # Position 1 is callable in 4 of 5 samples (20% missing: kept), position 2 in 3 of 5.
    gvcfs = [[block("c", 1, 2)], [block("c", 1, 2)], [block("c", 1, 2)],
             [block("c", 1, 1)], []]
    done, summary = constant_sites(tmp_path, ">c\nAC\n", gvcfs)
    assert done.returncode == 0, done.stderr
    assert (done.stdout, summary["min_samples_per_site"]) == ("1,0,0,0\n", "4")
    done, summary = constant_sites(tmp_path, ">c\nAC\n", gvcfs, max_missing="0.4")
    assert (done.stdout, summary["min_samples_per_site"]) == ("1,1,0,0\n", "3")
    done, summary = constant_sites(tmp_path, ">c\nAC\n", gvcfs, max_missing="1")
    assert summary["min_samples_per_site"] == "1"  # never zero samples


def test_only_reference_blocks_with_enough_depth_are_callable(tmp_path):
    lines = [
        block("c", 1, 2, min_dp=9),                     # under the depth limit
        block("c", 3, 3, min_dp=10),                    # at the limit
        block("c", 4, None),                            # no END: one position
        block("c", 5, 5, gt="0/1", alt="T,<NON_REF>"),  # a variant record
        block("c", 6, 6, gt="./."),                     # no call
        block("c", 7, 7, gt="0|0"),                     # phased reference call
        "c\t8\t8\t<NON_REF>\t0/0\t.",                  # no MIN_DP
    ]
    done, summary = constant_sites(tmp_path, ">c\nAAAAAAAA\n", [lines])
    assert done.returncode == 0, done.stderr
    assert done.stdout == "3,0,0,0\n"  # positions 3, 4 and 7


def test_temporary_files_stay_in_the_working_directory_and_are_removed(tmp_path):
    """#153/#168: the sorted events go to the task directory, not /tmp, and are cleaned up.

    A TMPDIR that does not exist makes mktemp fail if the script uses it (sort already
    gets -T "$TMP")."""
    missing = str(tmp_path / "no-such-dir")
    done, _ = constant_sites(tmp_path, ">c\nACGT\n", [[block("c", 1, 4)]], tmpdir=missing)
    assert done.returncode == 0, done.stderr
    assert done.stdout == "1,1,1,1\n"
    assert not list(tmp_path.glob("constant_sites.*"))


@pytest.mark.parametrize("reference, gvcf", [
    (">c\nACGT\n", [block("other", 1, 4)]),  # contig not in the reference
    (">c\nACGT\n", [block("c", 2, 6)]),      # stretch past the end
])
def test_temporary_files_are_removed_when_the_script_fails(tmp_path, reference, gvcf):
    done, _ = constant_sites(tmp_path, reference, [gvcf], tmpdir=str(tmp_path / "none"))
    assert done.returncode != 0
    assert not list(tmp_path.glob("constant_sites.*"))


def test_overlapping_blocks_of_one_sample_count_once(tmp_path):
    # S1 alone would reach 2 samples at 3-4 if its blocks were counted twice.
    s1 = [block("c", 1, 4), block("c", 3, 6)]
    done, _ = constant_sites(tmp_path, ">c\nACGTAC\n", [s1, []])
    assert done.returncode == 0, done.stderr
    assert done.stdout == "0,0,0,0\n"
    done, _ = constant_sites(tmp_path, ">c\nACGTAC\n", [s1, []], max_missing="0.5")
    assert done.stdout == "2,2,1,1\n"


def test_contigs_that_do_not_match_the_reference_and_bad_limits_are_errors(tmp_path):
    done, _ = constant_sites(tmp_path, ">c\nACGT\n", [[block("other", 1, 4)]])
    assert done.returncode != 0
    assert "contig other is not in the reference" in done.stderr
    done, _ = constant_sites(tmp_path, ">c\nACGT\n>d\nAC\n", [[block("c", 3, 9)]])
    assert done.returncode != 0
    assert "c:3-9 goes past the end of contig c (4 bp)" in done.stderr
    done, _ = constant_sites(tmp_path, ">c\nACGT\n", [[block("c", 2, 6)]])  # last contig
    assert done.returncode != 0
    assert "c:2-6 goes past the end of contig c (4 bp)" in done.stderr
    done, _ = constant_sites(tmp_path, ">c\r\nACGT\r\n", [[block("c", 1, 4)]])
    assert done.returncode != 0
    assert "carriage returns (CR)" in done.stderr
    done, _ = constant_sites(tmp_path, ">c\nAC\rGT\n", [[block("c", 1, 4)]])  # lone CR
    assert done.returncode != 0
    assert "carriage returns (CR)" in done.stderr
    done, _ = constant_sites(tmp_path, ">c\nACGT\n>c\nAC\n", [[block("c", 1, 4)]])
    assert done.returncode != 0
    assert "contig c appears more than once in" in done.stderr
    done, _ = constant_sites(tmp_path, ">c\nACGT\n", [[block("c", 1, 4)]], max_missing="2")
    assert done.returncode != 0
    assert "max_missing must be between 0 and 1" in done.stderr


VCF_HEADER = (
    "##fileformat=VCFv4.2\n##contig=<ID=c,length=12>\n"
    '##INFO=<ID=END,Number=1,Type=Integer,Description="End">\n'
    '##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">\n'
    '##FORMAT=<ID=DP,Number=1,Type=Integer,Description="Depth">\n'
    '##FORMAT=<ID=MIN_DP,Number=1,Type=Integer,Description="Minimum depth">\n'
    "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\t{}\n"
)


@pytest.mark.bcftools
def test_real_gvcfs_and_joint_vcf(tmp_path, bcftools):
    """The script's own bcftools queries, on GVCFs as HaplotypeCaller writes them."""
    gvcfs = []
    for name, rows in {
        "S1": ["c\t1\t.\tA\t<NON_REF>\t.\t.\tEND=4\tGT:DP:MIN_DP\t0/0:20:15",
               "c\t5\t.\tC\tT,<NON_REF>\t300\t.\t.\tGT:DP\t1/1:20",
               "c\t6\t.\tG\t<NON_REF>\t.\t.\tEND=12\tGT:DP:MIN_DP\t0/0:20:15"],
        "S2": ["c\t1\t.\tA\t<NON_REF>\t.\t.\tEND=8\tGT:DP:MIN_DP\t0/0:20:15",
               "c\t9\t.\tA\t<NON_REF>\t.\t.\tEND=12\tGT:DP:MIN_DP\t0/0:4:2"],
    }.items():
        path = tmp_path / f"{name}.g.vcf"
        path.write_text(VCF_HEADER.format(name) + "".join(f"{r}\n" for r in rows))
        gvcfs.append(path)
    joint = tmp_path / "joint.vcf.gz"
    joint.write_text(VCF_HEADER.format("S1\tS2")
                     + "c\t5\t.\tC\tT\t300\t.\t.\tGT:DP\t1/1:20\t0/0:20\n"
                     + "c\t7\t.\tT\tC\t20\t.\t.\tGT:DP\t0/1:20\t0/0:20\n")
    done, summary = constant_sites(tmp_path, ">c\nACGTCGTAACGT\n", gvcfs,
                                   bcftools=bcftools)
    assert done.returncode == 0, done.stderr
    # Both samples are callable at 1-8 but S1 at 5, its SNP; 7 is a low-quality SNP of the
    # joint VCF (filtered later, still not invariant). S2's block at 9-12 has MIN_DP 2.
    # Left: A C G T . G . A
    assert done.stdout == "2,1,2,1\n"
    assert summary["callable_positions_in_joint_vcf"] == "1"
    assert summary["callable_positions"] == "7"
    assert summary["reference_acgt_positions"] == "12"


def test_the_tree_gets_the_invariant_sites_and_no_ascertainment_correction():
    tree = _process("PHYLO_TREE")
    assert "-m GTR+G \\" in tree
    assert "-fconst \\$(cat $constant_sites)" in tree
    # +ASC rejects a column where every sample has the ALT allele (issue #52).
    assert "+ASC" not in tree
    text = MODULE.read_text(encoding="utf-8")
    assert "PHYLO_TREE(multi, constant.counts)" in text


def test_constant_sites_use_the_limits_of_the_snp_filters():
    """A site enters the tree's constant columns under the same depth and missing-data
    limits as its SNP columns (#125)."""
    call = "$script_constant $ref $joint_vcf 10 0.2 callable_sites.tsv $gvcfs"
    assert call in _process("PHYLO_CONSTANT_SITES")
    assert "-S . -e 'FMT/DP<10'" in _process("SNP_FILTER_STRICT", FILTERS)
    assert "F_MISSING <= 0.2" in _process("SNP_FILTER_PHYLO", FILTERS)
    main = (WORKFLOW_DIR / "main.nf").read_text(encoding="utf-8")
    assert "indexed_ref,\n        genotyped,\n        alignment_out.gvcfs\n    )" in main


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
    assert "`modules/variant_filtering.nf` (#151)" in scientific and "1|1" in scientific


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
    require_bash()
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
    assert "without exactly 2 alleles" not in err[0]


def test_a_reference_base_that_is_not_acgt_is_n_except_for_the_alt(tmp_path):
    # REF N (#144): 0/0 and 0/1 have no base to write; 1/1 is the ALT base.
    records = ["c\t1\tN\tA\t0/0\t0/1\t1/1"]
    assert alignment(tmp_path, records, ["S1", "S2", "S3"]) == {"S1": "N", "S2": "N", "S3": "A"}
