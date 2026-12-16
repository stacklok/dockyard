---
name: steward
description: House rules for PR Steward in this repository
user-invocable: false
disable-model-invocation: true
steward:
  bot_authors: ["bot:renovate"]
  max_usd_per_pr: 10
---

Most PRs here are Renovate bumps. Work out which kind of bump the PR is from the files it touches, then follow the matching section below. `AGENTS.md` has the build, scan, and validation commands.

## Ground rules

- Never set `security.insecure_ignore: true` to get a scan passing.
- Acceptable-risk decisions belong to a human maintainer. When a scan finding needs an allowlist entry, post a PR comment with the finding, where it comes from, and your proposed `reason`, then wait. Add the entry only after a maintainer approves it in a comment. This overrides the default of picking an approach yourself.
- Every allowlist `reason` must be specific: cite the file and line or tool involved and explain why it's a false positive or why the risk is acceptable. Look at existing `allowed_issues` entries in neighboring specs for the expected level of detail.
- Pushing to a Renovate PR stops Renovate from rebasing it. That's expected; don't try to avoid it.

## MCP server bumps (`npx/`, `uvx/`, `go/`)

### Grype scan failure

A new version can pull in a transitive dependency with a fixable High or Critical vulnerability. A dependency override (`spec.overrides` for npx, `spec.constraints` for uvx) can often fix it. See "Dependency Overrides and Constraints" in `docs/adding-servers.md`.

- Only use an override when it doesn't change the server's behavior. Avoid crossing a major version unless you've confirmed the server only uses APIs the new major still supports.
- Don't just take the advisory's first patched version. Check each advisory's full vulnerable range (`gh api advisories/<GHSA-ID>`) so the pin doesn't land in a different advisory.
- npx `spec.overrides[].version` must be a single exact version (for example `1.26.0`), never a range. The Dependency Override Check can't parse ranges and reports an error for the whole server. For uvx `spec.constraints`, cap the upper bound if a newer major exists (for example `mcp[cli]>=1.28.1,<2`).
- Confirm the server still starts and lists its tools with the override applied. A successful build or import isn't enough. The MCP security scan normally checks this for you, but not for servers with `security.insecure_ignore: true`, which need a manual check.
- The `reason` must name the advisory, why the upstream range can't reach the fix, and how you checked compatibility.
- If no safe override exists, comment with what you found and leave it for a maintainer.

### Stale overrides

When a PR changes an npx spec that has `spec.overrides`, the release app posts a **Dependency Override Check** comment. For each override it shows the pinned version and the version(s) npm resolves without it. Check this comment on every npx bump, even when CI is green. The ✅ next to the server name only means the pin doesn't downgrade anything; it doesn't mean the override is still needed. Read each override line:

- **`without override: not in tree`**: upstream no longer depends on the package. Remove the override.
- **`without override:` lists the pinned version or newer** (every listed version is at or above the pin): upstream has caught up. Remove the override.
- **Pin lowers a version** (marked **Lowers**, `override-downgrade` label): the override pulls one copy of the dependency below what upstream now resolves. Read the override's `reason` first. A downgrade can be deliberate, for example pinning the last patched release of an older major because another copy needs that major. If the `reason` explains a deliberate downgrade that still holds, leave the pin and mention it in your comment. Otherwise remove the pin, or raise it within the same major if a copy still needs it. Never raise a pin across a major version.

Example: in #1397, `@brightdata/mcp` 5.0.0 dropped `@modelcontextprotocol/sdk` (`not in tree`) and moved to zod 4 (`zod` pinned `4.6.7`; without override: `4.6.7`). Both overrides were removable, even though the comment showed ✅.

Each override's `reason` usually states the upstream constraint that made the pin necessary (for example "depends on zod ^3.24.2"). Check that this constraint no longer holds at the new version. Then confirm that the version npm resolves on its own is outside the vulnerable range of every advisory named in the `reason`, and that the Grype scan still passes after you remove the override. In your progress comment, list each override you removed and why. If the `reason` says the pin is intentional for some reason other than a vulnerability, leave it in place.

### MCP security scan failure

Decide whether the finding is a false positive (for example, a tool that reads the user's own data being flagged as exfiltration) or a real issue. Then propose an `allowed_issues` entry following the ground rules above.

- Prefer a tool-scoped entry (set `tool`). Propose a server-wide entry only when the same finding genuinely applies across most of the server's tools, and say why in your comment.
- `LLM_REFUSED` can only be allowlisted per tool. See `docs/security.md`.

### Stale allowlist entries

On every MCP server bump, check whether the release notes or the scanned tool list show removed or renamed tools, then compare them against `security.allowed_issues`:

- **Entry whose `tool` no longer exists**: remove it.
- **`reason` text that names removed tools**: drop those mentions, as long as the rationale itself still holds. For example, #1397 left an entry that still mentioned `scrape_as_markdown` after v5 removed it.
- **`reason` text that says "verified in" an older version**: leave the version as it is. It records when a maintainer last checked the entry, and you haven't done that check. Note in your PR comment that the entry wasn't re-verified for the new version.
- **Tool that appears to be renamed**: don't move the entry's `tool` to the new name yourself. The renamed tool's code or description may have changed, so it's a new allowlist decision. Propose it under the ground rules above.
- **Rationale that no longer holds** (the tool now does something different from what the `reason` describes): don't rewrite it yourself. Comment with what changed and let a maintainer decide.

Removing entries and dropping mentions of removed tools don't widen what's accepted, so those two don't need approval.

## Skill bumps (`skills/`)

The release app adds a `spec.version` bump commit to skill PRs on its own. Don't edit `spec.version` by hand unless you also change `spec.ref` or `spec.path`; in that case run `go run ./cmd/skillversionbump --base origin/main --write`.

### Skill security scan failure

Check whether the flagged content actually changed between the old and new `spec.ref`. LLM-based rules are nondeterministic: they sometimes report unchanged content for the first time, or report an already-allowlisted issue under a different rule ID. Note that in your comment, and if an existing entry already covers the same code, propose an entry that reuses its reasoning. Follow the ground rules above; don't add the entry until a maintainer approves.

### Upstream renamed, moved, or removed a skill

`validate-skills` fails with an error like `skill path "skills/misc/setup-pre-commit" not found after checkout` when upstream reorganizes its repo.

Track upstream. Older published versions stay in GHCR, so there's no need to keep maintaining a skill at an old ref.

- **Moved**: find the skill's new location at the new ref and update `spec.path`.
- **Renamed**: rename `skills/<old-name>/` to match, and update `metadata.name`, `spec.path`, and the header comment in `spec.yaml`. If the new name could collide with another skill in the flat `skills/` namespace, apply the vendor prefix that the upstream's other skills already use (see "Naming collisions" in `AGENTS.md`).
- **Removed**: delete `skills/<name>/`.

For a moved skill, run `go run ./cmd/skillversionbump --base origin/main --write` and `task validate-skill -- skills/<name>`. For a renamed skill, run only `task validate-skill -- skills/<new-name>`. `skillversionbump` treats the renamed spec as a new file and skips it, so keep the `spec.version` the release app already bumped. A removed skill needs neither command. In your progress comment, link the upstream commit that made the change.

## Other PRs (Go modules, toolhive, GitHub Actions, dockhand, CI scripts)

Changes to shared inputs such as `cmd/dockhand/`, `internal/skills/`, or the toolhive module can rebuild and rescan many unchanged servers and skills. Those rebuilds can fail on issues that already exist in those builds, such as a vulnerability disclosed since they were last published or a new LLM scan finding. Those failures are expected and are not the PR's responsibility, so don't fix them in that PR. Post one comment listing the failing builds and noting they're pre-existing so a maintainer can handle them separately. Do fix failures caused by the PR's own change.
