"""SNP filters of the PCA and the tree (issue #124): depth masks a genotype, not the site.

The commands are read from modules/variant_filtering.nf and, when bcftools is installed,
run on a small VCF with each case. The CI's test job has no bcftools, so there only the
module is checked; the e2e test runs the pipeline.
"""

import gzip
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from xcalibur_echolas import plugin

MODULE = plugin().workflow_path.parent / "modules" / "variant_filtering.nf"
BCFTOOLS = shutil.which("bcftools") or os.environ.get("XCALIBUR_TEST_BCFTOOLS")


def _script(process: str) -> str:
    text = MODULE.read_text(encoding="utf-8")
    body = re.search(rf"process {process} \{{(.*?)\n\}}", text, re.S).group(1)
    script = body.split('"""')[1]
    return "\n".join(line for line in script.splitlines() if "bcftools index" not in line)


def test_depth_masks_the_genotype_and_quality_drops_the_site():
    script = _script("SNP_FILTER_STRICT")
    assert "-e 'QUAL<30'" in script
    assert "-S . -e 'FMT/DP<10'" in script  # the genotype becomes ./.
    assert "QUAL<30 || FORMAT/DP<10" not in script  # the original dropped the site
    assert """-i 'GT="alt"'""" in script


def test_tree_keeps_homozygous_alt_sites_with_at_most_20_percent_missing():
    assert """-i '(GT="1/1" || GT="1|1") && F_MISSING <= 0.2'""" in _script("SNP_FILTER_PHYLO")
    assert "-e 'F_MISSING > 0.1'" in _script("SNP_FILTER_PCA")  # unchanged


HEADER = (
    "##fileformat=VCFv4.2\n##contig=<ID=c,length=100>\n"
    '##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">\n'
    '##FORMAT=<ID=DP,Number=1,Type=Integer,Description="Depth">\n'
    "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tS1\tS2\tS3\tS4\tS5\n"
)
CASES = [  # POS, QUAL, genotypes
    (10, 500, "1/1:30 1/1:30 0/0:5 0/0:30 0/0:30"),  # one low-depth sample
    (20, 500, "1/1:30 0/0:30 0/0:30 0/0:30 0/0:30"),  # clean
    (30, 500, "0/1:30 0/1:30 0/0:30 0/0:30 0/0:30"),  # heterozygous only
    (40, 20, "1/1:30 0/0:30 0/0:30 0/0:30 0/0:30"),  # low QUAL
    (50, 500, "1/1:5 0/0:30 0/0:30 0/0:30 0/0:30"),  # the only ALT is masked
    (60, 500, "1/1:30 1/1:30 0/0:5 ./.:0 0/0:30"),  # 2 of 5 missing
    (70, 500, "1|1:30 0|0:30 0/0:30 0/0:30 0/0:30"),  # phased homozygous ALT (#151)
    (80, 500, "0|1:30 1|0:30 0/0:30 0/0:30 0/0:30"),  # phased heterozygous only
]


def _run(script: str, vcf: Path, out_dir: Path) -> tuple[dict[int, list[str]], Path]:
    out_dir.mkdir()
    bin_dir = str(Path(BCFTOOLS).parent)
    subprocess.run(["bash", "-euo", "pipefail", "-c", script.replace("$vcf", str(vcf))],  # noqa: S603
                   cwd=out_dir, check=True, env={"PATH": f"{bin_dir}:/usr/bin:/bin"})
    (output,) = out_dir.glob("*.vcf.gz")
    rows = {}
    for line in gzip.open(output, "rt"):
        if not line.startswith("#"):
            fields = line.rstrip("\n").split("\t")
            rows[int(fields[1])] = [g.split(":")[0] for g in fields[9:]]
    return rows, output


@pytest.mark.skipif(BCFTOOLS is None, reason="needs bcftools")
def test_filters_on_each_case(tmp_path):
    vcf = tmp_path / "in.vcf"
    vcf.write_text(HEADER + "".join(
        f"c\t{pos}\t.\tA\tG\t{qual}\t.\t.\tGT:DP\t" + gts.replace(" ", "\t") + "\n"
        for pos, qual, gts in CASES))
    strict, kept = _run(_script("SNP_FILTER_STRICT"), vcf, tmp_path / "strict")
    assert strict == {
        10: ["1/1", "1/1", "./.", "0/0", "0/0"],  # kept, S3 masked (dropped before #124)
        20: ["1/1", "0/0", "0/0", "0/0", "0/0"],
        30: ["0/1", "0/1", "0/0", "0/0", "0/0"],
        60: ["1/1", "1/1", "./.", "./.", "0/0"],
        70: ["1|1", "0|0", "0/0", "0/0", "0/0"],
        80: ["0|1", "1|0", "0/0", "0/0", "0/0"],
    }
    phylo, _ = _run(_script("SNP_FILTER_PHYLO"), kept, tmp_path / "phylo")
    # 30 and 80: heterozygous only; 60: 40% missing; 70: phased 1|1 (dropped before #151)
    assert sorted(phylo) == [10, 20, 70]
