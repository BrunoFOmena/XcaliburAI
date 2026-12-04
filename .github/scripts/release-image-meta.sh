#!/usr/bin/env bash
# Image and version for a release tag (issue #71), printed as GitHub step outputs:
#   version=X.Y.Z
#   image=ghcr.io/brunofomena/xcalibur-echolas:X.Y.Z
# Fails unless the tag is vX.Y.Z, X.Y.Z is the package version (src/xcalibur/version.py)
# and the manifest's workflow.container is tagged X.Y.Z, so a release never publishes an
# image under a tag the pipeline does not ask for. Run from the repository root.
set -euo pipefail

tag="${1:?usage: release-image-meta.sh vX.Y.Z}"
if [[ ! "$tag" =~ ^v([0-9]+\.[0-9]+\.[0-9]+)$ ]]; then
  echo "::error::the release tag '$tag' is not vX.Y.Z" >&2
  exit 1
fi
version="${BASH_REMATCH[1]}"

package=$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' src/xcalibur/version.py)
image=$(sed -n 's/^  container: *//p' packages/xcalibur-echolas/src/xcalibur_echolas/manifest.yaml)
if [ "$package" != "$version" ]; then
  echo "::error::the tag is $tag, but src/xcalibur/version.py says '$package'" >&2
  exit 1
fi
if [ -z "$image" ] || [ "${image##*:}" != "$version" ]; then
  echo "::error::the manifest's image '$image' is not tagged $version" >&2
  exit 1
fi
echo "version=$version"
echo "image=$image"
