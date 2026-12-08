process SNP_EXTRACTION {

    conda "bioconda::bcftools=1.19"

    publishDir "results/filtering/snps", mode: 'copy'

    input:
    path vcf

    output:
    path "strain_snps_raw.vcf.gz", emit: vcf
    path "strain_snps_raw.vcf.gz.tbi", emit: index

    script:
    """
    bcftools view \
      --types snps \
      --min-alleles 2 \
      --max-alleles 2 \
      -Oz \
      -o strain_snps_raw.vcf.gz \
      $vcf

    bcftools index -t strain_snps_raw.vcf.gz
    """
}

// Quality filter of the SNPs for the PCA and the tree. QUAL is a property of the site:
// a site under QUAL 30 is dropped. Depth is a property of each genotype (issue #124): a
// genotype under DP 10 becomes missing (./.), and the site stays for the other samples.
// The original dropped the site for every sample when one had DP < 10. A site whose
// ALT carriers were all masked is no longer a SNP and is dropped. Missing genotypes are
// limited downstream (F_MISSING in SNP_FILTER_PCA and SNP_FILTER_PHYLO).
process SNP_FILTER_STRICT {

    conda "bioconda::bcftools=1.19"

    publishDir "results/filtering/snps", mode: 'copy'

    input:
    path vcf

    output:
    path "strain_snps_filtered.vcf.gz", emit: vcf
    path "strain_snps_filtered.vcf.gz.tbi", emit: index

    script:
    """
    bcftools filter -e 'QUAL<30' -Ou $vcf \
      | bcftools filter -S . -e 'FMT/DP<10' -Ou \
      | bcftools view -i 'GT="alt"' -Oz -o strain_snps_filtered.vcf.gz

    bcftools index -t strain_snps_filtered.vcf.gz
    """
}

process SNP_FILTER_PCA {

    conda "bioconda::bcftools=1.19"

    publishDir "results/filtering/pca", mode: 'copy'

    input:
    path vcf

    output:
    path "strain_snps_Fpca.vcf.gz", emit: vcf
    path "strain_snps_Fpca.vcf.gz.tbi", emit: index

    script:
    """
    bcftools view \
      -e 'F_MISSING > 0.1' \
      -Oz \
      -o strain_snps_Fpca.vcf.gz \
      $vcf

    bcftools index -t strain_snps_Fpca.vcf.gz
    """
}

// SNPs of the tree. At least one sample must be homozygous ALT (1/1): in mostly clonal
// Leishmania, sites with heterozygous calls only are often mapping artefacts (paralogues,
// collapsed repeats), so they stay out, as in the original. Heterozygous calls at the
// sites that enter are written as IUPAC codes (#123). At most 20% of the samples may be
// missing at a site (#124): maximum-likelihood trees tolerate moderate missing data
// (Wiens & Morrill 2011, Syst Biol 60:719), and with 5-9 samples it still allows one.
// A homozygous ALT may be phased (1|1): GATK phases nearby variants, and bcftools'
// GT="1/1" does not match 1|1, which dropped such sites (#151).
process SNP_FILTER_PHYLO {

    conda "bioconda::bcftools=1.19"

    publishDir "results/filtering/phylo", mode: 'copy'

    input:
    path vcf

    output:
    path "strain_snps_Fphylo.vcf.gz", emit: vcf
    path "strain_snps_Fphylo.vcf.gz.tbi", emit: index

    script:
    """
    bcftools view \
      -i '(GT="1/1" || GT="1|1") && F_MISSING <= 0.2' \
      -Oz \
      -o strain_snps_Fphylo.vcf.gz \
      $vcf

    bcftools index -t strain_snps_Fphylo.vcf.gz
    """
}

process SELECT_VARIANTS {

    conda "bioconda::gatk4=4.6.2.0"
    publishDir "results/filtering/gatk", mode: 'copy'

    input:
    path vcf
    tuple path(ref), path(index_files)

    output:
    tuple path("strain_raw_snps.vcf.gz"), path("strain_raw_snps.vcf.gz.tbi"), emit: snps
    tuple path("strain_raw_indels.vcf.gz"), path("strain_raw_indels.vcf.gz.tbi"), emit: indels

    script:
    """
    if [ ! -f ${vcf}.tbi ]; then
        gatk IndexFeatureFile -I $vcf
    fi

    gatk SelectVariants \
      -R $ref \
      -V $vcf \
      --select-type-to-include SNP \
      -O strain_raw_snps.vcf.gz

    gatk SelectVariants \
      -R $ref \
      -V $vcf \
      --select-type-to-include INDEL \
      -O strain_raw_indels.vcf.gz

    gatk IndexFeatureFile -I strain_raw_snps.vcf.gz
    gatk IndexFeatureFile -I strain_raw_indels.vcf.gz
    """
}

process FILTER_SNPS_GATK {

    conda "bioconda::gatk4=4.6.2.0"

    publishDir "results/filtering/gatk", mode: 'copy'

    input:
    tuple path(vcf), path(tbi)
    tuple path(ref), path(index_files)

    output:
    path "strain_filtered_snps.vcf.gz", emit: vcf

    script:
    """
    gatk VariantFiltration \
      -R $ref \
      -V $vcf \
      -O strain_filtered_snps.vcf.gz \
      --filter-name "QD_lt_2" --filter-expression "QD < 2.0" \
      --filter-name "FS_gt_60" --filter-expression "FS > 60.0" \
      --filter-name "MQ_lt_40" --filter-expression "MQ < 40.0" \
      --filter-name "SOR_gt_3" --filter-expression "SOR > 3.0"
    """
}

process FILTER_INDELS_GATK {

    conda "bioconda::gatk4=4.6.2.0"

    publishDir "results/filtering/gatk", mode: 'copy'

    input:
    tuple path(vcf), path(tbi)
    tuple path(ref), path(index_files)

    output:
    path "strain_filtered_indels.vcf.gz", emit: vcf

    script:
    """
    gatk VariantFiltration \
      -R $ref \
      -V $vcf \
      -O strain_filtered_indels.vcf.gz \
      --filter-name "QD_lt_2" --filter-expression "QD < 2.0" \
      --filter-name "FS_gt_200" --filter-expression "FS > 200.0" \
      --filter-name "SOR_gt_10" --filter-expression "SOR > 10.0"
    """
}

process FINAL_MERGE {

    conda "bioconda::bcftools=1.19"

    publishDir "results/filtering/final", mode: 'copy'

    input:
    path snps
    path indels

    output:
    path "strain_PASS.vcf.gz", emit: vcf
    path "strain_PASS.vcf.gz.tbi", emit: index

    script:
    """
    bcftools view -f PASS $snps -Oz -o snps_pass.vcf.gz
    bcftools view -f PASS $indels -Oz -o indels_pass.vcf.gz

    bcftools index -t snps_pass.vcf.gz
    bcftools index -t indels_pass.vcf.gz

    bcftools concat -a snps_pass.vcf.gz indels_pass.vcf.gz -Oz -o merged.vcf.gz

    bcftools sort merged.vcf.gz -Oz -o strain_PASS.vcf.gz

    bcftools index -t strain_PASS.vcf.gz
    """
}

workflow VARIANT_FILTERING {

    take:
    joint_vcf
    indexed_ref

    main:

    snps_raw = SNP_EXTRACTION(joint_vcf)
    snps_filtered = SNP_FILTER_STRICT(snps_raw.vcf)

    SNP_FILTER_PCA(snps_filtered.vcf)
    SNP_FILTER_PHYLO(snps_filtered.vcf)

    selected = SELECT_VARIANTS(joint_vcf, indexed_ref)

    filtered_snps = FILTER_SNPS_GATK(
        selected.snps,
        indexed_ref
    )

    filtered_indels = FILTER_INDELS_GATK(
        selected.indels,
        indexed_ref
    )

    final_vcf = FINAL_MERGE(filtered_snps.vcf, filtered_indels.vcf)

    emit:
    vcf = final_vcf.vcf
    vcf_pca = SNP_FILTER_PCA.out.vcf
    vcf_phylo = SNP_FILTER_PHYLO.out.vcf.combine(SNP_FILTER_PHYLO.out.index)
}