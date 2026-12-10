#!/usr/bin/env bash
# Invariant sites of the genome for IQ-TREE's -fconst (issues #52 and #125), printed as
# "A,C,G,T": the count of each reference base at the callable positions where no sample
# differs from the reference.
#
# The alignment built by vcf_generate_fasta2.sh holds only the SNP sites. Without the
# invariant sites the model sees no constant column, overestimates the rate of change and
# distorts the branch lengths (#52). They must also be sites that were seen (#125):
# counting the whole genome adds regions with no coverage (repeats, telomeres, regions
# missing in a strain) and SNPs removed by the filters, and makes the branches short.
#
# A position is callable in a sample when the sample's GVCF holds it in a reference block
# (<NON_REF> only, genotype 0/0) whose MIN_DP is at least <min_dp>, the depth limit of
# the SNP filter (SNP_FILTER_STRICT). MIN_DP is the lowest depth in the block, so a block
# that dips under the limit anywhere is left out whole. A position is counted when it is
# callable in enough samples: at most <max_missing> of them may miss it, the limit on
# missing genotypes of the tree's SNPs (SNP_FILTER_PHYLO). Positions of any record of the
# joint VCF (SNPs, indels, filtered or not) are not invariant and are left out, and so
# are bases other than A/C/G/T (N, IUPAC codes).
#
# The summary file gets one "name<TAB>value" line per number: the limits used, the A/C/G/T
# positions of the reference, how many of them are callable, how many of those hold a
# joint VCF record, and the constant sites given to the tree.
#
# Usage: constant_sites.sh <reference.fasta> <joint.vcf.gz> <min_dp> <max_missing>
#                          <summary.tsv> <sample.g.vcf.gz>...

set -euo pipefail
export LC_ALL=C

if (( $# < 6 )); then
    echo "usage: constant_sites.sh <reference.fasta> <joint.vcf.gz> <min_dp> <max_missing> <summary.tsv> <gvcf>..." >&2
    exit 1
fi

REF="$1"
JOINT="$2"
MIN_DP="$3"
MAX_MISSING="$4"
SUMMARY="$5"
shift 5

for f in "$REF" "$JOINT" "$@"; do
    [[ -f "$f" ]] || { echo "constant_sites: file not found: $f" >&2; exit 1; }
done
[[ "$MIN_DP" =~ ^[0-9]+$ ]] || { echo "constant_sites: min_dp must be a whole number: $MIN_DP" >&2; exit 1; }
[[ "$MAX_MISSING" =~ ^(0(\.[0-9]+)?|1(\.0+)?)$ ]] \
    || { echo "constant_sites: max_missing must be between 0 and 1: $MAX_MISSING" >&2; exit 1; }

# Windows line endings (CRLF) would leave a \r on every contig name, which then matches no
# contig of the VCFs; a lone \r would also be counted as a base position.
if grep -q $'\r' "$REF"; then
    echo "constant_sites: $REF has carriage returns (CR), as in Windows line endings (CRLF); convert it to LF" >&2
    exit 1
fi

# Temporary files go to the working directory (the task's own, under Nextflow), not to
# /tmp: they grow with samples x GVCF blocks (about 30 MB for 8 samples on 32 Mb).
TMP=$(mktemp -d ./constant_sites.XXXXXX)
trap 'rm -rf "$TMP"' EXIT

N=$#
# Samples that must have a position: as in bcftools' F_MISSING <= max_missing, and at
# least one.
NEED=$(awk -v n="$N" -v m="$MAX_MISSING" 'BEGIN { k = n; while (k > 1 && (n - (k - 1)) / n <= m + 1e-9) k--; print k }')

# Contig order of the reference: the sort key of every interval. A repeated name would
# give the same contig two places in that order.
awk -v ref="$REF" '/^>/ {
        name = substr($1, 2)
        if (seen[name]++) {
            printf "constant_sites: contig %s appears more than once in %s\n", name, ref > "/dev/stderr"
            exit 1
        }
        print name "\t" ++i
    }' "$REF" > "$TMP/contigs"

# Interval events "contig_index position kind delta", kind c (callable in one sample) or
# v (a joint VCF record), each interval as +1 at its start and -1 after its end.
{
    for gvcf in "$@"; do
        bcftools query -f '%CHROM\t%POS\t%INFO/END\t%ALT\t[%GT]\t[%MIN_DP]\n' "$gvcf" \
        | awk -v min_dp="$MIN_DP" '
            # Overlapping blocks of one sample count once. The merge assumes the GVCF is
            # sorted by position within each contig, as HaplotypeCaller writes it.
            function flush() { if (chrom != "") print chrom "\t" start "\t" end }
            $4 == "<NON_REF>" && $5 ~ /^0([\/|]0)*$/ && $6 ~ /^[0-9]+$/ && $6 + 0 >= min_dp {
                e = ($3 ~ /^[0-9]+$/) ? $3 + 0 : $2 + 0
                if ($1 == chrom && $2 <= end + 1) { if (e > end) end = e; next }
                flush(); chrom = $1; start = $2 + 0; end = e
            }
            END { flush() }' \
        | awk '{ print $1 "\t" $2 "\tc\t1"; print $1 "\t" $3 + 1 "\tc\t-1" }'
    done
    bcftools query -f '%CHROM\t%POS\t%REF\n' "$JOINT" \
    | awk '{ print $1 "\t" $2 "\tv\t1"; print $1 "\t" $2 + length($3) "\tv\t-1" }'
} | awk 'NR == FNR { idx[$1] = $2; next }
         !($1 in idx) { printf "constant_sites: contig %s is not in the reference\n", $1 > "/dev/stderr"; exit 1 }
         { print idx[$1] "\t" $0 }' "$TMP/contigs" - \
  | sort -T "$TMP" -k1,1n -k3,3n > "$TMP/events"

# Sweep: the stretches covered by at least NEED samples, "contig start end in_vcf".
awk -v need="$NEED" '
    function emit(to) {
        if (cov >= need && pos < to) print chrom "\t" pos "\t" to - 1 "\t" (vcf > 0)
    }
    {
        if ($2 != chrom) { cov = 0; vcf = 0; chrom = $2; pos = $3 }
        else if ($3 != pos) { emit($3); pos = $3 }
        if ($4 == "c") cov += $5; else vcf += $5
    }' "$TMP/events" > "$TMP/callable"

# Bases of the reference in those stretches, in one pass over the FASTA. The stretches
# are read along with it (same contig order), so memory does not grow with the genome.
awk -v stretches="$TMP/callable" -v summary="$SUMMARY" -v samples="$N" -v need="$NEED" \
    -v min_dp="$MIN_DP" -v max_missing="$MAX_MISSING" '
    function next_stretch(   f) {
        have = (getline row < stretches) > 0
        if (have) { split(row, f, "\t"); sc = f[1]; ss = f[2] + 0; se = f[3] + 0; sv = f[4] + 0 }
    }
    BEGIN { split("A C G T", bases, " "); next_stretch() }
    function past_end() {
        printf "constant_sites: %s:%d-%d goes past the end of contig %s (%d bp)\n", \
               sc, ss, se, chrom, pos > "/dev/stderr"
        failed = 1
        exit 1
    }
    /^>/ {
        if (have && sc == chrom && chrom != "") past_end()
        chrom = substr($1, 2); pos = 0; next
    }
    {
        line = toupper($0); L = pos + 1; R = pos + length(line); pos = R
        for (i = 1; i <= 4; i++) { t = line; genome += gsub(bases[i], "", t) }
        while (have && sc == chrom && ss <= R) {
            a = ss > L ? ss : L
            b = se < R ? se : R
            part = substr(line, a - L + 1, b - a + 1)
            for (i = 1; i <= 4; i++) {
                t = part; c = gsub(bases[i], "", t)
                callable += c
                if (sv) in_vcf += c; else constant[bases[i]] += c
            }
            if (se <= R) next_stretch(); else break
        }
    }
    END {
        if (failed) exit 1
        if (have && sc == chrom) past_end()
        if (have) {  # cannot happen with unique contig names; kept as a safeguard
            printf "constant_sites: %s:%d is out of the order of the reference contigs\n", sc, ss > "/dev/stderr"
            exit 1
        }
        out = ""
        for (i = 1; i <= 4; i++) out = out (i > 1 ? "," : "") constant[bases[i]] + 0
        print out
        printf "samples\t%d\nmin_dp\t%d\nmax_missing\t%s\n", samples, min_dp, max_missing > summary
        printf "min_samples_per_site\t%d\n", need > summary
        printf "reference_acgt_positions\t%d\ncallable_positions\t%d\n", genome, callable > summary
        printf "callable_positions_in_joint_vcf\t%d\n", in_vcf > summary
        printf "constant_sites\t%d\nconstant_sites_acgt\t%s\n", callable - in_vcf, out > summary
    }' "$REF"
