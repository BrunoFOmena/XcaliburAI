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
# A task script may escape characters of the path (a space as "\ "), so it is unescaped
# first, by sed reading the scripts one by one: a script without a final newline does not
# join its last line to the next one's first, as cat would. The name is the last path
# component, taken with sed: counting the prefix length with ${#cache} (characters) and
# cutting with cut -c (bytes in GNU coreutils) disagree on a non-ASCII path.
pattern=$(printf '%s/' "$cache" | sed 's/[][\.*^$+?(){}|]/\\&/g')
used=$(
    find "$root" -path '*/work/*/*/.command.run' -type f -print0 2>/dev/null \
        | xargs -0 -r sed -e 's/\\\(.\)/\1/g' -- 2>/dev/null \
        | grep -oE -- "${pattern}[^/\"' [:space:]]+" \
        | sed 's|.*/||' \
        | sort -u || true
)
if [ -z "$used" ]; then
    echo "no task under $root activates an environment of $cache; nothing removed"
    exit 0
fi

entries=()
for entry in "$cache"/*; do
    [ -e "$entry" ] && entries+=("$entry")
done
# Leave before expanding an empty array: with set -u, bash before 4.4 (macOS) fails on it.
if [ "${#entries[@]}" -eq 0 ]; then
    echo "conda cache $cache is empty; nothing to prune"
    exit 0
fi
# Second guard: names were found, but none is an entry of the cache. Something does not
# match (a path written differently), so nothing is removed rather than everything.
matched=0
for entry in "${entries[@]}"; do
    grep -qxF -- "$(basename "$entry")" <<<"$used" && matched=$((matched + 1))
done
if [ "$matched" -eq 0 ]; then
    echo "no entry of $cache matches what the tasks activated; nothing removed"
    exit 0
fi

kept=0
removed=0
for entry in "${entries[@]}"; do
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
