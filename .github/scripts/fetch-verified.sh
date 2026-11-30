#!/usr/bin/env bash
# Download a file and install it only if its SHA-256 is the expected one (issue #51).
#
#   fetch-verified.sh URL SHA256 DEST
#
# The file is written to DEST (made executable) only after the checksum matches; on a
# mismatch nothing is installed and the script exits 1, so the CI step fails.
set -euo pipefail

if [ "$#" -ne 3 ]; then
    echo "usage: fetch-verified.sh URL SHA256 DEST" >&2
    exit 2
fi
url=$1
expected=$2
dest=$3

tmp=$(mktemp "${dest}.XXXXXX")
trap 'rm -f "$tmp"' EXIT
curl -fsSL --retry 3 -o "$tmp" "$url"
actual=$(sha256sum "$tmp" | cut -d' ' -f1)
if [ "$actual" != "$expected" ]; then
    echo "checksum mismatch for $url" >&2
    echo "  expected $expected" >&2
    echo "  got      $actual" >&2
    exit 1
fi
chmod +x "$tmp"
mv "$tmp" "$dest"
trap - EXIT
echo "verified $(basename "$dest") (sha256 $actual)"
