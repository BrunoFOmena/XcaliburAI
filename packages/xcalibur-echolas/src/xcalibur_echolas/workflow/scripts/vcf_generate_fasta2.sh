#!/usr/bin/env bash

set -euo pipefail

VCF="$1"
REF="$2"          # Mantido apenas para compatibilidade com o pipeline
SAMPLES="$3"
OUTDIR="$4"

mkdir -p "$OUTDIR"

##############################
# Validação das entradas
##############################

[[ -f "$VCF" ]] || { echo "Erro: VCF não encontrado."; exit 1; }
[[ -f "$SAMPLES" ]] || { echo "Erro: samples.list não encontrado."; exit 1; }

##############################
# Verifica se há SNPs
##############################

if [[ $(bcftools view -H "$VCF" | wc -l) -eq 0 ]]; then
    echo "Nenhum SNP encontrado no VCF."
    exit 1
fi

##############################
# Extrai matriz de genótipos
##############################

TMP=$(mktemp)

bcftools query \
    -f '%CHROM\t%POS\t%REF\t%ALT[\t%GT]\n' \
    "$VCF" > "$TMP"

##############################
# Lê nomes das amostras
##############################

mapfile -t SAMPLE_NAMES < "$SAMPLES"

##############################
# Inicializa FASTAs
##############################

for sample in "${SAMPLE_NAMES[@]}"; do
    echo ">$sample" > "${OUTDIR}/${sample}.fasta"
done

##############################
# Constrói sequências SNP
##############################

# Cada genótipo vira uma base (issue #123, mudança em relação ao ECHOLAS original):
#   homozigoto (0/0, 1/1, 2/2...) -> a base do alelo;
#   heterozigoto (0/1, 1/2...)    -> o código IUPAC dos dois alelos (A/G -> R, C/T -> Y...),
#                                    que o IQ-TREE trata como ambiguidade;
#   ausente ou parcial (./., ./1) -> N, assim como alelos que não são uma base A/C/G/T
#                                    (um REF N deixa 0/0 e 0/1 como N; 1/1 é o ALT).
# Genótipo com número de alelos diferente de 2 (haploide "1", triploide "0/1/1") também é
# N: a chamada é diploide (HaplotypeCaller --ploidy 2), então um caso desses indica que a
# ploidia mudou. O script conta esses genótipos e avisa no stderr, sem falhar (#144).
# O original escrevia o ALT para 0/1, o que deixava um heterozigoto idêntico a um
# homozigoto alternativo naquela coluna.
awk -v outdir="$OUTDIR" '
BEGIN{
    OFS="\t"
    iupac["AG"]="R"; iupac["CT"]="Y"; iupac["CG"]="S"
    iupac["AT"]="W"; iupac["GT"]="K"; iupac["AC"]="M"
}

function base_of(index_, ref, alts){
    if(index_ == "0") return ref
    if(index_ ~ /^[1-9][0-9]*$/ && (index_ in alts)) return alts[index_]
    return ""
}

function code(gt, ref, alts,    parts, n, a, b){
    n = split(gt, parts, /[\/|]/)
    if(n != 2){
        if(gt !~ /^[.\/|]*$/) not_diploid++
        return "N"
    }
    a = toupper(base_of(parts[1], ref, alts))
    b = toupper(base_of(parts[2], ref, alts))
    if(a !~ /^[ACGT]$/ || b !~ /^[ACGT]$/) return "N"
    if(a == b) return a
    return (a < b) ? iupac[a b] : iupac[b a]
}

{
    ref=$3

    split($4,alts,",")

    for(i=5;i<=NF;i++){

        sample=i-4

        printf "%s", code($i, ref, alts) >> outdir"/seq_"sample

    }

}

END{
    if(not_diploid > 0)
        printf "vcf_generate_fasta2: %d genotype(s) without exactly 2 alleles written as N; " \
               "variants are called as diploid, check the ploidy\n", not_diploid > "/dev/stderr"
}
' "$TMP"

##############################
# Junta cabeçalho + sequência
##############################

for i in "${!SAMPLE_NAMES[@]}"; do

    seqfile="${OUTDIR}/seq_$((i+1))"

    tr -d '\n' < "$seqfile" >> "${OUTDIR}/${SAMPLE_NAMES[$i]}.fasta"

    echo >> "${OUTDIR}/${SAMPLE_NAMES[$i]}.fasta"

    rm "$seqfile"

done

rm "$TMP"