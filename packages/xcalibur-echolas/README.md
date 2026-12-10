# xcalibur-echolas

XcaliburAI domain package for Leishmania population genomics (ECHOLAS). Install it next to `xcalibur-ai` and the domain is discovered automatically.

The Nextflow pipeline in [`src/xcalibur_echolas/workflow`](src/xcalibur_echolas/workflow) is adapted from [MCamposDA/ECHOLAS](https://github.com/MCamposDA/ECHOLAS) and distributed under the MIT License; see [NOTICE.md](src/xcalibur_echolas/workflow/NOTICE.md). The rest of this package is AGPL-3.0-or-later, like the core.

Limitation: variant calling assumes a diploid organism (`HaplotypeCaller --ploidy 2`).

## Trimming (mode AUTO)

AUTO picks a path per sample from the mean quality FastQC reports (the mean of its per-base rows). FastQC runs on each file, so a paired-end sample has two values, R1's and R2's: the **lower** one decides (#48), because the trimming applies to both mates and the worse one, usually R2, is what needs it. A pair with R1 at Q36 and R2 at Q27 takes `pe_intermediate`, in every run. A single-end sample uses the value of its only file.

A FastQC report that cannot be read (a corrupt or truncated zip) stops the run at `FASTQC_PARSE` (#150): the pipeline does not retry it, so fix or remove the file and resume. Before #150 the failure was lost in the `unzip -p | awk` pipe, and the sample got a mean of 0 and the aggressive path. A readable report with no per-base quality rows still gives 0.

| Path | Chosen when | Tool and parameters |
|---|---|---|
| `pe_conservative` | paired, mean >= Q30 | Trimmomatic `ILLUMINACLIP:TruSeq3-PE.fa:2:30:10:2:True TRAILING:15 SLIDINGWINDOW:4:15 MINLEN:50` |
| `pe_intermediate` | paired, Q25-Q30 | fastp `--cut_tail --cut_right -W 4 -M 15 -q 15 -u 40 -l 50`, adapters, poly-G/X, low complexity |
| `pe_aggressive` | paired, < Q25 | the same plus `--cut_front` and `--complexity_threshold 30` |
| `se_basic` | single-end, >= Q28 | fastp `--cut_tail -W 4 -M 15 -q 15 -u 40 -l 36` |
| `se_aggressive` | single-end, < Q28 | fastp `--cut_front --cut_tail --cut_right -W 4 -M 15 -q 15 -u 40 -l 50`, poly-G/X, low complexity 30 |

The fastp paths **trim** low-quality bases with a 4-base sliding window at Q15 and only then filter what is left (#81). Before, they only filtered: with `--qualified_quality_phred 30` and fastp's 40% limit, a sample of low quality could lose nearly all its reads. Q15, the window and the 50 bp minimum follow the read processing of Franssen et al. 2020 (eLife 9:e51243) for the *L. donovani* complex (Trimmomatic `TRAILING:15 SLIDINGWINDOW:4:15 MINLEN:50`, which is fastp `--cut_tail --cut_right -M 15`). Studies of variant calling find quality trimming changes few calls (Bush 2020, Microbial Genomics 7:000434; Liu et al. 2012, BMC Genomics) and gentle thresholds lose less data (MacManes 2014, Front. Genet. 5:13), since BWA-MEM soft-clips poor read ends and HaplotypeCaller weighs each base by its quality. A benchmark with known truth (#83) found the fastp paths within 0.3% of the best configuration tested in every scenario.

The conservative path uses the same Q15 thresholds, as Trimmomatic options: they are Franssen et al.'s own (#93). Its former Q20 (`LEADING:20 TRAILING:20 SLIDINGWINDOW:4:20 MINLEN:36`) dropped every read of a sample at Q20 throughout. In the benchmark of #83, Q15 called fewer wrong variants: 3.6 ± 3.0 fewer per 1000 with the quality decaying to Q10, and 11.1 ± 6.3 fewer at 10x. The cost is small: 0.6 ± 0.6 more per 1000 with short inserts, because `MINLEN:50` drops inserts under 50 bp.

The conservative path keeps both mates of a pair that reads into the adapter (`keepBothReads`, the `:2:True` of `ILLUMINACLIP`, #92). Without it, Trimmomatic keeps only R1 in palindrome mode and writes it to the unpaired output, which the pipeline does not use, so samples with short inserts lost those pairs: 28% of them in the benchmark of #83.

## SNPs of the PCA and the tree

Both start from the biallelic SNPs of the joint VCF (`strain_snps_filtered.vcf.gz`). A site under QUAL 30 is dropped. A genotype under depth 10 becomes missing (`./.`), and the site stays for the other samples (#124); the original dropped the site for every sample, so one poorly covered sample erased a SNP from the whole cohort. A site whose ALT carriers were all masked is dropped. Then:

| VCF | Keeps a site when |
|---|---|
| PCA (`strain_snps_Fpca.vcf.gz`) | at most 10% of the genotypes are missing |
| Tree (`strain_snps_Fphylo.vcf.gz`) | at least one sample is homozygous ALT (`1/1`, or `1|1` when phased) and at most 20% of the genotypes are missing |

The tree leaves out sites with heterozygous calls only: in mostly clonal *Leishmania* they are often mapping artefacts (paralogues, collapsed repeats). The 20% limit lets one sample be missing in cohorts of 5 to 9; maximum-likelihood trees tolerate moderate missing data (Wiens & Morrill 2011, Syst Biol 60:719). Masked genotypes enter the alignment as `N`, and PLINK 1.9 does not impute missing genotypes for the PCA: each pair of samples in its relationship matrix is computed from the SNPs both have (checked against its `--make-rel` output, #153). With the 10% limit of the PCA, a cohort of up to 9 samples loses a site from the PCA when a single genotype is masked, as before #124. The masked genotypes keep the INFO `AC`, `AN` and `AF` of the joint call in `strain_snps_filtered.vcf.gz` and the files after it: `bcftools filter -S .` does not recompute them, and no step of the pipeline reads them.

## Phylogeny model

The tree (`results/phylogeny/tree/phylogeny/strain_tree.treefile`) is a maximum-likelihood tree from IQ-TREE 2.3.6 with **`GTR+G`**, 1000 ultrafast bootstraps (UFBoot) and 1000 SH-aLRT replicates. The alignment (`strain_snps_multialignment.fasta`) has one column per site of the phylogeny VCF (`strain_snps_Fphylo.vcf.gz`), so it holds almost only variable sites. The rest of the genome is given to IQ-TREE as **invariant sites**: `PHYLO_CONSTANT_SITES` counts the A, C, G and T of the **callable** reference positions where no sample has a variant (`results/phylogeny/constant_sites.txt`, passed as `-fconst A,C,G,T`). Branch lengths are therefore **substitutions per callable site**: a sample with one private SNP in a 32 Mb *Leishmania* genome, nearly all of it callable, gets a terminal branch of about 3e-8, and `read_tree` reports the total length with significant digits so it does not round to 0.

A position is callable (#125) when the GVCF of a sample holds it in a reference block (genotype `0/0`) whose lowest depth (`MIN_DP`) is at least 10, the depth limit of the SNPs, in at least 80% of the samples, the missing-data limit of the tree's SNPs (`F_MISSING <= 0.2`). The variable and constant columns therefore pass the same limits. Positions of any record of the joint VCF (`strain_raw.vcf.gz`) are left out, filtered SNPs and indels included: some sample differs there, or the call is uncertain. `results/phylogeny/callable_sites.tsv` holds the counts (A/C/G/T positions of the reference, callable positions, those with a VCF record, constant sites), and `read_tree` returns them as `sites`. The counts come from the GVCFs the pipeline already writes: no extra genotyping step, a single pass over each GVCF and the reference.

Why (issue #52): with only variable sites and no correction, the model overestimates the rate of change, the branch between clades saturates and a private SNP can be placed on an internal branch, which left some terminal branches near zero (about 2e-6 against 0.04 for samples with the same number of private SNPs). The ascertainment-bias correction `+ASC` is not used because IQ-TREE rejects it when a column is constant among the samples, which happens whenever every sample carries the ALT allele of a site (three such sites in the synthetic test data). Assumptions: a callable position counts as identical to the reference in every sample, including the up to 20% of samples that miss it (a SNP column gives them `N`), and including a sample whose GVCF holds a variant record there that `GenotypeGVCFs` did not emit (for example under QUAL 30); a reference block counts whole or not at all, so a block that dips under depth 10 anywhere is left out; bases other than A/C/G/T in the reference are not counted. Before #125 every reference position outside the VCF counted, with no coverage or filtered SNPs, which made the branches shorter. Each genotype is one alignment column (#123): a homozygous call is its base, a heterozygous call is the IUPAC code of its two bases (A/G is `R`, C/T is `Y`, and so on), which IQ-TREE reads as an ambiguity, and a missing or partial call is `N`. The original wrote a heterozygous call as the ALT base, the same as a homozygous ALT.

Validation (#122): the maintainer of the original ECHOLAS ([MCamposDA/ECHOLAS](https://github.com/MCamposDA/ECHOLAS)) reviewed the model of #52 and approved it. Giving IQ-TREE the constant-site counts (`-fconst`) is equivalent to the full alignment and preferred over `+ASC`; `GTR+G`, the original's model, stays fixed (ModelFinder `-m MFP` would need its own issue, with a comparison of the results). The changes the review asked for were made afterwards: callable positions only (#125), so the scale is now substitutions per callable site rather than per genome site; heterozygous calls as IUPAC codes (#123); and the phylogeny's SNP filter (#124).

Genotypes without exactly two alleles (haploid `1`, triploid `0/1/1`) are `N` in the alignment too: calls are diploid (`--ploidy 2`), so such a genotype means the ploidy changed, and `PHYLO_FASTA_GENERATION` writes how many it found to its log (#144). A reference base other than A/C/G/T leaves `0/0` and `0/1` as `N`, while `1/1` is the ALT base.

## Running environment

The pipeline runs in either of two ways, with the same tool versions:

| Profile | Tools come from | Needs |
|---|---|---|
| `standard` (default) | One conda environment per process, created by Nextflow from each process's `conda` directive | Nextflow and conda/mamba/micromamba |
| `docker` | The ECHOLAS image; conda is not used | Nextflow and Docker |

Combine profiles with a comma: `xcalibur run echolas --profile docker ...` or `--profile test,docker` for the synthetic smoke test.

### Pinned versions

| Tool | Version | Tool | Version |
|---|---|---|---|
| FastQC | 0.12.1 | GATK | 4.6.2.0 |
| Trimmomatic | 0.40 | Picard | 3.1.1 |
| fastp | 1.0.1 | IQ-TREE | 2.3.6 |
| BWA | 0.7.17 | PLINK | 1.9.0b.7.7 |
| samtools | 1.19.2 | R | 4.5.3 (ggplot2 4.0.4, dplyr 1.2.1) |
| bcftools | 1.19 | unzip, coreutils | 6.0, 9.12 |

They are written in three places that tests keep equal (`tests/test_echolas_container.py`): the `conda` directive of each process (`workflow/modules/*.nf`), the environment files [`workflow/envs/echolas.yml`](src/xcalibur_echolas/workflow/envs/echolas.yml) and [`echolas-pca.yml`](src/xcalibur_echolas/workflow/envs/echolas-pca.yml), and their explicit locks (`*.linux-64.lock`, every package with its build and md5). PLINK and R live in a separate environment because samtools/bcftools 1.19 need zlib < 1.3 and R 4.5 needs zlib >= 1.3.

### The image

Each release publishes the image of its version on the GitHub Container Registry, so `-profile docker` pulls it instead of building it:

```bash
docker pull ghcr.io/brunofomena/xcalibur-echolas:<version>
```

To build it yourself (a version not released yet, or to check a change):

```bash
cd packages/xcalibur-echolas
docker build -f docker/Dockerfile --build-arg VERSION=0.0.0 -t ghcr.io/brunofomena/xcalibur-echolas:0.0.0 .
docker run --rm ghcr.io/brunofomena/xcalibur-echolas:0.0.0 bash /opt/echolas/check-tools.sh /opt/echolas/envs
```

- [`docker/Dockerfile`](docker/Dockerfile) installs both locks on `mambaorg/micromamba:2.0.5-debian12-slim`, pinned by digest (`@sha256:...`), so a tag published again upstream cannot change the base; the build fails if any tool is missing or at another version ([`docker/check-tools.sh`](docker/check-tools.sh)). The list is kept in the image at `/opt/echolas/tool-versions.tsv`.
- The tag is the package version. It is set in `manifest.yaml` (`workflow.container`, recorded in each run's provenance as `container`) and in the `docker` profile of `nextflow.config`.
- Each run's record (`run-<id>.json`) lists, under `software.tools`, the version of every tool its tasks used: from the conda environments with `standard`, or from the image's `/opt/echolas/tool-versions.tsv` (named by the label `org.xcalibur.tool-versions`) with `docker`, together with the image id and digests.
- To change a version, edit the `.yml` file and the matching `conda` directive, then run `docker/lock.sh` (needs micromamba) to regenerate the locks.
- Publishing: publishing a GitHub release `vX.Y.Z` runs [`release-image.yml`](../../.github/workflows/release-image.yml), which builds the image from the tagged commit (it must be on `main`, and `X.Y.Z` must be the package version and the manifest's tag), pushes `ghcr.io/brunofomena/xcalibur-echolas:X.Y.Z`, checks every tool in the pushed image and adds `Image: ghcr.io/brunofomena/xcalibur-echolas:X.Y.Z@sha256:...` to the release notes. Run it again from the Actions tab (`workflow_dispatch`, with the tag) if it failed. The CI (`container` job) builds the image on every PR, checks the tools and runs the smoke test with `-profile test,docker`, without publishing it.
- The image is public: `docker pull` needs no login. If your copy of the package is private (a fork, or before its visibility was set), log in first with a token that has `read:packages`: `echo "$TOKEN" | docker login ghcr.io -u <user> --password-stdin`.
- A run records the image it used by digest: with `docker`, `software` in `run-<id>.json` holds the image's `RepoDigests` (`ghcr.io/brunofomena/xcalibur-echolas@sha256:...` once pulled from the registry), the same digest as in the release notes.

## Inputs

Both inputs are folders. `xcalibur plan` and `xcalibur run` check them before anything runs ([`validation.py`](src/xcalibur_echolas/validation.py)) and stop with exit code 2 and a message that names the file and the fix.

| Input | Rule |
|---|---|
| `reference` | Exactly one genome, `.fna`, `.fa` or `.fasta`, uncompressed, not empty. Index files (`.fai`, `.dict`, ...) are fine. |
| `raw_data` | gzip-compressed FASTQ, `.fastq.gz` or `.fq.gz` (any case), at the top level of the folder. Uncompressed files are an error. |
| Paired-end | `<sample>_R1` + `<sample>_R2`, `_1`/`_2`, or Illumina's `_R1_001`/`_R2_001`, in any case (`_r1` works). The tag is read only at the end of the name. Both mates must be there. |
| Single-end | `<sample>.fastq.gz`, without a mate tag. A sample cannot mix both layouts, nor have two files for the same mate (`A_R1` and `A_r1`, or `A.fastq.gz` and `A.fq.gz`). |
| Sample names | Everything before the mate tag and the extension: `A.v2_R1` is sample `A.v2`, `SRR_123_1` is `SRR_123`, `S8_10` is the single-end sample `S8_10`. Letters, digits, `.`, `_` and `-`, starting with a letter or digit. |
| Mate tag | Read only at the very end of the name, as `_R1`/`_R2`, `_1`/`_2` or `_R1_` plus exactly three digits. So `A_R1-x` and `A_R1_1234` have none (single-end samples with those names), and `S_R2_1` is sample `S_R2`, mate R1. Split chunks of one mate (`A_R1_001` + `A_R1_002`) are an error: concatenate them first. |
| Lanes | `X_L001_R1_001` and `X_L002_R1_001` are run as two samples (`X_L001`, `X_L002`) with a warning; merge the lanes first if they are one sample. |

The pipeline (`main.nf`) and the check (`validation.py`) use the same two patterns, and a test runs both on the same names.

Ignored: hidden files, the `_disabled/` folder and other subfolders (the pipeline does not read them; other subfolders give a warning), and files that are not FASTQ (warning). The check reads names, sizes and the first two bytes of each FASTQ (gzip signature) only.

## Agents and tools

| Agent | Role | Instructions | Tools |
|---|---|---|---|
| `echolas_executor` | execution | [`prompts/executor.md`](src/xcalibur_echolas/prompts/executor.md) | `describe_domain`, `plan_run`, `run_pipeline` (asks the user), `get_run_status`, `read_results` |
| `echolas_interpreter` | interpretation | [`prompts/interpreter.md`](src/xcalibur_echolas/prompts/interpreter.md) | `get_run_status`, `read_results` and the four tools below; it cannot run anything |

The executor validates the inputs through `plan_run` (the input check of this package) and does not run when they are invalid; it explains each error with its fix.

Result tools (agents see them as `echolas__<name>`). They read a finished run of the workspace by `run_id`, never leave the run directory and are *grounded*: every number the answer gives about the results must come from them, and an answer with an untraced number is corrected once and otherwise flagged.

| Tool | Reads | Returns |
|---|---|---|
| `summarize_run` | all of the below | Everything at once, plus the caveats that apply |
| `summarize_vcf` | `final` (PASS), `pca` or `phylo` VCF | Samples, variants by type and filter, multiallelic sites, per-contig counts, per-sample hom-ref/het/hom-alt/missing |
| `read_pca` | `.eigenval`, `.eigenvec` (PLINK) | Eigenvalues, each PC's share of the computed PCs, PC1/PC2 per sample |
| `read_tree` | `.treefile` (IQ-TREE) | Leaves, splits (bipartitions) with SH-aLRT/UFBoot, supported or not (SH-aLRT >= 80 and UFBoot >= 95), branch lengths, total length, the callable and constant sites behind the lengths, and `length_model`: what the lengths measure in this run (`per_callable_site`, `per_genome_site` before #125, `snp_only` before #52) |

Caveats are decided by the tool, not the model: fewer than 10 samples, samples with more than 20% missing genotypes, no heterozygous calls, PCA shares of a partial set of PCs, unsupported splits, what the branch lengths measure in this run (`branch_lengths`, #119: substitutions per callable site since #125; per genome site, with every position outside the VCF taken as identical to the reference, for a run of #52 with `constant_sites.txt` but no `callable_sites.tsv`; per alignment site (almost all variable) for a run before #52 with neither file, whose lengths are inflated and not comparable and whose topology is less reliable, so only well-supported splits should be presented), and diploid calling of an often aneuploid organism. The readers use only the Python standard library and stream large VCFs; long lists are cut at 50 items (200 for samples), with the count of what was left out.
