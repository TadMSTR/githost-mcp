# Configuration

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `AGENT_ID` | yes | `unknown` | Agent attribution on every audit entry and log line |
| `AUDIT_SIGNING_KEY` | recommended (not enforced at startup) | unset: entries are unsigned | HMAC-SHA256 key for audit entries |
| `ALLOWED_REPO_ROOTS` | one root source must yield a root | unset | Break-glass roots, same list for read and write |
| `WORKSPACE_POLICY_PATH` | no | `/etc/forge/workspace-policy.yml` | Central grant file, checked before the manifest |
| `AGENT_MANIFEST_PATH` | no | `~/.claude/manifests/{AGENT_ID}-agent.yml` | Manifest allowlist fallback |
| `GIT_AGENT_NAME` / `GIT_AGENT_EMAIL` | no | `{AGENT_ID}-agent` / `{AGENT_ID}@forge` | Committer identity on repos you control |
| `GIT_PUBLIC_NAME` / `GIT_PUBLIC_EMAIL` | no | the repo's `user.name` / `user.email` | Committer identity on public and third-party repos |
| `FORGE_OWNED_OWNERS` | no | `TadMSTR` | Accounts/orgs you control; also the `git_clone` GitHub owner allowlist |
| `GIT_SIGNING_KEY` | no | unset: unsigned commits | GPG key for commit signing |
| `GITHOST_WORKTREE_ROOT` | no | `~/repos/personal/_worktrees` | Where `git_worktree add` creates worktrees |
| `GITHUB_TOKEN`, `GITHUB_OWNER` | for GitHub tools | unset | GitHub API access |
| `GITEA_URL`, `GITEA_TOKEN`, `GITEA_OWNER` | for Gitea tools | unset | Gitea API access |
| `GITLAB_URL`, `GITLAB_TOKEN` | for GitLab tools | `https://gitlab.com`, unset | GitLab API access |
| `WOODPECKER_URL`, `WOODPECKER_TOKEN` | for Woodpecker tools | unset | Woodpecker API access (`woodpecker_queue_info` needs an admin token) |
| `PYPI_TOKEN`, `PYPI_TEST_TOKEN`, `NPM_TOKEN` | for publishing | unset | Registry credentials; each publish call adds the one its child needs to the allowlisted environment |
| `LOG_LEVEL` | no | `INFO` | File log level (stderr is WARNING+ regardless) |
| `LOG_FILE` | no | `~/.local/state/githost-mcp/logs/githost-mcp.log` | Application log |
| `AUDIT_LOG_FILE` | no | `~/.local/state/githost-mcp/audit/githost.jsonl` | Audit JSONL |
| `AUDIT_LOG_MAX_BYTES`, `AUDIT_LOG_BACKUP_COUNT` | no | `10485760`, `5` | Audit log rotation |
| `LOG_MAX_BYTES`, `LOG_BACKUP_COUNT` | no | the `AUDIT_LOG_*` values | Application log rotation |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | no | unset: no export | OTLP traces and metrics |
| `OTEL_EXPORTER_OTLP_PROTOCOL` | no | `grpc` | Must match the endpoint's port |
| `OTEL_SERVICE_NAME` | no | `githost-mcp` | Set per agent process |
| `TRANSPORT` | no | `stdio` | `stdio` or `http` |
| `HTTP_HOST`, `HTTP_PORT` | no (http mode only) | `127.0.0.1`, unset | HTTP listener; loopback only unless overridden; one port per agent |
| `GITHOST_MCP_ALLOW_NONLOOPBACK` | no | unset | `1` permits a non-loopback `HTTP_HOST` |
| `GITHOST_MCP_AUTH_TOKEN` | in http mode (startup fails without it) | unset | Bearer token, at least 16 characters |
| `LOKI_URL`, `LOKI_LABELS`, `METRICS_PORT`, `NATS_URL`, `NATS_SUBJECT_PREFIX` | **removed in 0.19.0** | — | Ignored; a set one is logged once, by name, as `config_ignored_removed_backend` |

The sections below give each group with notes.

## Required

```env
AGENT_ID=dev                     # agent attribution — set per launcher
AUDIT_SIGNING_KEY=<32-byte-hex>  # generate: python3 -c "import secrets; print(secrets.token_hex(32))"
ALLOWED_REPO_ROOTS=/home/user/repos/personal,/home/user/repos/work  # enforced on ALL tools (read + write)
```

`ALLOWED_REPO_ROOTS` is not strictly required if `AGENT_MANIFEST_PATH` resolves to a manifest
with `git_backed: true` `workspace_access` entries (see `AGENT_MANIFEST_PATH` below) — but one
of the two must yield at least one root, or every path-taking tool is denied.

```env
AGENT_MANIFEST_PATH=/home/user/.claude/manifests/dev-agent.yml  # optional — allowlist fallback
# Default: ~/.claude/manifests/{AGENT_ID}-agent.yml (only when AGENT_ID is set to a real identity)
# The shipped ecosystem.config.js overrides this per-process to
# /etc/forge/manifests/<agent>-agent.yml — see Deployment > Manifest allowlist path.

WORKSPACE_POLICY_PATH=/etc/forge/workspace-policy.yml  # optional — checked ahead of the manifest
# Default: /etc/forge/workspace-policy.yml. See Security Model > Repo path allowlist for
# the full env > policy > manifest > empty resolution order, and for the container-root
# grant model.
```

## Agent Identity (optional)

```env
GIT_AGENT_NAME=dev-agent         # git author/committer name (default: {AGENT_ID}-agent)
GIT_AGENT_EMAIL=dev@forge        # git author/committer email (default: {AGENT_ID}@forge)

# Identity used instead, on any repo that has a third-party remote. Falls back to the
# repo's own git config user.name/user.email when unset. See Security Model >
# Public identity on third-party repos.
GIT_PUBLIC_NAME=YourAccount
GIT_PUBLIC_EMAIL=12345+YourAccount@users.noreply.github.com

# Accounts/orgs you control, comma-separated (default: TadMSTR). Repos whose remotes
# all sit under one of these — or on the GITEA_URL host — keep the agent identity.
FORGE_OWNED_OWNERS=YourAccount,YourOrg

# GPG key ID to sign commits with (optional; unsigned when unset)
GIT_SIGNING_KEY=
```

`FORGE_OWNED_OWNERS` also bounds `git_clone`: it is the GitHub owner allowlist.

## Worktrees and clones (optional)

```env
# Where git_worktree creates scratch worktrees: <root>/<repo>-<name>.
# Default ~/repos/personal/_worktrees; ~ is expanded at startup.
GITHOST_WORKTREE_ROOT=~/repos/personal/_worktrees
```

The root is a location, not a grant: put it inside the agent's write roots, or every
`git_worktree add` is refused. `git_clone` has no setting; its destinations are fixed (see
[Local Git](tools.md#local-git-16)).

## GitHub

```env
GITHUB_TOKEN=<PAT with repo scope>
GITHUB_OWNER=YourOrg
```

## Gitea

```env
GITEA_URL=https://gitea.example.com
GITEA_TOKEN=<PAT>
GITEA_OWNER=youruser
```

## GitLab

```env
GITLAB_URL=https://gitlab.com
GITLAB_TOKEN=<PAT>
```

## Woodpecker CI

```env
WOODPECKER_URL=https://ci.example.com
WOODPECKER_TOKEN=<API token>
```

## Registry

```env
PYPI_TOKEN=<API token>
PYPI_TEST_TOKEN=<API token>      # only for pypi_publish(target="testpypi")
NPM_TOKEN=<automation token>
```

## Logging (always on)

```env
LOG_LEVEL=INFO
LOG_FILE=~/.local/state/githost-mcp/logs/githost-mcp.log      # default
AUDIT_LOG_FILE=~/.local/state/githost-mcp/audit/githost.jsonl  # default

# Audit JSONL rotation
AUDIT_LOG_MAX_BYTES=10485760     # default 10 MB; 0 disables rotation
AUDIT_LOG_BACKUP_COUNT=5         # default 5; .jsonl.1 is newest

# Application log rotation — defaults to the AUDIT_LOG_* values above
LOG_MAX_BYTES=10485760
LOG_BACKUP_COUNT=5
```

Both files rotate by rename (`.1` newest); entries are never truncated or rewritten. Audit
HMACs are per-entry rather than a chain, so a rotated entry verifies exactly as it did before
the rename, and `audit_log_query` searches the rotated backups as well as the live file —
its `sources_searched` field reports which files a given result actually covered.

The audit directory is created `0700` when githost creates it (0.21.0); an existing
directory keeps its mode.

stderr carries WARNING and above only, whatever `LOG_LEVEL` says (0.19.0); the file log
keeps `LOG_LEVEL`. As of 0.21.0 the HTTP server starts with no FastMCP
banner, no "Update available" notice (the update check is off in-process) and no uvicorn
INFO lines, so PM2's `githost-mcp-<agent>-error.log` holds only what needs reading.

## Observability (all opt-in)

```env
# OTEL (SigNoz, Honeycomb, Grafana Tempo, Jaeger, Datadog — same env var)
OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4317
# Pair the protocol with the port. Default is grpc; :4318 needs http.
OTEL_EXPORTER_OTLP_PROTOCOL=grpc
# Per-process, or every agent collapses into one service in the backend.
OTEL_SERVICE_NAME=githost-mcp-<agent>

```

OTel is the only telemetry export: traces (see [Spans](audit.md#spans)) and the `githost.tool.calls`,
`githost.tool.denied`, `githost.tool.duration` and `githost.release.targets` metrics. The audit
JSONL is the durable record.

> **Removed in 0.19.0: `LOKI_URL`, `LOKI_LABELS`, `METRICS_PORT`, `NATS_URL`,
> `NATS_SUBJECT_PREFIX`.** The Loki push and NATS publisher had no caller and the Prometheus
> endpoint had no scraper. A set variable is ignored and logged once, by name, as
> `config_ignored_removed_backend`. The `loki`, `prometheus` and `nats` extras are gone too;
> `observability` remains, as `otel`.
>
> **`OTEL_EXPORTER_OTLP_PROTOCOL` must agree with the port in the endpoint.** It defaults
> to `grpc`, so setting only `OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318` points
> the gRPC exporter at an HTTP port, and it fails **silently** — `_init_otel()` swallows
> the error and the process starts normally with no telemetry at all. Use `:4317` with
> `grpc`, or `:4318` with `OTEL_EXPORTER_OTLP_PROTOCOL=http`. `ecosystem.config.js` sets
> both explicitly rather than relying on the default, so the pairing is checkable by
> reading one place. Verify by querying the backend for a `githost.*` series — an
> exporter that initialised proves nothing about whether anything arrived.
>
> **`OTEL_SERVICE_NAME` defaults to `githost-mcp` for every process.** With several agents
> that is one service with several writers, which makes "which agent hit this limit"
> unanswerable from traces — the question the telemetry exists to answer.
> `ecosystem.config.js` sets `githost-mcp-<agent>`.

## Transport (optional — default stdio)

```env
TRANSPORT=stdio          # or "http" — see Deployment below
HTTP_HOST=127.0.0.1      # http mode only; must be loopback unless overridden below
HTTP_PORT=<port>         # http mode only; one free loopback port per agent
GITHOST_MCP_ALLOW_NONLOOPBACK=   # set to "1" to bind a non-loopback HTTP_HOST (not recommended)
GITHOST_MCP_AUTH_TOKEN=  # required whenever TRANSPORT=http; must be >= 16 chars
```
