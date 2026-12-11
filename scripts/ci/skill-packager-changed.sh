#!/usr/bin/env bash
# Print "changed" or "unchanged" depending on whether the Go source of the
# skill OCI packager and its dependencies differs between BASE_SHA and the
# working tree.
#
# Usage: scripts/ci/skill-packager-changed.sh BASE_SHA [PKG...]
#
# With no PKG arguments the fingerprint covers the packager only. Callers that
# also need to notice changes that can reject a skill (SKILL.md parsing and
# name validation) pass those packages as well; see check-skills.yml.
#
# Used by build-skills.yml and check-skills.yml when a toolhive dependency
# bump would otherwise rebuild every skill. The packager is reproducible (it
# stamps a fixed epoch rather than the build time), so the artifact bytes
# depend only on the upstream skill content and the packager code. If the
# packager's source is unchanged, every skill would package to the same
# digest it already has.
#
# The fingerprint covers every non-stdlib package that PACKAGER_PKG depends
# on, keyed by import path and file name so that a module version bump with
# no source change in these packages does not count. Other toolhive packages
# that internal/skills imports (SKILL.md parsing and name validation) can
# reject a skill but cannot change its bytes, so they are intentionally left
# out. If internal/skills starts using another library that writes artifact
# content, add it to PACKAGER_PKGS.
#
# Exits non-zero on any error, so callers must not treat a failure as
# "unchanged".
set -euo pipefail

PACKAGER_PKGS=(github.com/stacklok/toolhive-core/oci/skills)

if [ "$#" -lt 1 ]; then
  echo "usage: $0 BASE_SHA [PKG...]" >&2
  exit 2
fi

base_sha="$1"
shift
if [ "$#" -gt 0 ]; then
  PACKAGER_PKGS=("$@")
fi

work=$(mktemp -d)
cleanup() {
  git worktree remove --force "$work/base" >/dev/null 2>&1 || true
  rm -rf "$work"
}
trap cleanup EXIT

git worktree add --quiet --detach "$work/base" "$base_sha"

# Args: $1 = module root. Prints "<import path> <file> <sha256>" per source
# file, sorted.
fingerprint() {
  local tmpl
  tmpl='{{if not .Standard}}'
  for field in GoFiles CgoFiles SFiles EmbedFiles; do
    tmpl+="{{range .${field}}}{{\$.ImportPath}} {{\$.Dir}} {{.}}{{\"\\n\"}}{{end}}"
  done
  tmpl+='{{end}}'

  (cd "$1" && go list -deps -f "$tmpl" "${PACKAGER_PKGS[@]}") |
    while read -r import_path dir file; do
      printf '%s %s %s\n' "$import_path" "$file" "$(sha256sum "$dir/$file" | cut -d' ' -f1)"
    done | sort
}

fingerprint "$work/base" > "$work/base.txt"
fingerprint . > "$work/head.txt"

if [ ! -s "$work/head.txt" ]; then
  echo "empty packager fingerprint; refusing to report unchanged" >&2
  exit 1
fi

if cmp -s "$work/base.txt" "$work/head.txt"; then
  echo "Skill packager source unchanged since ${base_sha} ($(wc -l < "$work/head.txt") files)" >&2
  echo unchanged
else
  echo "Skill packager source changed since ${base_sha}:" >&2
  diff "$work/base.txt" "$work/head.txt" >&2 || true
  echo changed
fi
