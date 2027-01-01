# Audit

Every tool call writes a JSONL entry before returning:

```json
{
  "ts": "2026-05-27T09:14:23.000Z",
  "agent_id": "sysadmin",
  "tool": "git_push",
  "provider": "local",
  "repo": "/home/user/repos/personal/example-repo",
  "params": {"repo_path": "/home/user/repos/personal/example-repo", "remote": "origin", "branch": null},
  "result": "ok",
  "duration_ms": 312,
  "run_id": "0b6c1f4e-6a8e-4d3e-9b1e-3f2a7c5d9e10",
  "task_id": "eb9be435-48bc-4ded-b05b-1296bcb1cc57",
  "session_id": "6f1d0c2a-7b3e-5c4d-8e9f-0a1b2c3d4e5f",
  "trace_id": "9113fefe1e69c4185a50818bcdaddc17",
  "effect": {
    "remote": "origin",
    "ref": "main",
    "old_sha": "1f0e…",
    "new_sha": "d5ae…",
    "forced": false,
    "lease": false,
    "flags": ["FAST_FORWARD"]
  },
  "hmac": "a3f8..."
}
```

## What a call changed: `effect` (0.19.0+)

A successful write call records what it changed in `effect`: SHAs, the resolved ref, a PR,
issue, review, comment, release, run or pipeline number, and counts. Before 0.19.0 the entry
said only that the call succeeded — `git_commit` recorded `{repo_path, identity}` and
`git_push` recorded `branch: null` whenever the branch defaulted.

| Tool | `effect` |
|---|---|
| `git_commit` | `sha` (full), `parent_sha` (or `root: true`), `files_changed` (count); a merge commit adds `merge_parents` (every parent, first parent first) |
| `git_push` | `remote`, `ref`, `old_sha` (or `created: true`), `new_sha`, `forced`, `lease`, `flags` |
| `git_push_force_with_lease` | `remote`, `ref`, `old_sha`, `new_sha`, `forced`, `lease`, `flags` |
| `git_pull`, `git_checkout` | `ref`, `old_head`, `new_head` |
| `git_tag`, `git_branch` | `name`, `target_sha`, `action` |
| `git_branch_delete_remote` | `remote`, `ref`, `old_sha`, `action` |
| `git_clone` | `path`, the remote `host` (never the URL), then `ref` and `head_sha`, or `empty: true` |
| `git_worktree` | `path`, `ref`, `head_sha`, `action` |
| `git_add` | `paths_staged` (count of the whole staged set after the call, including earlier staging) |
| `git_remote` | `name`, `action` (add: the URL's `host`) |
| `*_pr_create` / `gitlab_mr_create` | `pr_number`, `head_sha`, `base` |
| `github_pr_merge` | `pr_number`, `merge_sha`, `method`, `custom_body` (whether `commit_message` was given; never the text) |
| `gitea_pr_merge` | `pr_number`, `merge_sha`, `method`, `branch_delete_requested` |
| `gitlab_mr_merge` | `pr_number`, `merge_sha`, `method` |
| `github_pr_review`, `gitea_pr_review` | `pr_number`, `review_id`, `state` |
| `gitlab_mr_review` | `pr_number`, `state` |
| `gitea_pr_comment` | `pr_number`, `comment_id` |
| `github_pr_update` | `pr_number`, `updated_fields` (names), `marked_ready` |
| `*_issue_write` | `issue_number`, `action` (and `comment_id`) |
| `github_create_release`, `gitea_create_release` | `tag`, `release_id` |
| `gitlab_create_release` | `tag`, `action` |
| `github_release_update`, `gitea_release_update`, `github_release_delete` | `tag`, `release_id`, `action` |
| `gitea_release_delete`, `gitlab_release_update`, `gitlab_release_delete` | `tag`, `action` |
| `release` | `tag`, `tag_sha`, `targets` (per-target `ok`/`error`) |
| `pypi_publish`, `npm_publish` | `target`, `package`, `version` (npm: the registry's host only) |
| `woodpecker_trigger` | `pipeline_id` (the per-repo number), `branch` |
| `woodpecker_restart` | `pipeline_id` (the new run), `restarted_from` |
| `woodpecker_pipeline_cancel` | `pipeline_id`, `action` |
| `github_actions`, `gitea_actions` write methods | `run_id`, `action`, `ref` (`github_actions` dispatch: `dispatched`) |
| `gitlab_pipeline` write methods | `pipeline_id`, `action`, `ref` |
| `github_repo_create`, `gitea_repo_create` | `repo`, `repo_id`, `visibility` |
| `github_fork` | `fork`, `repo_id` |

Rules:

- **Counts and ids only.** No commit message, PR or issue body, file name, URL or log text
  goes into `effect`. Strings are scrubbed through `security.scrub()` (configured tokens,
  URL userinfo and credential shapes; see [Credential isolation](security.md#credential-isolation))
  and then bounded: 256 characters, 16 list items, 16 fields, one level of nesting.
- A field that could not be determined is `null` and named in `effect_incomplete`. The call
  still succeeds — telemetry never fails a tool call.
- Every tool is classified in `effects.py` as `EFFECT_TOOLS` or `READ_TOOLS`, and a test
  fails on an unclassified one. A multi-method tool (`gitea_actions`, `github_pr_review`, …)
  records an effect only for its write methods. A successful write call that recorded no
  effect logs `effect_not_recorded` and is marked `effect_incomplete: ["effect_not_recorded"]`.
- `effect` is a plain dict. New fields extend it.

## Which run, task and trace a call belonged to (0.19.0+)

Every entry carries `run_id`, `task_id`, `session_id` and `trace_id`, `null` when absent:

- `run_id` and `task_id` are the dispatcher run and task-queue task, and `session_id` is
  scoped-mcp's per-client session. scoped-mcp ≥ 1.20.0 forwards them as `X-Forge-Run-Id`,
  `X-Forge-Task-Id` and `X-Forge-Session-Id` when the manifest's githost block sets
  `forward_identity: true`. Run and task ids must be UUIDs and the session id must match
  `[A-Za-z0-9._:-]{1,128}`; anything else is dropped and named in `correlation_invalid`,
  never recorded. githost-mcp's own MCP session id is useless here: scoped-mcp opens a new
  HTTP connection per call.
- `trace_id` is the OTel trace of the `githost.<tool>` span. It joins an entry to its trace
  in your tracing backend even for an interactive session that has no run id.

These ids are attribution, not authorization — see
[Forwarded correlation ids](security.md#forwarded-correlation-ids).

```python
audit_log_query(task_id="eb9be435-48bc-4ded-b05b-1296bcb1cc57")
```

`effect` and the correlation fields sit inside the HMAC'd entry: altering either makes the
entry verify as `tampered`.

## Spans

The `githost.<tool>` span opens when the call's `AuditCtx` is created and ends when the
entry is written, so its own duration is the call's duration (`githost.duration_ms` is kept
as an attribute). Before 0.19.0 it was opened after the work, 23 µs long. Inside it:

- `git.push`, `git.fetch`, `git.pull`, `git.clone`, `git.commit`, `git.add`, `git.checkout`,
  `git.worktree` and `git.ls_remote` child spans around the git operations;
- `http.gitea`, `http.woodpecker` and `http.github` child spans per request, and
  `http.github` / `http.gitlab` per PyGithub / python-gitlab call.

Child-span attributes are a fixed set: method, host, status code, the remote's name, the API
call's method name, and a **path template** built from a fixed vocabulary of API words
(`/api/v1/repos/{}/{}/pulls`). No URL, query string, token, body or exception message goes on
a span; a failed child records only the exception type. The span also carries `forge.run_id`,
`forge.task_id` and `forge.session_id`. W3C trace propagation is FastMCP's: the tool span is a
child of FastMCP's server span, which continues scoped-mcp's trace.

A call that did not succeed also carries a `reason` — the exception message, scrubbed
through `security.scrub()`:

```json
{
  "tool": "git_add",
  "result": "denied:write_glob",
  "reason": "Write denied by policy write_globs scope for '/srv/repo': ['secrets.env'] (source: policy)",
  "duration_ms": 4
}
```

`reason` exists because `result` carries the exception *type* and not its message, so
allowlist rejection, bad repo format and missing remote were all indistinguishable inside
one `error:ValueError` bucket. It is an audit-record field and deliberately **never** a
metric label — messages contain repo paths and branch names, which is unbounded
cardinality. The bounded counterpart is `reason_class` on the `githost.tool.denied` counter,
drawn from a closed vocabulary in `errors.py` and derived from the exception type rather
than from a regex over its message.

A call refused for a bad argument value (as of 0.15.0, e.g. an unknown `method`) also
records which argument was rejected and what was passed, in `params`:

```json
{
  "tool": "github_issue_write",
  "params": {"repo": "owner/repo", "argument": "method", "rejected_value": "comment"},
  "result": "denied:invalid_argument",
  "reason": "method 'comment' is not valid; must be one of: add_comment, close, create, reopen, update. To read an issue, list issues or read comments, use github_issue_read"
}
```

| Field | Meaning |
|---|---|
| `params.argument` | Name of the rejected argument. |
| `params.rejected_value` | The value passed, `null` when it was absent. Scrubbed through `security.scrub()` first, then cut to 64 characters. |
| `params.rejected_value_truncated` | Present, and `true`, only when the value was cut. |

Scrubbing happens before truncation so a credential is never split into a prefix the
scrubber no longer recognises. The scrub has a known limit; see
[Credential isolation](security.md#credential-isolation). An empty value is audited as
`denied:missing_argument` rather than `denied:invalid_argument`. **Audit consumers that
parse `params` will see these keys.**

Each entry is HMAC-SHA256 signed **when `AUDIT_SIGNING_KEY` is set** — with no key the `hmac`
field is simply absent and the entry carries no tamper evidence at all. `audit_log_query`
classifies every returned entry in an `integrity` field, and reports `integrity_summary` counts
plus `signing_key_configured` alongside the results:

| `integrity` | `tamper_detected` | Meaning |
|---|---|---|
| `verified` | `false` | Signed, and the HMAC matches. |
| `tampered` | `true` | Signed, but the HMAC does not match — the entry was altered. |
| `unsigned` | `null` | No `hmac` field. Written while the agent had no key; nothing can be confirmed. |
| `unverifiable` | `null` | Signed, but this process holds no key to check it against. |

`tamper_detected` is retained for older callers and is `null` — never `false` — whenever
integrity could not be established. An unsigned entry is not a clean bill of health.

Example — what did the sysadmin agent push last week?

```python
audit_log_query(agent_id="sysadmin", tool="git_push", since="2026-05-20")
```
