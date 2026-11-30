#!/usr/bin/env bash
# Remove from the conda cache the environments the last run did not activate (issue #51).
#
#   prune-conda-cache.sh CACHE_DIR RUN_ROOT
#
# The CI restores the cache through restore-keys when the conda directives change, so it
# would otherwise keep every environment of older directives forever. An environment is
# kept when a task script of the run (RUN_ROOT/**/work/*/*/.command.run) activates it.
# If no task references the cache at all, nothing is removed: better a big cache than an
# empty one because the scripts changed format.
set -euo pipefail

if [ "$#" -ne 2 ]; then
    echo "usage: prune-conda-cache.sh CACHE_DIR RUN_ROOT" >&2
    exit 2
fi
cache=${1%/}
root=$2

if [ ! -d "$cache" ]; then
    echo "no conda cache at $cache; nothing to prune"
    exit 0
fi

# Names of the cache entries the tasks activated ("<cache>/<name>" in a .command.run).
pattern=$(printf '%s/' "$cache" | sed 's/[][\.*^$+?(){}|]/\\&/g')
used=$(
    find "$root" -path '*/work/*/*/.command.run' -type f -print0 2>/dev/null \
        | xargs -0 -r grep -hoE -- "${pattern}[^/\"' [:space:]]+" 2>/dev/null \
        | cut -c "$((${#cache} + 2))-" \
        | sort -u || true
)
if [ -z "$used" ]; then
    echo "no task under $root activates an environment of $cache; nothing removed"
    exit 0
fi

kept=0
removed=0
for entry in "$cache"/*; do
    [ -e "$entry" ] || continue
    name=$(basename "$entry")
    if grep -qxF -- "$name" <<<"$used"; then
        kept=$((kept + 1))
    else
        echo "removing $name"
        rm -rf -- "$entry"
        removed=$((removed + 1))
    fi
done
echo "conda cache: kept $kept, removed $removed"
