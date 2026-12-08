nextflow.enable.dsl=2

params.mode = "AUTO"

////////////////////////////////////////////////////
/// FASTQC PRÉ
////////////////////////////////////////////////////

process FASTQC_RAW {

    conda "bioconda::fastqc=0.12.1"
    publishDir "results/fastqc/raw", mode: 'copy', pattern: "*.html"
    cpus 2

    input:
    tuple val(sample), val(mate), path(reads)

    output:
    tuple val(sample), val(mate), path("*.zip"), emit: zip
    tuple val(sample), path("*.html"), emit: html

    script:
    """
    fastqc $reads --threads ${task.cpus}
    """
}

////////////////////////////////////////////////////
/// EXTRAI Q MÉDIO DO FASTQC
////////////////////////////////////////////////////

process FASTQC_PARSE {

    conda "conda-forge::unzip=6.0"

    input:
    tuple val(sample), val(mate), path(zipfile)

    output:
    tuple val(sample), val(mate), stdout

    script:
    """
    unzip -p $zipfile */fastqc_data.txt | \
    awk '
    BEGIN{sum=0;count=0}
    /^>>Per base sequence quality/{flag=1;next}
    /^>>END_MODULE/{flag=0}
    flag && /^[0-9]/ {sum+=\$2; count++}
    END{if(count>0) print sum/count; else print 0}
    '
    """
}

////////////////////////////////////////////////////
/// TRIMMING PE CONSERVATIVE — TRIMMOMATIC
////////////////////////////////////////////////////

// keepBothReads (issue #92): in palindrome mode Trimmomatic finds pairs that read into the
// adapter (inserts shorter than the read) and by default keeps only R1, written to the
// unpaired file. Only *_paired.fastq.gz go on, so those pairs were lost. With
// ILLUMINACLIP:...:2:True (minAdapterLength 2, keepBothReads) both mates are kept,
// clipped to the insert. R2 then covers the same bases as R1; HaplotypeCaller does not
// count the overlap of a pair twice.
//
// Quality trimming (issue #93): Franssen et al. 2020 (eLife 9:e51243, L. donovani complex),
// "TRAILING:15 SLIDINGWINDOW:4:15 MINLEN:50", the same thresholds as the fastp paths. The
// original Q20 (LEADING:20 TRAILING:20 SLIDINGWINDOW:4:20 MINLEN:36) dropped every read of
// a sample at Q20 throughout. In the benchmark of #83, Q15 called fewer wrong variants:
// -3.6 +/- 3.0 per 1000 with the quality decaying to Q10, -11.1 +/- 6.3 at 10x; with
// inserts of ~110 bp, +0.6 +/- 0.6, because MINLEN:50 drops inserts under 50 bp.
process TRIM_PE_CONSERVATIVE {

    conda "bioconda::trimmomatic=0.40"
    publishDir "results/trimmed/pe_conservative", mode: 'copy'
    cpus 2
    memory '7 GB'

    input:
    tuple val(sample), path(r1), path(r2)

    output:
    tuple val(sample), path("*_paired.fastq.gz")

    script:
    """
    trimmomatic PE \
      -threads ${task.cpus} \
      -Xmx6G \
      $r1 $r2 \
      ${sample}_R1_paired.fastq.gz ${sample}_R1_unpaired.fastq.gz \
      ${sample}_R2_paired.fastq.gz ${sample}_R2_unpaired.fastq.gz \
      ILLUMINACLIP:TruSeq3-PE.fa:2:30:10:2:True \
      TRAILING:15 \
      SLIDINGWINDOW:4:15 \
      MINLEN:50
    """
}

////////////////////////////////////////////////////
/// TRIMMING PE INTERMEDIATE — FASTP
////////////////////////////////////////////////////

// fastp paths (issue #81): trim low-quality bases with a sliding window, then filter
// what is left, instead of dropping whole reads. Q15 with a 4-base window and a 50 bp
// minimum follow Franssen et al. 2020 (eLife 9:e51243, Leishmania donovani complex):
// Trimmomatic "TRAILING:15 SLIDINGWINDOW:4:15 MINLEN:50", i.e. fastp --cut_tail and
// --cut_right at Q15. Aggressive paths also trim the 5' end (--cut_front) and use a
// stricter low-complexity filter. -q 15 -u 40 are fastp's defaults, applied after cutting.
// --cut_tail is redundant next to --cut_right: --cut_right already cuts from the first
// low-quality window to the end. It is kept to mirror TRAILING:15 and changes no read: on
// simulated paired-end reads of four quality profiles (#83, #95), fastp wrote byte-identical
// output with and without it.
process TRIM_PE_INTERMEDIATE {

    conda "bioconda::fastp=1.0.1"
    publishDir "results/trimmed/pe_intermediate", mode: 'copy'
    cpus 4

    input:
    tuple val(sample), path(r1), path(r2)

    output:
    tuple val(sample), path("*_trimmed.fastq.gz")

    script:
    """
    fastp \
      -i $r1 -I $r2 \
      -o ${sample}_R1_trimmed.fastq.gz \
      -O ${sample}_R2_trimmed.fastq.gz \
      --cut_tail \
      --cut_right \
      --cut_window_size 4 \
      --cut_mean_quality 15 \
      --qualified_quality_phred 15 \
      --unqualified_percent_limit 40 \
      --length_required 50 \
      --detect_adapter_for_pe \
      --trim_poly_g \
      --trim_poly_x \
      --low_complexity_filter \
      --thread ${task.cpus}
    """
}

////////////////////////////////////////////////////
/// TRIMMING PE AGGRESSIVE — FASTP
////////////////////////////////////////////////////

process TRIM_PE_AGGRESSIVE {

    conda "bioconda::fastp=1.0.1"
    publishDir "results/trimmed/pe_aggressive", mode: 'copy'
    cpus 4

    input:
    tuple val(sample), path(r1), path(r2)

    output:
    tuple val(sample), path("*_trimmed.fastq.gz")

    script:
    """
    fastp \
      -i $r1 -I $r2 \
      -o ${sample}_R1_trimmed.fastq.gz \
      -O ${sample}_R2_trimmed.fastq.gz \
      --cut_front \
      --cut_tail \
      --cut_right \
      --cut_window_size 4 \
      --cut_mean_quality 15 \
      --qualified_quality_phred 15 \
      --unqualified_percent_limit 40 \
      --length_required 50 \
      --detect_adapter_for_pe \
      --trim_poly_g \
      --trim_poly_x \
      --low_complexity_filter \
      --complexity_threshold 30 \
      --thread ${task.cpus}
    """
}

////////////////////////////////////////////////////
/// TRIMMING SE BASIC — FASTP
////////////////////////////////////////////////////

process TRIM_SE_BASIC {

    conda "bioconda::fastp=1.0.1"
    publishDir "results/trimmed/se_basic", mode: 'copy'
    cpus 2

    input:
    tuple val(sample), path(read)

    output:
    tuple val(sample), path("*_trimmed.fastq.gz")

    script:
    """
    fastp \
      -i $read \
      -o ${sample}_trimmed.fastq.gz \
      --cut_tail \
      --cut_window_size 4 \
      --cut_mean_quality 15 \
      --qualified_quality_phred 15 \
      --unqualified_percent_limit 40 \
      --length_required 36 \
      --thread ${task.cpus}
    """
}

////////////////////////////////////////////////////
/// TRIMMING SE AGGRESSIVE — FASTP
////////////////////////////////////////////////////

process TRIM_SE_AGGRESSIVE {

    conda "bioconda::fastp=1.0.1"
    publishDir "results/trimmed/se_aggressive", mode: 'copy'
    cpus 2

    input:
    tuple val(sample), path(read)

    output:
    tuple val(sample), path("*_trimmed.fastq.gz")

    script:
    """
    fastp \
      -i $read \
      -o ${sample}_trimmed.fastq.gz \
      --cut_front \
      --cut_tail \
      --cut_right \
      --cut_window_size 4 \
      --cut_mean_quality 15 \
      --qualified_quality_phred 15 \
      --unqualified_percent_limit 40 \
      --length_required 50 \
      --trim_poly_g \
      --trim_poly_x \
      --low_complexity_filter \
      --complexity_threshold 30 \
      --thread ${task.cpus}
    """
}

////////////////////////////////////////////////////
/// FASTQC PÓS
////////////////////////////////////////////////////

process FASTQC_POST {

    conda "bioconda::fastqc=0.12.1"
    publishDir "results/fastqc/post", mode: 'copy', pattern: "*.html"
    cpus 2

    input:
    tuple val(sample), path(reads)

    output:
    tuple val(sample), path("*.zip"), emit: zip
    tuple val(sample), path("*.html"), emit: html

    script:
    """
    fastqc $reads --threads ${task.cpus}
    """
}

////////////////////////////////////////////////////
/// WORKFLOW PRINCIPAL
////////////////////////////////////////////////////

workflow TRIMMING_QC {

    take:
    reads   // tuple(sample, mate, file); mate is R1, R2 or SE (decided in main.nf)

    main:
    def mode = params.mode ?: "AUTO"

    ////////////////////////////////////////////////////
    // FASTQC PRÉ
    ////////////////////////////////////////////////////

    qc = FASTQC_RAW(reads)

    // One quality per sample (issue #48). FastQC runs per file, so a pair yields two
    // values, R1's and R2's; the LOWER one decides, since the trimming applies to both
    // mates and the worse one (usually R2) is what needs it. A single-end sample has one
    // file and keeps its own value. Grouping first makes the decision independent of
    // which FastQC ends first (before, join kept whichever mate arrived first).
    // groupKey carries how many files the sample has (2 for a pair, 1 for single-end), so
    // each sample is emitted as soon as its own FastQCs end; a plain groupTuple waits for
    // every FastQC of the batch before trimming any sample (issue #99).
    files_per_sample = reads
        .groupTuple(by: 0)
        .map { s, mates, files -> tuple(s, files.size()) }

    qmetrics = FASTQC_PARSE(qc.zip)
        .map { s, mate, q -> tuple(s, q.trim() as double) }
        .combine(files_per_sample, by: 0)
        .map { s, q, n -> tuple(groupKey(s, n), q) }
        .groupTuple()
        .map { key, qs -> tuple(key.toString(), qs.min()) }

    ////////////////////////////////////////////////////
    // PE / SE (the mate comes with each file from main.nf)
    ////////////////////////////////////////////////////

    grouped = reads.groupTuple(by: 0)

    paired = grouped
        .filter { sample, roles, files ->
            roles.contains("R1") && roles.contains("R2")
        }
        .map { sample, roles, files ->

            def r1 = files[ roles.indexOf("R1") ]
            def r2 = files[ roles.indexOf("R2") ]

            tuple(sample, r1, r2)
        }

    paired_samples = paired.map { s,r1,r2 -> s }

    single = grouped
        .filter { sample, roles, files ->
            !(roles.contains("R1") && roles.contains("R2"))
        }
        .flatMap { sample, roles, files ->
            files.collect { f -> tuple(sample, f) }
        }

    ////////////////////////////////////////////////////
    // AUTO MODE — PE
    ////////////////////////////////////////////////////

    if (mode == "AUTO") {

        pe = paired.combine(qmetrics, by: 0)

        TRIM_PE_CONSERVATIVE(
            pe.filter { s,r1,r2,q -> q >= 30 }
              .map { s,r1,r2,q -> tuple(s,r1,r2) }
        )

        TRIM_PE_INTERMEDIATE(
            pe.filter { s,r1,r2,q -> q < 30 && q >= 25 }
              .map { s,r1,r2,q -> tuple(s,r1,r2) }
        )

        TRIM_PE_AGGRESSIVE(
            pe.filter { s,r1,r2,q -> q < 25 }
              .map { s,r1,r2,q -> tuple(s,r1,r2) }
        )

        ////////////////////////////////////////////////////
        // AUTO MODE — SE
        ////////////////////////////////////////////////////

        se = single.combine(qmetrics, by: 0)

        TRIM_SE_BASIC(
            se.filter { s,r,q -> q >= 28 }
              .map { s,r,q -> tuple(s,r) }
        )

        TRIM_SE_AGGRESSIVE(
            se.filter { s,r,q -> q < 28 }
              .map { s,r,q -> tuple(s,r) }
        )
    }

    ////////////////////////////////////////////////////
    // FASTQC PÓS
    ////////////////////////////////////////////////////

    trimmed =
        TRIM_PE_CONSERVATIVE.out
        .mix(TRIM_PE_INTERMEDIATE.out)
        .mix(TRIM_PE_AGGRESSIVE.out)
        .mix(TRIM_SE_BASIC.out)
        .mix(TRIM_SE_AGGRESSIVE.out)

    FASTQC_POST(trimmed)

    emit:
    trimmed_reads = trimmed
}
