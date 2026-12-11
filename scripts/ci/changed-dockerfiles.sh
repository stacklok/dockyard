#!/usr/bin/env bash
# Print the MCP server specs whose generated Dockerfile differs between the
# dockhand built at BASE_SHA and the dockhand built from the working tree.
#
# Usage: scripts/ci/changed-dockerfiles.sh BASE_SHA SPEC [SPEC...]
#
# Used by build-containers.yml when a toolhive dependency bump would
# otherwise rebuild every container. Dockerfile generation is the only way
# toolhive reaches a container image (the build context holds nothing but
# the generated Dockerfile), so a spec whose Dockerfile renders identically
# under both binaries would produce the same image and can be skipped.
#
# Both renders use the spec from the working tree, which isolates the effect
# of the dockhand/toolhive change from any edit to the spec itself. Specs
# that fail to render with either binary are printed as changed so the real
# build surfaces the error. Progress goes to stderr; stdout carries only the
# changed spec paths, one per line.
#
# If BASE_SHA is not a reachable commit (for example after a force-push),
# prints every spec so callers fall back to a full rebuild. Any other error
# exits non-zero.
set -euo pipefail

if [ "$#" -lt 2 ]; then
  echo "usage: $0 BASE_SHA SPEC [SPEC...]" >&2
  exit 2
fi

base_sha="$1"
shift

if ! git cat-file -e "${base_sha}^{commit}" 2>/dev/null; then
  echo "::warning::Base commit ${base_sha} is not reachable; treating every Dockerfile as changed" >&2
  printf '%s\n' "$@"
  exit 0
fi

work=$(mktemp -d)
cleanup() {
  git worktree remove --force "$work/base" >/dev/null 2>&1 || true
  rm -rf "$work"
}
trap cleanup EXIT

git worktree add --quiet --detach "$work/base" "$base_sha"

echo "Building dockhand at HEAD and at ${base_sha}" >&2
CGO_ENABLED=0 go build -o "$work/dockhand-head" ./cmd/dockhand
(cd "$work/base" && CGO_ENABLED=0 go build -o "$work/dockhand-base" ./cmd/dockhand)

changed=0
for spec in "$@"; do
  if ! "$work/dockhand-head" build --config "$spec" --output "$work/head.Dockerfile" >/dev/null 2>&1 \
    || ! "$work/dockhand-base" build --config "$spec" --output "$work/base.Dockerfile" >/dev/null 2>&1; then
    echo "  render failed, treating as changed: $spec" >&2
    echo "$spec"
    changed=$((changed + 1))
    continue
  fi
  if cmp -s "$work/head.Dockerfile" "$work/base.Dockerfile"; then
    echo "  unchanged: $spec" >&2
  else
    echo "  changed:   $spec" >&2
    diff -u "$work/base.Dockerfile" "$work/head.Dockerfile" >&2 || true
    echo "$spec"
    changed=$((changed + 1))
  fi
done

echo "${changed} of $# Dockerfiles changed" >&2
