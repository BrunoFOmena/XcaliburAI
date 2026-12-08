#!/usr/bin/env bash
# Download and extract, one environment at a time, the packages of every conda directive
# of a Nextflow workflow (issue #107).
#
#   prefetch-conda-packages.sh WORKFLOW_DIR
#
# With a cold cache, Nextflow creates the environments of the pipeline in parallel, one
# `micromamba create` per process, and they all write to the same package folder
# (~/.local/share/mamba/pkgs). Two of them fetching the same package (openjdk for GATK and
# Picard, r-ggplot2...) now and then left it half written: "SHA256 doesn't match
# expectation", or an empty repodata_record.json. Fetching every package first, in series,
# leaves Nextflow's creates only the linking, which does not write to the package folder.
#
# The command is the one Nextflow runs (`conda.useMicromamba`, same channels in the same
# order) plus --download-only, so it resolves the same packages; the throwaway prefixes are
# removed. A directive that fails is tried once more before the script fails.
set -euo pipefail
set -f # the directives are split into words on purpose; never expand them as globs

if [ "$#" -ne 1 ]; then
    echo "usage: prefetch-conda-packages.sh WORKFLOW_DIR" >&2
    exit 2
fi
workflow=$1

# Every `conda "..."` directive of the workflow's .nf files, once each.
specs=$(
    find "$workflow" -name '*.nf' -type f -print0 \
        | { xargs -0 -r grep -hE '^[[:space:]]*conda[[:space:]]+"[^"]+"' -- || true; } \
        | sed -E 's/^[[:space:]]*conda[[:space:]]+"([^"]+)".*/\1/' \
        | sort -u
)
if [ -z "$specs" ]; then
    echo "no conda directive under $workflow; nothing to fetch"
    exit 0
fi

scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT

count=$(printf '%s\n' "$specs" | wc -l)
echo "fetching the packages of $count conda directives, one at a time"
start=$SECONDS
index=0
while IFS= read -r spec; do
    index=$((index + 1))
    for attempt in 1 2; do
        # shellcheck disable=SC2086 # a directive lists several packages
        if micromamba create --yes --quiet --download-only --prefix "$scratch/env-$index" \
            -c conda-forge -c bioconda $spec; then
            echo "[$index/$count] $spec"
            break
        fi
        if [ "$attempt" -eq 2 ]; then
            echo "::error::could not fetch the packages of: $spec" >&2
            exit 1
        fi
        echo "::warning::fetching '$spec' failed; trying once more" >&2
    done
    rm -rf "$scratch/env-$index"
done <<<"$specs"
echo "fetched in $((SECONDS - start)) s"
