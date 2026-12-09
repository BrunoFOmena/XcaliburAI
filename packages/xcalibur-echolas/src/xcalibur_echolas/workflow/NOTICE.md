# Third-party notice: ECHOLAS

The files in this directory (`main.nf`, `nextflow.config`, `modules/`, `scripts/`) are
adapted from **ECHOLAS**, https://github.com/MCamposDA/ECHOLAS, imported at commit
`cbd7884505ed34eae3d1dfc0db6a32d98ac059f3`, and are distributed under the MIT License below.
Exception: `scripts/constant_sites.sh` was written for XcaliburAI (#52, #125) and is not from ECHOLAS.

Changes made for XcaliburAI with no change to the scientific logic:

- `main.nf`: the input directories come from the `raw_data` and `reference` params
  instead of fixed `raw_data/` and `reference/` folders.
- `main.nf` and `modules/trimming_qc.nf` (#63): the sample and the mate come from a tag
  at the end of the file name only (`_R1`/`_R2`, `_1`/`_2`, `_R1_001`, any case), and the
  rest of the name, dots included, is the sample. `.fq.gz` and any-case extensions are
  read. `main.nf` passes the mate with each file, so `trimming_qc.nf` no longer re-reads
  it from the name. The original rule cut the name at the first `.`, removed every `_1`,
  `_2`, `_R1` and `_R2`, and looked for the mate anywhere in the name.
- `nextflow.config`: a `params` block with the defaults (`mode`, `raw_data`, `reference`).
- `nextflow.config` (#150): processes run with `bash -euo pipefail` instead of Nextflow's
  `bash -ue`, so a command that fails inside a pipe (`bwa mem | samtools sort`, the
  `bcftools` filters, `unzip -p | awk` of the FastQC report) fails the task instead of
  passing an empty or partial output on.
- `modules/pca_phylogeny.nf`: helper scripts are resolved from `${projectDir}/scripts/`,
  so the pipeline runs from any launch directory.
- `modules/trimming_qc.nf` (#99): the per-sample qualities are grouped with
  `groupKey(sample, number of files)`, so each sample is trimmed as soon as its own FastQCs
  end instead of after every FastQC of the batch. Each sample's path is unchanged.
- `scripts/vcf_generate_fasta2.sh` (#144): genotypes without exactly two alleles, which it
  writes as `N`, are counted in a warning on stderr; the alignment is unchanged.
- Line endings normalized to LF (four files were CRLF); content otherwise unchanged.
- Not imported: the web dashboard, the FastAPI backend, Docker files, and
  `scripts/vcf_generate_fasta.sh` (superseded by `vcf_generate_fasta2.sh`, not used by the pipeline).

Changes to the scientific behaviour (they change which reads and bases reach the
alignment, or how the results are computed):

- `modules/trimming_qc.nf` (#81): the fastp paths trim low-quality bases with a 4-base
  sliding window at Q15 (`--cut_tail`; `--cut_right` too, except on `TRIM_SE_BASIC`;
  `--cut_front` on the aggressive paths), then filter what is left with fastp's defaults (`-q 15 -u 40`). The
  original did not trim: it only filtered whole reads, at `--qualified_quality_phred 20`
  (`TRIM_SE_BASIC`), `25` (`TRIM_PE_INTERMEDIATE`) or `30` (`TRIM_PE_AGGRESSIVE`,
  `TRIM_SE_AGGRESSIVE`), with fastp's 40% limit, so a low-quality sample could lose most
  of its reads. Length minimums and the other filters are unchanged.
- `modules/trimming_qc.nf` (#48): AUTO decides a paired-end sample's path on the lower of
  the two mates' FastQC means. The original used one mate, whichever FastQC finished first.
- `modules/trimming_qc.nf` (#92): `TRIM_PE_CONSERVATIVE` sets `keepBothReads` in
  `ILLUMINACLIP` (`TruSeq3-PE.fa:2:30:10:2:True`). The original kept only R1 of a pair
  that reads into the adapter, in the unpaired output, so the pipeline lost the pair.
- `modules/trimming_qc.nf` (#93): `TRIM_PE_CONSERVATIVE` trims at Q15 like the fastp
  paths: `TRAILING:15 SLIDINGWINDOW:4:15 MINLEN:50`, after Franssen et al. 2020. The
  original used `LEADING:20 TRAILING:20 SLIDINGWINDOW:4:20 MINLEN:36`.
- `modules/pca_phylogeny.nf` (#52): the tree also gets the genome's invariant sites. A new
  process, `PHYLO_CONSTANT_SITES`, counts the A, C, G and T of the reference outside the
  alignment columns (`scripts/constant_sites.sh`, new), and `PHYLO_TREE` passes them to
  IQ-TREE as `-fconst`, so branch lengths are substitutions per genome site. The original
  ran `GTR+G` on the VCF sites only, which on the synthetic test data saturated the branch
  between the clades and left some terminal branches near zero. The model (`GTR+G`), UFBoot
  and SH-aLRT are unchanged.
  Since #125 the invariant sites are only the callable positions: reference blocks of the
  GVCFs with depth 10 or more in at least 80% of the samples, minus every record of the
  joint VCF. `main.nf` passes the joint VCF and the GVCFs to `PCA_PHYLOGENY` for this.
- `scripts/vcf_generate_fasta2.sh` (#123): a heterozygous genotype enters the tree's
  alignment as the IUPAC code of its two bases (`0/1` at A/G is `R`), and any genotype
  that is not two A/C/G/T bases is `N`, so each record is one column. The original wrote
  `0/1` as the ALT base, the same as `1/1`, and wrote an indel's ALT whole.
- `modules/variant_filtering.nf` (#124): in `SNP_FILTER_STRICT`, a genotype under depth
  10 becomes missing instead of dropping the site (`bcftools filter -S . -e 'FMT/DP<10'`),
  and sites left with no ALT genotype are dropped; `SNP_FILTER_PHYLO` also requires at
  most 20% missing genotypes (`F_MISSING <= 0.2`). The original dropped a site for every
  sample when one had `FORMAT/DP<10`. QUAL 30 and the `1/1` rule of the tree are unchanged.
- `modules/variant_filtering.nf` (#151): `SNP_FILTER_PHYLO` also takes a phased homozygous
  ALT (`1|1`): `GT="1/1"` does not match it in bcftools, so a site whose only homozygous
  ALT calls were phased (GATK phases nearby variants) left the tree.

---

MIT License

Copyright (c) 2026 MCamposDA

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
