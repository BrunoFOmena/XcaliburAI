#!/usr/bin/env bash
# Counts of A, C, G and T at the reference positions that are not columns of the SNP
# alignment, printed as "A,C,G,T" for IQ-TREE's -fconst (issue #52).
#
# The alignment built by vcf_generate_fasta2.sh holds only the VCF sites. Without the
# invariant sites the model sees no constant column, overestimates the rate of change and
# distorts the branch lengths (the branch between clades saturates and a private SNP can
# end up on an internal branch, leaving a terminal branch near zero). Every reference
# position that is not a VCF site is taken as invariant in all samples: positions filtered
# out or with no coverage count as reference. Bases other than A/C/G/T (N, IUPAC codes)
# are not counted.
#
# Each VCF record is one alignment column, so the subtraction is per record: a site split
# into several records (multiallelic split with `bcftools norm -m-`) would be subtracted
# twice. The phylogeny VCF comes from GATK, which keeps a multiallelic site in one record.
#
# Usage: constant_sites.sh <vcf> <reference.fasta>

set -euo pipefail

VCF="$1"
REF="$2"

[[ -f "$VCF" ]] || { echo "constant_sites: VCF not found: $VCF" >&2; exit 1; }
[[ -f "$REF" ]] || { echo "constant_sites: reference not found: $REF" >&2; exit 1; }

# The VCF's REF base of each alignment column ("V <base>"), then the reference sequence.
{
    bcftools query -f 'V\t%REF\n' "$VCF"
    awk '!/^>/' "$REF"
} | awk '
BEGIN { split("A C G T", bases, " ") }
$1 == "V" {
    ref = toupper($2)
    if (length(ref) == 1) used[ref]++
    next
}
{
    line = toupper($0)
    for (i = 1; i <= 4; i++) total[bases[i]] += gsub(bases[i], "", line)
}
END {
    out = ""
    for (i = 1; i <= 4; i++) {
        b = bases[i]
        n = total[b] - used[b]
        if (n < 0) {
            printf "constant_sites: more VCF sites with REF %s than %s bases in the reference\n", b, b > "/dev/stderr"
            exit 1
        }
        out = out (i > 1 ? "," : "") n
    }
    print out
}'
