#!/usr/bin/env bash
# Run a dockhand skill subcommand over many skill specs in parallel within a
# single job, printing the log of each failure and exiting non-zero if any
# failed.
#
# Usage: scripts/ci/run-skill-checks.sh DOCKHAND SUBCOMMAND < configs
#   DOCKHAND    path to the dockhand binary
#   SUBCOMMAND  validate-skill or build-skill (build-skill never pushes here)
#   stdin       newline-separated skill spec.yaml paths
#
# Workflows use this instead of one matrix cell per skill: a GitHub Actions
# matrix is capped at 256 jobs, and a full check of the catalog exceeds that.
# When the cap is exceeded GitHub never creates the job, so nothing shows up
# as a failed check.
set -euo pipefail

if [ "$#" -ne 2 ]; then
  echo "usage: $0 DOCKHAND SUBCOMMAND < configs" >&2
  exit 2
fi

dockhand="$1"
subcommand="$2"
case "$subcommand" in
  validate-skill|build-skill) ;;
  *)
    echo "unsupported subcommand: $subcommand" >&2
    exit 2
    ;;
esac

logs=$(mktemp -d)
trap 'rm -rf "$logs"' EXIT
grep -v '^$' > "$logs/configs" || true
total=$(wc -l < "$logs/configs" | tr -d ' ')
if [ "$total" -eq 0 ]; then
  echo "No skill configurations to check"
  exit 0
fi

export dockhand subcommand logs
xargs -P 8 -I{} sh -c '
  log="$logs/$(echo "$1" | tr / _).log"
  "$dockhand" "$subcommand" --config "$1" >"$log" 2>&1 || echo "$1" >>"$logs/failed"
' _ {} < "$logs/configs"

if [ -s "$logs/failed" ]; then
  sort "$logs/failed" | while read -r config; do
    echo "::group::FAILED $config"
    cat "$logs/$(echo "$config" | tr / _).log"
    echo "::endgroup::"
    echo "::error title=Skill ${subcommand} failed::$config"
  done
  echo "$(wc -l < "$logs/failed" | tr -d ' ') of $total skills failed ${subcommand}"
  exit 1
fi
echo "All $total skills passed ${subcommand}"
