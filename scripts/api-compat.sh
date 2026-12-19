#!/usr/bin/env bash
set -euo pipefail

# Compares openapi/overture.json with the latest release's, and fails when a
# change breaks API clients without a - **API:** line under Breaking Changes in
# the changelog. OASDIFF names the oasdiff image; CI pins it in ci.yml, where
# Renovate keeps it current.
: "${OASDIFF:?OASDIFF must name the oasdiff image}"

ROOT_DIR="$(git rev-parse --show-toplevel)"
cd "$ROOT_DIR"

tag="$(git ls-remote --tags --refs origin 'v*' | sed 's#.*refs/tags/##' | sort -V | tail -1)"
if ! git rev-parse --quiet --verify "refs/tags/$tag" > /dev/null; then
    # A full clone fetching with --depth would become shallow.
    depth=()
    if [ "$(git rev-parse --is-shallow-repository)" = true ]; then depth=(--depth=1); fi
    git fetch --no-tags "${depth[@]}" origin "refs/tags/$tag:refs/tags/$tag"
fi

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
git show "$tag:openapi/overture.json" > "$work/released.json"

status=0
docker run --rm -v "$work:/released:ro" -v "$ROOT_DIR/openapi:/current:ro" \
    "$OASDIFF" breaking --fail-on ERR /released/released.json /current/overture.json \
    > "$work/breaking.txt" || status=$?
if [ "$status" -eq 1 ]; then
    echo "The API changes incompatibly since $tag:"
    cat "$work/breaking.txt"
    uv run --locked python -m scripts.release_metadata --require-api-entry "$tag"
elif [ "$status" -ne 0 ]; then
    exit "$status"
fi
