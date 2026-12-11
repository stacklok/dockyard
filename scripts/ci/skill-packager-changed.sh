#!/usr/bin/env bash
# Print "changed" or "unchanged" depending on whether the skill OCI packager
# (its Go source, its dependencies' source, and the Go toolchain version)
# differs between BASE_SHA and the working tree.
#
# Usage: scripts/ci/skill-packager-changed.sh BASE_SHA
#
# Used by build-skills.yml and check-skills.yml when a go.mod/go.sum change
# (typically a toolhive bump) would otherwise rebuild every skill. The
# packager is reproducible (it stamps a fixed epoch rather than the build
# time), so the artifact bytes depend only on the upstream skill content and
# the packager code. If the packager is unchanged, every skill would package
# to the same digest it already has.
#
# The fingerprint covers every non-stdlib package that PACKAGER_PKGS depends
# on, keyed by import path and file name so that a module version bump with
# no source change in these packages does not count. The stdlib (archive/tar,
# compress/gzip, ...) is covered by the go/toolchain directives in go.mod,
# which pick the Go version CI builds with. Other toolhive packages that
# internal/skills imports (SKILL.md parsing and name validation) can reject a
# skill but cannot change its bytes, so they are intentionally left out;
# check-skills.yml validates every skill separately on go.mod changes. If
# internal/skills starts using another library that writes artifact content,
# add it to PACKAGER_PKGS.
#
# If BASE_SHA is not a reachable commit (for example after a force-push),
# prints "changed" so callers fall back to a full rebuild. Any other error
# exits non-zero, so callers must not treat a failure as "unchanged".
set -euo pipefail

PACKAGER_PKGS=(github.com/stacklok/toolhive-core/oci/skills)

if [ "$#" -ne 1 ]; then
  echo "usage: $0 BASE_SHA" >&2
  exit 2
fi

base_sha="$1"

if ! git cat-file -e "${base_sha}^{commit}" 2>/dev/null; then
  echo "::warning::Base commit ${base_sha} is not reachable; treating the skill packager as changed" >&2
  echo changed
  exit 0
fi

work=$(mktemp -d)
cleanup() {
  git worktree remove --force "$work/base" >/dev/null 2>&1 || true
  rm -rf "$work"
}
trap cleanup EXIT

git worktree add --quiet --detach "$work/base" "$base_sha"

# Args: $1 = module root. Prints the go/toolchain directives, then
# "<import path> <file> <sha256>" per source file, sorted.
fingerprint() {
  local tmpl
  tmpl='{{if not .Standard}}'
  for field in GoFiles CgoFiles SFiles EmbedFiles; do
    tmpl+="{{range .${field}}}{{\$.ImportPath}} {{\$.Dir}} {{.}}{{\"\\n\"}}{{end}}"
  done
  tmpl+='{{end}}'

  grep -E '^(go|toolchain) ' "$1/go.mod" || true
  (cd "$1" && go list -deps -f "$tmpl" "${PACKAGER_PKGS[@]}") |
    while read -r import_path dir file; do
      printf '%s %s %s\n' "$import_path" "$file" "$(sha256sum "$dir/$file" | cut -d' ' -f1)"
    done | sort
}

fingerprint "$work/base" > "$work/base.txt"
fingerprint . > "$work/head.txt"

if ! grep -qvE '^(go|toolchain) ' "$work/head.txt"; then
  echo "empty packager fingerprint; refusing to report unchanged" >&2
  exit 1
fi

if cmp -s "$work/base.txt" "$work/head.txt"; then
  echo "Skill packager unchanged since ${base_sha} ($(wc -l < "$work/head.txt") fingerprint lines)" >&2
  echo unchanged
else
  echo "Skill packager changed since ${base_sha}:" >&2
  diff "$work/base.txt" "$work/head.txt" >&2 || true
  echo changed
fi
