#!/usr/bin/env bash
# Filter a list of skill specs down to those whose freshly built artifact
# differs from the one already published under the same tag.
#
# Usage: scripts/ci/filter-unchanged-skills.sh DOCKHAND < configs > changed
#   DOCKHAND  path to the dockhand binary
#   stdin     newline-separated skill spec.yaml paths
#   stdout    the subset that needs republishing, one per line, sorted
#
# Used by build-skills.yml when a core build input changed (dockhand, the
# skills packager, or the Go toolchain). The packager is reproducible, so a
# skill that builds to its published digest needs no republish, signature,
# or attestation. Building locally is cheap (a shallow clone plus a tarball),
# so checking beats predicting from the build inputs.
#
# Per skill:
#   - Published digest equals the local build: dropped.
#   - Digests differ: kept.
#   - Local build fails: kept, so the publish job surfaces the error.
#   - Local build succeeds but prints no Digest: line: the script exits 1. A
#     changed dockhand output format would otherwise keep every skill and
#     republish them unsigned.
#   - No artifact is published under the tag: dropped with a warning. These
#     skills are rebuilt on "prior trust" (no fresh scan), which only holds
#     for a skill that was published after passing a scan. A missing tag
#     means its own publish never completed, and a core rebuild must not be
#     what first publishes it.
#   - Registry lookup fails for another reason, or returns something that is
#     not a sha256 digest (after retries for errors): dropped with a warning,
#     same as unpublished. Republishing without seeing the
#     published digest would be a guess, and failing the script would block
#     publishing the skills whose own spec changed. The next core rebuild
#     checks it again.
#
# A matching digest does not prove the release is complete: if an earlier
# publish pushed the artifact but failed during signing or attestation, this
# filter still drops the skill. Recover those by re-running the original
# publish for that skill.
#
# Skipping is for isolated failures. Two patterns point at a systemic
# problem (broken registry login, missing packages: read, an outage, a wrong
# REGISTRY_PREFIX) and make the script exit non-zero instead, since skipping
# would publish nothing and leave a green run:
#   - More than 10% of lookups fail.
#   - No candidate resolves to a published artifact at all (every one is
#     unpublished or failed), with at least 10 candidates.
#
# Requires docker with buildx (preinstalled on GitHub-hosted runners) and yq.
set -euo pipefail

if [ "$#" -ne 1 ]; then
  echo "usage: $0 DOCKHAND < configs > changed" >&2
  exit 2
fi

: "${REGISTRY_PREFIX:=ghcr.io/stacklok/dockyard/skills}"

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
grep -v '^$' > "$work/configs" || true
if [ ! -s "$work/configs" ]; then
  exit 0
fi

export DOCKHAND="$1" REGISTRY_PREFIX work

# Args: $1 = spec path. Appends "<verdict> <spec> <detail>" to a per-skill
# result file. Verdicts: same, differs, buildfail, nodigest, unpublished, lookupfail.
check_one() {
  spec="$1"
  name=$(basename "$(dirname "$spec")")
  version=$(yq '.spec.version' "$spec")
  ref="${REGISTRY_PREFIX}/${name}:${version}"
  out="$work/$(echo "$spec" | tr / _).result"

  remote=""
  attempt=1
  while :; do
    if remote=$(docker buildx imagetools inspect "$ref" --format '{{json .Manifest.Digest}}' 2>"$out.err"); then
      remote=$(tr -d '"' <<<"$remote")
      # An exit-0 reply that is not a digest (empty, "null", a changed output
      # format) must not count as resolved, or every skill would look changed.
      if [[ ! "$remote" =~ ^sha256:[0-9a-f]{64}$ ]]; then
        echo "lookupfail $spec registry returned an invalid digest: ${remote:-<empty>}" > "$out"
        return 0
      fi
      break
    fi
    # GHCR words a missing package or tag differently depending on whether
    # the package exists and is readable by the token.
    if grep -qiE 'not found|manifest unknown|name unknown|\b404\b' "$out.err"; then
      echo "unpublished $spec $ref" > "$out"
      return 0
    fi
    if [ "$attempt" -ge 3 ]; then
      echo "lookupfail $spec $(tr '\n' ' ' < "$out.err")" > "$out"
      return 0
    fi
    sleep $(( 5 * attempt ))
    attempt=$(( attempt + 1 ))
  done

  # dockhand prints its result lines through cobra, which writes to stderr.
  if ! "$DOCKHAND" build-skill --config "$spec" >"$out.build" 2>&1; then
    echo "buildfail $spec" > "$out"
    return 0
  fi
  local_digest=$(awk '/^Digest:/{print $2}' "$out.build")
  if [ -z "$local_digest" ]; then
    echo "nodigest $spec" > "$out"
  elif [ "$local_digest" = "$remote" ]; then
    echo "same $spec $local_digest" > "$out"
  else
    echo "differs $spec published=$remote built=$local_digest" > "$out"
  fi
}
export -f check_one

xargs -P 8 -I{} bash -c 'check_one "$1"' _ {} < "$work/configs"

cat "$work"/*.result | sort -k2 > "$work/all"

summary() { awk -v v="$1" '$1 == v' "$work/all"; }
{
  echo "Digest comparison against ${REGISTRY_PREFIX}:"
  awk '{print $1}' "$work/all" | sort | uniq -c
} >&2

summary unpublished | while read -r _ spec ref; do
  echo "::warning title=Skill not published::${ref} is not published; skipping its rebuild. A core rebuild republishes on prior trust and must not be a skill's first publish. Re-run that skill's own publish." >&2
done
summary nodigest | while read -r _ spec; do
  echo "::error title=No digest from dockhand::dockhand build-skill succeeded for ${spec} but printed no Digest: line. Its output format likely changed; failing rather than republishing skills that cannot be signed." >&2
done
summary buildfail | while read -r _ spec _; do
  echo "Local build failed for ${spec}; keeping it so the publish job reports the error." >&2
done
summary differs | while read -r _ spec detail; do
  echo "Changed: ${spec} (${detail})" >&2
done

summary lookupfail | while read -r _ spec detail; do
  echo "::warning title=Registry lookup failed::${spec}: ${detail} Skipping its rebuild; the next core rebuild checks it again." >&2
done

if [ -n "$(summary nodigest)" ]; then
  exit 1
fi

total=$(wc -l < "$work/all" | tr -d ' ')
failed=$(summary lookupfail | wc -l | tr -d ' ')
resolved=$({ summary same; summary differs; summary buildfail; } | wc -l | tr -d ' ')
if [ $(( failed * 10 )) -gt "$total" ]; then
  echo "::error title=Registry lookups failing::${failed} of ${total} registry lookups failed; this looks systemic (login, permissions, or outage), not one bad skill." >&2
  exit 1
fi
if [ "$total" -ge 10 ] && [ "$resolved" -eq 0 ]; then
  echo "::error title=No published skills found::None of ${total} candidates resolved to a published artifact under ${REGISTRY_PREFIX}; check the registry prefix and token." >&2
  exit 1
fi

{ summary differs; summary buildfail; } | awk '{print $2}' | sort
