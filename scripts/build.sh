#!/usr/bin/env bash
# Build ONE versioned artifact and publish it to the cluster.
# Usage: ./scripts/build.sh v2
# (Real world: docker build + docker push to Artifact Registry, usually in CI.)
set -euo pipefail
cd "$(dirname "$0")/.."
VERSION="${1:?usage: build.sh vX[.Y[.Z]]}"
# Versions end up inside manifests: accept only the strict format.
[[ "$VERSION" =~ ^v[0-9]{1,4}(\.[0-9]{1,4}){0,2}$ ]] || { echo "invalid version: $VERSION" >&2; exit 1; }
docker build -q --build-arg APP_VERSION="$VERSION" -t "silo-app:$VERSION" app/ >/dev/null
echo "  ✓ built silo-app:$VERSION"
./scripts/load-image.sh "silo-app:$VERSION"
