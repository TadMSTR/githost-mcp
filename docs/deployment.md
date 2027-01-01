# Deployment

## Installation

githost-mcp is not published to PyPI. Install from a checkout of a release tag, from
the committed `uv.lock`, so the dependency set is the one CI tested and audited.

Save it as a script and run it with `bash`, from the checkout. Don't paste it into an
interactive shell: `set -e` would close that shell at the first failed check.

```bash
#!/bin/bash
# install-githost-mcp.sh — every check stops the install when it fails
set -euo pipefail

VERSION=0.23.0
VENV=/opt/venvs/githost-mcp

# 1. The checkout is clean and is exactly the release tag on the remote. A local tag
#    can be moved, and a dirty tree would be installed as it stands.
git fetch --tags origin
test -z "$(git status --porcelain)"
# ls-remote matches its patterns against the end of each refname, so pick the line whose
# refname is exactly the tag: the peeled line (^{}) for an annotated tag, else the tag.
TAG_SHA="$(git ls-remote origin "refs/tags/v$VERSION" "refs/tags/v$VERSION^{}" |
  awk -v peeled="refs/tags/v$VERSION^{}" -v tag="refs/tags/v$VERSION" \
    '$2 == peeled { p = $1 } $2 == tag { t = $1 } END { print (p != "" ? p : t) }')"
test -n "$TAG_SHA"   # no such tag on the remote
test "$(git rev-parse HEAD)" = "$TAG_SHA"

# 2. Build a fresh venv at the path the service runs from. Pin the interpreter: uv
#    otherwise prefers a Python it manages itself, which `uv python` can later remove
#    or replace under a running service. --no-editable installs a copy of the package,
#    so the service does not follow later changes to the checkout.
UV_PROJECT_ENVIRONMENT=$VENV \
  uv sync --frozen --no-editable --extra observability --python /usr/bin/python3.13

# 3. Confirm what was installed is the version you asked for.
test "$("$VENV/bin/python3" -c "import importlib.metadata as m, githost_mcp.server; print(m.version('githost-mcp'))")" = "$VERSION"
echo "githost-mcp $VERSION installed in $VENV"
```

Build a fresh venv rather than installing into an existing one. `pip install .` into an
existing venv keeps whatever older dependency versions it finds there, if they still
satisfy the declared ranges. Build at the final path rather than building elsewhere and
moving it: console-script shebangs embed the venv path. A uv-built venv has no `pip`.

CI audits the locked set on every push and weekly, but nothing reads a scheduled run's
result unless you watch it. Audit the deployed venv where it runs as well (for example
`pip-audit --path <venv>/lib/python3.13/site-packages`).

## Launcher pattern (stdio subprocess)

```bash
#!/bin/bash
# run-githost-mcp-dev.sh
set -euo pipefail
export AGENT_ID="dev"
export ALLOWED_REPO_ROOTS="/home/user/repos/personal,/home/user/repos/work"
# Assign first, export after: `export VAR="$(cmd)"` returns export's status, so a failed
# read would start the service without the secret, even under set -e.
AUDIT_SIGNING_KEY="$(cat /run/secrets/githost_audit_key)"
GITHUB_TOKEN="$(cat /run/secrets/github_token)"
GITEA_TOKEN="$(cat /run/secrets/gitea_token)"
export AUDIT_SIGNING_KEY GITHUB_TOKEN GITEA_TOKEN
export LOG_FILE="/var/log/githost-mcp/githost-mcp.log"
export AUDIT_LOG_FILE="/var/log/githost-mcp/githost.jsonl"
exec /opt/venvs/githost-mcp/bin/githost-mcp
```

This is `TRANSPORT=stdio` (the default): scoped-mcp spawns a fresh subprocess per call and
tears it down afterward. Simple, but OTel metrics and batched spans rarely survive that short
a lifetime — they reset or drop every call.

## Transports

Transport is selected by `TRANSPORT` (`stdio` default, or `http`) so both models are supported
by the same codebase — no fork, no rewrite to move between them.

| | `stdio` (default) | `http` |
|---|---|---|
| Process lifetime | One per scoped-mcp call, recycled every turn | Long-lived, one PM2 service per agent |
| Observability | Rotating file log + audit JSONL only — OTel metrics and spans rarely survive teardown | All of it works — metrics accumulate, spans flush |
| Restart | N/A — recycled automatically | `pm2 restart githost-mcp-<agent>`, independent of scoped-mcp |
| Network surface | None | Local HTTP listener — must be loopback-bound + token-authed (see [Security Model](security.md#http-transport-surface)) |

**Per-agent processes, not one shared process.** Each agent gets its own OS process (own
`AGENT_ID`, own tokens, own `ALLOWED_REPO_ROOTS`), so a compromised process can't see another
agent's credentials and `AGENT_ID` can't be spoofed via a request header. This is a deliberate
security tradeoff over a single shared process with per-request identity, which is
deliberately deferred.

## Running as PM2 services

`ecosystem.config.js` in this repo builds one app per agent from a single `AGENT_ID -> {httpPort}`
map, reading a per-agent env file (`githost-mcp-<agent>.env`) and a shared env file
of tokens — the same files the stdio launchers read, so there is no separate secret plumbing to
maintain. Both paths are set near the top of the file; adjust them for your host.

```bash
pm2 start ecosystem.config.js
pm2 save
```

The shipped ecosystem file runs `/opt/venvs/githost-mcp/current/bin/python3 -m
githost_mcp.server` with the venv root as the working directory, so a layout of one venv per
release under `releases/<sha>` with a `current` symlink works: PM2 keeps the path without
following the symlink, so a restart picks up whichever release `current` points at. A change
to `ecosystem.config.js` itself needs a delete and start.

Each service comes up with `TRANSPORT=http`, `HTTP_HOST=127.0.0.1`, its own `HTTP_PORT`, and `GITHOST_MCP_AUTH_TOKEN` sourced from the shared env file. Point
scoped-mcp's manifest at the corresponding `http://127.0.0.1:<port>/mcp/` URL with the token in
an `Authorization: Bearer` header (requires `type: http` on the manifest block — a bare
`{url, headers}` entry is silently skipped).

## Manifest allowlist path

When `ALLOWED_REPO_ROOTS` is unset for an agent, `AGENT_MANIFEST_PATH` (default
`~/.claude/manifests/{AGENT_ID}-agent.yml`) is the allowlist's only other source. The
shipped `ecosystem.config.js` overrides that default to `/etc/forge/manifests/<agent>-agent.yml`
for every agent process — intended to be a root-owned, `0644` copy published from the
manifests repo's `main` by a deploy script, not a symlink into a live git working tree. The
target directory matters as much as the file mode: directory *write* permission governs
`rename`/`unlink` regardless of who owns the file inside it, so a root-owned file under a
directory the service user can write isn't actually protected — anyone who can
write the directory can swap the file out from under its own permissions. `/etc` is root-owned
end to end, which is why the deployed copy lives there instead.

**Deployers must create and populate `/etc/forge/manifests` before unsetting
`ALLOWED_REPO_ROOTS` for any agent.** `config.py` does not fall back further if the target file
is missing or unreadable — the allowlist resolves empty (fail closed), and the agent loses all
repo access, rather than silently reusing the old default path.
