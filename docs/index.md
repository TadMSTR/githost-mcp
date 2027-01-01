# githost-mcp documentation

githost-mcp is one MCP server for local git and for GitHub, Gitea, GitLab and Woodpecker CI,
with every call attributed to the calling agent and written to a structured audit log. The
[README](../README.md) is the short version; these pages are the full one.

| Page | What's in it |
|---|---|
| [Tools](tools.md) | All 79 tools: a table per group with parameters and return shapes, then the per-tool notes, the CI log reader, and `audit_log_query` |
| [Configuration](configuration.md) | Every environment variable, with the defaults the code uses |
| [Deployment](deployment.md) | Installing from a release tag, the stdio launcher, HTTP transport and PM2, the manifest allowlist path |
| [Security model](security.md) | Repo path allowlists, write globs, committer identity, how git and other programs are run, credential isolation, HMAC signing, the HTTP surface, grant coverage |
| [Audit](audit.md) | The audit entry, `effect`, correlation ids, spans, rejection records, integrity classes |

## Compared with other git MCP servers

As of 2026-05-27 (two rows revised 2026-07-21 and 2026-11-08). Other servers change; check
the one you are considering.

| Tool | What it covers | Gap |
|------|----------------|-----|
| `cyanheads/git-mcp-server` (TS) | 28 local git tools | No remote providers, no agent attribution, no audit trail |
| `poly-git-mcp` | GitHub + GitLab + Gitea | Wraps CLI tools — fragile, no audit, no agent ID |
| Official GitHub MCP | GitHub only | No local git, no Gitea/GitLab |
| Official Gitea MCP | Gitea only | No local git, no GitHub/GitLab |
| `j04n-f/woodpecker-mcp` | Woodpecker (6 read-only tools) | No trigger/cancel — githost already exceeds it |

**githost-mcp fills the gap:** local git + multi-provider remote via native APIs + per-agent structured audit trail. It matches the single-provider servers on PR/MR review + diff, CI trigger/rerun/cancel, full release CRUD, and issues — across all three providers behind one audited server.
