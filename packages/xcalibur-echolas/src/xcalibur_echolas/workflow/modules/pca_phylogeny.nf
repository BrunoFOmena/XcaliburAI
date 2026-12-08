////////////////////////////////////////////////////
// PCA
////////////////////////////////////////////////////

process RUN_PCA {

    conda "bioconda::plink=1.9.0b.7.7 conda-forge::r-base=4.5.3 conda-forge::r-ggplot2=4.0.4 conda-forge::r-dplyr=1.2.1"
    publishDir "results/pca", mode: 'copy'

    input:
    path vcf
    path script_pca
    path script_plot

    output:
    path "pca_output/*.eigenvec", emit: eigenvec
    path "pca_output/*.eigenval", emit: eigenval
    path "pca_output/*.pdf", emit: pdf
    path "pca_done.txt", emit: done

    script:
    """
    bash $script_pca \
        $vcf \
        strain \
        pca_output \
        $script_plot

    touch pca_done.txt
    """
}

process PHYLO_SAMPLES_LIST {

    conda "bioconda::bcftools=1.19"

    publishDir "results/phylogeny", mode: 'copy'

    input:
    path vcf

    output:
    path "samples.list"

    script:
    """
    bcftools query -l $vcf > samples.list
    """
}

process PHYLO_FASTA_GENERATION {

    conda "bioconda::bcftools=1.19"

    publishDir "results/phylogeny/fasta", mode: 'copy'

    input:
    tuple path(vcf), path(vcf_index)
    path samples
    tuple path(ref), path(index_files)
    path script_fasta

    output:
    path "fasta"

    script:
    """
    mkdir -p fasta

    bash $script_fasta \
        $vcf \
        $ref \
        $samples \
        fasta
    """
}

process PHYLO_HEADER_FIX {

    publishDir "results/phylogeny/fasta_fixed", mode: 'copy'

    input:
    path fasta_dir
    path script_header

    output:
    path "fasta_fixed"

    script:
    """
    cp -r $fasta_dir fasta_fixed

    bash $script_header fasta_fixed
    """
}

process PHYLO_CONCAT_CHR {

    publishDir "results/phylogeny/fasta_concat", mode: 'copy'

    input:
    path fasta_dir
    path script_concat

    output:
    path "fasta_concat"

    script:
    """
    mkdir -p fasta_concat

    bash $script_concat \
        $fasta_dir \
        fasta_concat
    """
}

process PHYLO_MULTIFASTA {

    publishDir "results/phylogeny", mode: 'copy'

    input:
    path fasta_concat

    output:
    path "strain_snps_multialignment.fasta"

    script:
    """
    cat ${fasta_concat}/*.fasta > strain_snps_multialignment.fasta
    """
}

// Invariant sites of the genome, which the SNP-only alignment leaves out (issue #52):
// only the callable positions (#125), the reference blocks of the GVCFs with the depth
// limit of SNP_FILTER_STRICT (DP 10) in at least the share of samples SNP_FILTER_PHYLO
// requires (F_MISSING <= 0.2), minus every record of the joint VCF.
process PHYLO_CONSTANT_SITES {

    conda "bioconda::bcftools=1.19"

    publishDir "results/phylogeny", mode: 'copy'

    input:
    tuple path(ref), path(index_files)
    path joint_vcf
    path gvcfs
    path script_constant

    output:
    path "constant_sites.txt", emit: counts
    path "callable_sites.tsv", emit: summary

    script:
    """
    bash $script_constant $ref $joint_vcf 10 0.2 callable_sites.tsv $gvcfs > constant_sites.txt
    """
}

// Model (issue #52): GTR+G on the SNP alignment plus the genome's invariant sites, given
// to IQ-TREE as counts per base (-fconst A,C,G,T). Branch lengths are substitutions per
// genome site. +ASC is not used: it rejects any column that is constant among the
// samples (a site where every sample carries the ALT allele), and an alignment of only
// variable sites without a correction saturates the branches.
process PHYLO_TREE {

    conda "bioconda::iqtree=2.3.6"
    publishDir "results/phylogeny/tree", mode: 'copy'

    input:
    path multifasta
    path constant_sites

    output:
    path "phylogeny"

    script:
    """
    mkdir -p phylogeny

    iqtree \
      -s $multifasta \
      -m GTR+G \
      -fconst \$(cat $constant_sites) \
      -B 1000 \
      --alrt 1000 \
      -nt AUTO \
      --prefix phylogeny/strain_tree
    """
}

workflow PCA_PHYLOGENY {

    take:
    vcf_pca
    vcf_phylo
    indexed_ref
    joint_vcf
    gvcfs

    main:

    ////////////////////////////////////////////////////
    // SCRIPTS (IMPORTANTE!)
    ////////////////////////////////////////////////////

    script_pca    = Channel.fromPath("${projectDir}/scripts/run_pca.sh")
    script_plot   = Channel.fromPath("${projectDir}/scripts/plot_pca.R")
    script_fasta  = Channel.fromPath("${projectDir}/scripts/vcf_generate_fasta2.sh")
    script_header = Channel.fromPath("${projectDir}/scripts/fasta_header.adjust.sh")
    script_concat = Channel.fromPath("${projectDir}/scripts/concat_chr.sh")
    script_constant = Channel.fromPath("${projectDir}/scripts/constant_sites.sh")

    ////////////////////////////////////////////////////
    // PCA
    ////////////////////////////////////////////////////

    pca = RUN_PCA(vcf_pca, script_pca, script_plot)
   
    ////////////////////////////////////////////////////
    // PHYLOGENY
    ////////////////////////////////////////////////////

    samples = PHYLO_SAMPLES_LIST(vcf_phylo.map{ it[0] })

    fasta = PHYLO_FASTA_GENERATION(
        vcf_phylo,
        samples,
        indexed_ref,
        script_fasta
    )

    header = PHYLO_HEADER_FIX(fasta, script_header)

    concat = PHYLO_CONCAT_CHR(header, script_concat)

    multi = PHYLO_MULTIFASTA(concat)

    constant = PHYLO_CONSTANT_SITES(
        indexed_ref,
        joint_vcf,
        gvcfs.map { sample, gvcf, tbi -> gvcf }.collect(),
        script_constant
    )

    tree = PHYLO_TREE(multi, constant.counts)

    ////////////////////////////////////////////////////
    // OUTPUT
    ////////////////////////////////////////////////////

    emit:
    pca_done = pca.done
    tree_done = tree
}
