# Contributing to Dockyard

Thank you for your interest in contributing to Dockyard! This document helps you get started.

## Table of Contents

- [Code of Conduct](#code-of-conduct)
- [Reporting Security Vulnerabilities](#reporting-security-vulnerabilities)
- [Developer Certificate of Origin (DCO)](#developer-certificate-of-origin-dco)
- [Ways to Contribute](#ways-to-contribute)
- [Adding an MCP Server](#adding-an-mcp-server)
- [Adding an Agent Skill](#adding-an-agent-skill)
- [Development Setup](#development-setup)
- [Pull Request Process](#pull-request-process)
- [Commit Message Guidelines](#commit-message-guidelines)

## Code of Conduct

This project adheres to the [Contributor Covenant](CODE_OF_CONDUCT.md) code of conduct. By participating, you are expected to uphold this code. Please report unacceptable behavior to [code-of-conduct@stacklok.dev](mailto:code-of-conduct@stacklok.dev).

## Reporting Security Vulnerabilities

If you think you have found a security vulnerability in Dockyard, please **DO NOT** disclose it publicly until we've had a chance to fix it. Please don't report security vulnerabilities using GitHub issues; instead, follow the process in [SECURITY.MD](SECURITY.MD).

## Developer Certificate of Origin (DCO)

All commits must include a `Signed-off-by` trailer certifying that you agree to
the [Developer Certificate of Origin (DCO) 1.1](https://developercertificate.org/)
and have the right to submit the code under this project's open source license.

### Signing off commits

Add the `-s` (or `--signoff`) flag when committing:

```sh
git commit -s -m "feat: add example"
```

Git appends a trailer using your configured `user.name` and `user.email`:

```text
Signed-off-by: Jane Doe <jane@example.org>
```

GitHub private `users.noreply.github.com` addresses are accepted as long as the
name and email in `Signed-off-by` match the commit author or committer. Commits
made through the GitHub web UI are signed off automatically.

### Fixing commits that failed the DCO check

If you forgot `-s` on your most recent commit:

```sh
git commit --amend --no-edit --signoff
git push --force-with-lease
```

If multiple commits on your branch are missing a sign-off (replace `N` with the
number of commits on your branch):

```sh
git rebase --signoff HEAD~N
git push --force-with-lease
```

## Ways to Contribute

### Add an MCP Server

The most common contribution is adding a new MCP server to Dockyard. See [Adding an MCP Server](#adding-an-mcp-server) below.

### Add an Agent Skill

You can also vendor an agent skill (your own, or a third-party one) as a Dockyard skill artifact. See [Adding an Agent Skill](#adding-an-agent-skill) below.

### Report Bugs

Use [GitHub Issues](https://github.com/stacklok/dockyard/issues) to report bugs. Please include:
- Steps to reproduce the issue
- Expected vs actual behavior
- Container image name and version (if applicable)

### Suggest Enhancements

We welcome feature suggestions! Open an issue describing:
- The problem you're trying to solve
- Your proposed solution
- Any alternatives you've considered

### Improve Documentation

Documentation improvements are always welcome. See the [docs/](docs/) directory.

## Adding an MCP Server

To add your MCP server to Dockyard:

1. Create a directory: `{protocol}/{server-name}/`
2. Add a `spec.yaml` configuration file
3. Submit a pull request

**Full guide:** [Adding MCP Servers](docs/adding-servers.md)

**Quick example:**

```yaml
metadata:
  name: my-server
  description: "What my server does"
  protocol: npx

spec:
  package: "@my-org/mcp-server"
  version: "1.0.0"
```

## Adding an Agent Skill

To add an agent skill to Dockyard:

1. Create a directory: `skills/{skill-name}/`
2. Add a `spec.yaml` configuration file pointing at the skill's source repo, pinned commit, and path
3. Run `task validate-skill -- skills/{skill-name}` and `task scan-skill -- skills/{skill-name}` locally, triaging any security findings into the allowlist
4. Submit a pull request

**Full guide:** [Adding Skills](docs/adding-skills.md)

**Quick example:**

```yaml
metadata:
  name: my-skill
  description: "What my skill does"

spec:
  repository: "https://github.com/my-org/my-skill-repo"
  ref: "abc1234..."  # pinned commit SHA
  path: "skills/my-skill"  # omit if SKILL.md is at repo root
  version: "0.1.0"
```

## Development Setup

### Prerequisites

- Go 1.21+
- Docker or Podman
- [Task](https://taskfile.dev/) (optional, for convenience)

### Build the CLI

```bash
go build -o build/dockhand ./cmd/dockhand
```

### Run Tests

```bash
go test ./...
```

### Generate a Dockerfile

```bash
./build/dockhand build -c npx/context7/spec.yaml
```

### Verify Provenance

```bash
./build/dockhand verify-provenance -c npx/context7/spec.yaml -v
```

## Pull Request Process

1. **Fork and clone** the repository
2. **Create a branch** for your changes
3. **Make your changes** with clear, focused commits
4. **Test locally**:
   - If adding an MCP server:
     ```bash
     task build -- {protocol}/{server-name}
     task scan -- {protocol}/{server-name}
     ```
   - If adding an agent skill:
     ```bash
     task validate-skill -- skills/{skill-name}
     task scan-skill -- skills/{skill-name}
     ```
5. **Submit a PR** with a clear description

### PR Requirements

- All commits must include a `Signed-off-by` trailer (see [Developer Certificate of Origin (DCO)](#developer-certificate-of-origin-dco))
- CI checks must pass (security scan, build, etc.)
- One approval from a maintainer is required

### For MCP Server PRs

Include in your PR description:
- What the MCP server does
- Link to the package registry (npm/PyPI)
- Link to the source repository

### For Agent Skill PRs

Include in your PR description:
- What the skill does
- Link to the source repository and the pinned commit
- The license permitting redistribution and where it is declared upstream
- A brief note on any `security.allowed_issues` entries you added and why

## Commit Message Guidelines

Follow [Chris Beams' guidelines](https://chris.beams.io/posts/git-commit/):

1. Separate subject from body with a blank line
2. Limit the subject line to 50 characters
3. Capitalize the subject line
4. Do not end the subject line with a period
5. Use the imperative mood in the subject line
6. Use the body to explain what and why vs. how

**Example:**

```
Add context7 MCP server

Add packaging for context7 v1.0.14 from Upstash.
This server provides vector search and context management.

Package: https://www.npmjs.com/package/@upstash/context7-mcp
Repository: https://github.com/upstash/context7-mcp

Signed-off-by: Your Name <your.email@example.com>
```

## Questions?

- Open a [GitHub Discussion](https://github.com/stacklok/dockyard/discussions)
- Join the [Stacklok Discord](https://discord.gg/stacklok)
