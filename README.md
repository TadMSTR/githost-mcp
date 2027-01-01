# githost-mcp

Unified local + multi-provider git MCP server with per-agent audit trail

[![Built with Claude Code](https://img.shields.io/badge/Built_with-Claude_Code-6B57FF?logo=claude&logoColor=white)](https://claude.ai/code)
[![CI](https://github.com/TadMSTR/githost-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/TadMSTR/githost-mcp/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/TadMSTR/githost-mcp)](https://github.com/TadMSTR/githost-mcp/releases)
[![OpenSSF Scorecard](https://api.securityscorecards.dev/projects/github.com/TadMSTR/githost-mcp/badge)](https://scorecard.dev/viewer/?uri=github.com/TadMSTR/githost-mcp)
[![License](https://img.shields.io/github/license/TadMSTR/githost-mcp)](LICENSE)

## What it is

One MCP server for local git and for GitHub, Gitea, GitLab and Woodpecker CI, built for
running several AI agents against the same repositories. Every call is tagged with the calling
agent (`AGENT_ID`), checked against that agent's repo allowlist, and written to a JSONL audit
log, HMAC-signed when a key is set, with a record of what a write call changed.

```mermaid
flowchart LR
    client[MCP client / agent] -->|tool call + AGENT_ID| tool[githost-mcp tool]
    tool --> dispatch{provider}
    dispatch -->|local| localgit[gitpython]
    dispatch -->|GitHub| gh[PyGithub]
    dispatch -->|Gitea| gitea[httpx]
    dispatch -->|GitLab| glab[python-gitlab]
    dispatch -->|Woodpecker| wp[httpx]
    localgit --> audit[audit.py]
    gh --> audit
    gitea --> audit
    glab --> audit
    wp --> audit
    audit -->|HMAC-signed JSONL| logfile[(audit log)]
    audit -.->|spans + metrics, opt-in| otel[[OTLP exporter]]
```

## Features

- 79 tools: local git, GitHub, Gitea and GitLab (PRs/MRs, reviews, releases, issues, CI),
  Woodpecker CI, a coordinated multi-target `release`, and PyPI/npm publishing
- A per-agent audit trail: who called what, on which repo, with what result, and what a
  write changed (SHAs, refs, PR and release numbers), queryable with `audit_log_query`
- Separate read and write repo allowlists per agent, with optional write globs, failing
  closed when nothing grants a path
- Commit identity chosen from the repo's remotes, so agent identities stay off public and
  third-party history
- githost-mcp's own tokens, and credentials of known shapes, scrubbed from audit entries,
  logs, tool results and error messages (other secrets a CI job prints can pass through:
  see [Security model](docs/security.md))
- Bounded, credential-scrubbed CI log reading for Woodpecker, Gitea Actions and GitHub Actions
- Every tool classified read or effect, with a HITL list and `githost-mcp --list-tools --json`
  for deploy-time grant checks
- stdio or loopback HTTP transport; optional OpenTelemetry traces and metrics

## Quickstart

githost-mcp is not on PyPI. From a checkout, with [uv](https://docs.astral.sh/uv/):

```bash
git clone https://github.com/TadMSTR/githost-mcp && cd githost-mcp
uv sync --frozen
uv run githost-mcp --list-tools
AGENT_ID=dev ALLOWED_REPO_ROOTS="$HOME/src" uv run githost-mcp
```

The last line serves MCP over stdio for one agent, with every local tool limited to
`~/src`. Installing a release tag into a service venv, the launcher pattern and running
one HTTP process per agent are in [Deployment](docs/deployment.md).

## Configuration

Required to start:

| Variable | Purpose |
|---|---|
| `AGENT_ID` | The agent every audit entry and log line is attributed to |
| `ALLOWED_REPO_ROOTS` | Repo roots for read and write; or a workspace policy file or agent manifest that grants them. With none, every path-taking tool is denied |
| `AUDIT_SIGNING_KEY` | Recommended, not enforced: without it audit entries are unsigned |

Each provider's tools need its URL and token (`GITHUB_TOKEN`, `GITEA_URL`/`GITEA_TOKEN`,
`GITLAB_TOKEN`, `WOODPECKER_URL`/`WOODPECKER_TOKEN`). Everything else, with the defaults the
code uses, is in [Configuration](docs/configuration.md).

## Documentation

| Page | What's in it |
|---|---|
| [Tools](docs/tools.md) | Every tool, with parameters and return shapes, per-tool notes, the CI log reader |
| [Configuration](docs/configuration.md) | All environment variables and their defaults |
| [Deployment](docs/deployment.md) | Installing a release, the stdio launcher, HTTP transport and PM2 |
| [Security model](docs/security.md) | Allowlists, write globs, commit identity, how git is run, credential isolation, grant coverage |
| [Audit](docs/audit.md) | The audit entry, `effect`, correlation ids, spans, integrity |

Index, and a comparison with other git MCP servers: [docs/index.md](docs/index.md).

## Security

Report a vulnerability as described in [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE)
