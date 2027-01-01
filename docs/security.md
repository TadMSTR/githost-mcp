# Security model

## Repo path allowlist

Path-taking tools resolve separate read and write allowlists before touching the
filesystem: `ALLOWED_REPO_ROOTS` env (break-glass, applies to both lists) →
`/etc/forge/workspace-policy.yml` → the agent manifest → empty, fail closed. First
match wins — the policy file, once it loads successfully, is authoritative for that
agent even if its own grant is empty. A write op additionally passes through a
glob gate when the resolved grant carries `write_globs`/`write_globs_deny`.

```mermaid
flowchart TD
    call[path-taking tool call] --> env{ALLOWED_REPO_ROOTS set?}
    env -->|yes| envroots[env roots — same list for read + write]
    env -->|no| policy{workspace-policy.yml present + parses?}
    policy -->|yes| proots[policy read/write roots + write_globs]
    policy -->|no| manifest{manifest roots available?}
    manifest -->|yes| mroots[manifest-declared roots]
    manifest -->|no| deny[deny — fail closed]
    envroots --> validate{path under the resolved read/write root?}
    proots --> validate
    mroots --> validate
    validate -->|no| deny
    validate -->|yes, read op| allow[proceed]
    validate -->|yes, write op| glob{write_globs/write_globs_deny set?}
    glob -->|no| allow
    glob -->|yes, matches allow and not deny| allow
    glob -->|yes, denied by glob| deny
```

`Config` carries separate `allowed_read_roots` and `allowed_write_roots`. Read tools
(`git_status`, `git_diff`, `git_log`, `git_show`, `git_branch list`, `git_remote list`,
`git_worktree list`) validate against the read list; write tools (`git_add`, `git_commit`,
`git_push`, `git_push_force_with_lease`, `git_pull`, `git_tag`, `git_checkout`,
`git_branch create/delete`, `git_branch_delete_remote`, `git_remote add/remove`,
`git_worktree add/remove`, `release`) validate against the write list, as does the
destination `git_clone` computes. `allowed_repo_roots` remains
as a deprecated alias of `allowed_write_roots` for any caller not yet migrated.

The check also covers the directories git will use. After opening a repo, its git dir,
common dir, object dir and work tree (when it has one) must each resolve inside the same
root list, both as GitPython reports them and as `git rev-parse` resolves them, so a `.git`
file or `core.worktree` (in the config or `config.worktree`) can't send git outside it.
The object dir is checked before anything under it is read. Every object store in
`objects/info/alternates`, followed recursively, must be inside the list too. The file is
split on newlines only, as git reads it; an entry that is C-quoted or holds another control
or line-break character is refused, and so is a link at `objects/info` or
`info/alternates`. A linked worktree is opened when
its main checkout is inside the list, and not otherwise.

A policy value for `read_roots`, `write_roots`, `write_globs` or `write_globs_deny` that is
present but not a list of strings refuses to load, naming the agent and the key. A key set
to null is read as missing, an empty list. Read as an
empty list, a scalar `write_globs` would have meant "no glob restriction".

Resolution order (first match wins, see the diagram above):

1. `ALLOWED_REPO_ROOTS` env — the break-glass override, unchanged: applies the same root
   list to both read and write.
2. `/etc/forge/workspace-policy.yml` (path overridable via `WORKSPACE_POLICY_PATH`) — a
   central grant file keyed by agent ID, giving `read_roots`, `write_roots`, and
   optionally `write_globs`/`write_globs_deny` per agent. Once this file loads
   successfully it is authoritative for the requesting agent — an agent with no entry in
   `agents:`/`explicit_agents:` gets zero roots and does **not** fall through to the
   manifest. A missing, unreadable, or non-mapping file is the only case that falls
   through.
3. The agent manifest's `git_backed: true` `workspace_access` entries at
   `AGENT_MANIFEST_PATH` — now the third fallback rather than the second.
4. Empty — fail closed, all operations disabled.

**Recommended shape.** Declare a small set of *container roots* (e.g. `~/repos/gitea`,
`~/repos/personal`) rather than per-repo paths, so a repo created inside an
already-granted root is covered automatically — per-repo manifest entries leave every new
repo without access until someone adds it. `default_read: all` grants every agent listed in
`agents:` read across every declared root regardless of that agent's own `write_roots`;
`write_roots` and `write_globs`/`write_globs_deny` are then set per agent (e.g. a
docs-writing agent scoped to `docs/**`-style globs within its write roots — see
[Write glob scoping](#write-glob-scoping) below). Agents not listed in `agents:` or
`explicit_agents:` get nothing.

**Behavior change (relevant to any deployment still on manifest-only resolution):** a
manifest `access: readonly` entry now populates `allowed_read_roots` (previously it
granted **no access at all**). `access: readwrite` continues to populate both read and
write lists.

**Roots are matched as written (0.21.0).** A root is expanded (`~`) and normalised, never
resolved, and only the requested path is resolved. A root that is itself a symlink is
refused: at load (logged as `allowlist_root_refused_symlink` with its path) and at check
time (named in the refusal).

**When no source yields a root for the requested operation, it is denied** — fail closed,
not open. A malformed or unreadable manifest or policy file resolves to zero roots rather
than raising, so it fails closed the same way an unset `ALLOWED_REPO_ROOTS` does.

## Write glob scoping

A `workspace-policy.yml` grant can additionally narrow write access to a glob subset of
`allowed_write_roots` via `write_globs` (allow) and `write_globs_deny` (deny) — e.g.
scoping the writer agent to `docs/**` within a repo it otherwise has full write roots for.
`validate_write_globs()` (`security.py`) enforces this in `git_add` (against the paths
passed in, which git then stages as literal paths, with no wildcard or pathspec magic) and again in `git_commit` (against the *full staged set*, since a commit
commits whatever is staged regardless of what a prior `git_add` call itself validated).
The deny list is evaluated after the allow list and wins — an allow pattern like
`**/*.md` can never override a deny entry such as `**/AGENT_WORKSPACE.md`. An agent with
neither `write_globs` nor `write_globs_deny` configured is unrestricted within its
`allowed_write_roots`, matching prior behavior.

Patterns are plain `fnmatch` globs, not path-aware doublestar globs: `**/*.md` requires a
literal `/` before the filename and will not match a bare top-level `README.md` — the
policy schema accounts for this with separate `README*`/`CHANGELOG*`-style entries for
root-level files. Paths are normalized with `os.path.normpath()` before matching, and any
path whose normalized form is absolute or still starts with `..` is denied outright,
independent of glob match — closing a traversal shape (`docs/../src/exploit.py`) that
would otherwise textually match a `docs/**` allow glob. A rejection raises
`WriteGlobDenied`, logged as a distinct `denied:write_glob` audit-trail result rather than
the generic `error:ValueError` other validation failures get.

As a fail-closed backstop, if a resolved grant carries `write_globs`/`write_globs_deny`
but the running code has no enforcement path for it, writes are denied entirely rather
than silently becoming unrestricted across the full `allowed_write_roots`. Enforcement
now exists (`_GLOB_ENFORCEMENT_IMPLEMENTED = True` in `security.py`), so this backstop is
currently dormant — it exists to prevent a future revert of the enforcement code from
silently widening a glob-scoped agent's grant again.

## Per-agent committer identity

`GIT_AGENT_NAME` and `GIT_AGENT_EMAIL` set the git author/committer on commits to repos
you control. Defaults to `{AGENT_ID}-agent` / `{AGENT_ID}@forge` when not explicitly set.
Values are sanitized (newlines and null bytes stripped) to prevent git header injection.
Those commits also append `agent-id: {AGENT_ID}` as a trailer.

## Public identity on third-party repos

An agent identity is useful on repos you control and is a disclosure on ones you don't: it
names your internal agents in permanent public git history, where an external maintainer
has no use for it. `git_commit` therefore picks its identity from the repo's remotes.

A repo is **forge-controlled** when *every* remote is either owned by an account listed in
`FORGE_OWNED_OWNERS` or hosted on the configured `GITEA_URL` host (any org). Those commits
get the agent identity and the `agent-id:` trailer. If **any** remote is third-party, the
commit gets `GIT_PUBLIC_NAME`/`GIT_PUBLIC_EMAIL` and no trailer.

Detection is by remote rather than by a flag the caller passes, because the caller
forgetting the flag is precisely how the existing contamination happened.

It deliberately does not read the owner of `origin` alone. Which remote is `origin` is an
artifact of how the clone was made — for a fork checkout, `origin=upstream, fork=ours` and
`origin=ours, upstream=theirs` are both common — so an origin-only rule answers the same
situation two different ways, and gets the fork-under-your-own-account case wrong in the
leaking direction.

| Situation | Identity |
|---|---|
| No remotes | agent — nothing to publish to |
| All remotes on the Gitea host | agent + `agent-id:` trailer |
| GitHub repo under a forge-owned account, **not** a fork of a repo you don't own, **private** | agent + trailer |
| GitHub repo under a forge-owned account, **not** a fork, **public** (0.21.0) | public, no trailer |
| GitHub repo under a forge-owned account that **is** a fork of a repo you don't own | public, no trailer |
| Fork provenance or visibility could not be determined | public, no trailer |
| Any third-party remote | public, no trailer |
| A remote URL that cannot be parsed | **refused** |
| A local filesystem path remote | agent — a path on your own disk |

### Why the remotes alone are not enough

`TadMSTR/githost-mcp` (a project of yours) and `TadMSTR/claudecodeui` (your fork of someone
else's project) are byte-identical from the remotes alone. Clone the fork directly and never
add an upstream remote — a normal thing to do, and a cross-repo PR can be opened from the API
without one — and remote-parsing alone says "forge-controlled", writing the agent identity
into a third-party PR.

So when the remotes say forge-controlled *and* a remote is a GitHub repo under a forge-owned
account, `git_commit` consults GitHub's own record of whether that repo is a fork, and of
what. The result is cached in the repo's `.git/config` under
`githost-mcp.upstream-provenance`, so this costs one API call per repo, not one per commit.
Repos on the Gitea host, and repos already resolved as third-party from their remotes, never
trigger a lookup.

If the lookup cannot be completed — no `GITHUB_TOKEN`, no network, rate limited — the commit
resolves to the **public** identity, and the result is not cached, so a transient failure does
not pin the answer for the repo's lifetime. That direction is deliberate: the cost is a
missing `agent-id:` trailer on an internal repo, against leaking the agent identity into
permanent public history. Since the audit log records the real acting agent in both modes,
what is lost is a convenience, not accountability.

**Visibility (0.21.0).** A repo of your own that is public is public history
too, so an owned, non-fork GitHub repo gets the agent identity only when GitHub says it is
private. The answer is cached per process per repo (a restart re-reads it), and the
provenance lookup fills it from the same API response, so it costs no extra call there. A
failed or non-boolean answer resolves public and is not cached. `identity_reason` says
which it saw: `public repository: <owner/repo>`, `…, and private`, or `visibility could
not be determined`. Gitea and local-path remotes are unchanged.

Two refusals, both deliberate. An unparseable remote is refused rather than guessed at:
defaulting to the agent identity leaks it, defaulting to the public identity breaks
attribution on internal repos, and an error the caller can resolve with an explicit
`identity=` argument beats either. A resolved public identity that still looks like an
agent identity (`*@forge`, `*-agent`) is also refused — a repo-local `user.email` is enough
to produce one, and it would be the same leak under a different label.

`GIT_PUBLIC_NAME`/`GIT_PUBLIC_EMAIL` fall back to the repo's own git config
(`user.name`/`user.email`) when unset.

**This changes the commit object only.** Every audit entry records the real acting agent in
both modes — `write_audit_entry` reads the process-wide agent ID and never consults identity
resolution. Inverting that would turn a disclosure fix into an accountability hole.

`git_commit(identity=...)` overrides the detection in either direction: `auto` (default),
`agent`, or `public`.

## Query limits

`git_log` caps the `limit` parameter at 200 entries regardless of the requested value, preventing excessive history traversal.

## How git and other programs are run

githost-mcp never runs a shell, but it does start other programs, and it is honest to say
which:

- **Local git is the `git` binary.** GitPython, which the local tools use, runs `git` as a
  child process with an argument list (`tools/git_local.py`). There is no shell in between,
  so shell metacharacters in an argument are just characters. `git diff` is read with a
  deadline and killed after 30 s (`DIFF_TIMEOUT_S`, `tools/git_local.py`); `git_clone` is
  killed after 120 s (`CLONE_TIMEOUT_S`, `bootstrap.py`).
- **Publishing runs build and upload tools.** `pypi_publish` runs `python -m build` and
  `twine`, `npm_publish` runs `npm`, and `release` runs `twine upload` and `npm publish`, each through
  `subprocess.run` with an argument list, a timeout of 30-120 s, and the allowlisted
  environment described under [Publish child environment](#credential-isolation)
  (`tools/registry.py`, `tools/release.py`). No call in the package passes `shell=True`.

Because a real `git` runs, the inputs that reach it are checked first, not merely passed
as argv: repo paths and the directories git will use against the allowlists (above), ref and
branch names against `validate_ref` and the plain-name rule before they go into a refspec,
and remote URLs against `validate_remote_url`, which accepts only `http(s)://`, `ssh://`,
`git://` and scp-style remotes, so embedded credentials and git's `ext::`/`fd::` helpers
(which git would run as commands) are refused (`security.py`). A ref or remote URL that
starts with `-` is refused too, so it cannot be read as a git option. What this does not
cover: a repository's own hooks and git configuration still run, as they would for any git
command in that repository.

## Credential isolation

Token values never appear in:
- JSONL audit entries (credential filter applied before write)
- structlog output (processor filter bound to logger)
- tool return values (scrubbed before return)
- exception messages (caught at provider layer and re-raised without token value)

As of 0.9.0, every caller-facing error return in the tool modules (`git_local.py`,
`release.py`, `woodpecker.py`, `registry.py`, `gitea.py`/`github.py`/`gitlab.py`) is
scrubbed via **`security.scrub()`** (configured tokens, then URL userinfo, then credential
shapes since 0.21.0) rather than `mask_credentials()` alone. `mask_credentials()` only replaces githost-mcp's
own *configured* token values, so a credential a human embedded in a remote by hand
(`https://user:token@host/...`) previously survived it. `redact_url_credentials()` strips
the userinfo component from any scheme-qualified URL by shape, independent of whether
githost-mcp knows the token. scp-style remotes (`git@github.com:owner/repo.git`) have no
scheme and are left readable — that's the form most SSH remotes use. This
closes the gap where `git_push`'s new `summary` field (the remote's raw rejection text)
could otherwise have surfaced a credential verbatim.

**Credential shapes (0.21.0).** `scrub()` also redacts by shape: the value
after an `Authorization` keyword (quoted as in a dict or JSON repr, or prefixed as in
`HTTP_AUTHORIZATION=`) that follows a `Bearer`, `token`, `Basic`, `Digest` or `Negotiate`
scheme word, or is at least 20 characters with no scheme word; and vendor-prefixed tokens (`ghp_`, `gho_`,
`ghs_`, `ghu_`, `ghr_`, `github_pat_`, `glpat-`, `xoxb-`/`xoxp-`, `npm_`, `pypi-`), keeping
the prefix (`ghp_***`). Because `scrub()` sits on every return path, the shapes are narrow,
and a corpus of real failure text from git, PyGithub, httpx, twine and npm
(`tests/fixtures/scrub_corpus.json`) checks both directions: every planted credential is
redacted, and every ordinary message comes back byte-identical. The two real leaks it
holds are git stderr: a curl trace, and a failing hook printing its environment. A
credential with none of these shapes, held nowhere in this process's config, still passes.

URL userinfo is found with one authority parser (`security.split_authority`), shared by
the remote-URL validator, the redactor, `url_host` and the npm registry target. Any `@`
before the first `/` makes everything up to the last such `@` userinfo, even with a `?`,
`#` or quote in front of it, so the redactor never removes less than the 0.20.0 pattern
did. A credential in front of a `/` (`https://<token>/x@host/...`) also counts as userinfo
when the part before the first `/`, `?` or `#` is not host-shaped and the part after the
last `@` is a host (a dotted name, an IP literal, `localhost`, `name:port`, or a bare name
when the head could not be a host). Userinfo that holds a `/`, `?` or `#` is ambiguous: the
validator refuses the URL, the redactor removes it, and `url_host` returns no host rather
than guess. A URL in free text ends at whitespace or the next URL, not at a quote.

Residuals: a dotted credential (a JWT), or a `name:<1-5 digits>` pair (the shape of
`host:port`), in front of `/…@host` reads as a host and is not redacted; and an `@` that
sits only after the first `/` behind a single-label head (`https://verdaccio/@scope/pkg`)
is read as part of the path. Redaction can also remove text that is not a credential: in
output with no whitespace (compact JSON in an error body), a URL with no `/` followed later
by any `@` makes everything between them userinfo, so
`{"url":"https://github.com","email":"dev@example.com"}` comes back as
`{"url":"https://***@example.com"}`. That is the 0.20.0 pattern's behaviour, kept so the
redactor never removes less than it did.

Subprocess output (`twine`, `npm`, `python -m build`) is scrubbed before it is cut to 500
characters, not after: cutting first could split a token past recognition.

**Publish child environment (0.21.0).** `python -m build` runs the
repository's own build backend, and `npm publish` its lifecycle scripts, so publish
children run repository code. `clean_env()` gives them an allowlisted environment (`PATH`, `HOME`, `USER`, `LOGNAME`, `SHELL`, `TERM`,
`LANG`, `TZ`, `TMPDIR` and the seven POSIX `LC_*` names), and each call site adds the one
credential its child needs (`TWINE_PASSWORD`, `NPM_TOKEN`). Tests run a real
`python -m build` and a real `npm pack` with code that writes the environment it got.
GitPython's own git children, and repository hooks, still get the full environment. The allowlist keeps the environment out of a child's inherited variables;
it does not isolate the child. Build code runs as githost's own user, so it can still read
the parent process's environment from `/proc` and files under `HOME`. That residual closes
only with per-agent OS users. The allowlist also drops proxy and CA variables
(`HTTPS_PROXY`, `SSL_CERT_FILE` and similar); a host that needs them for publishing does
not get them in the child.

Each provider has its own env vars — a compromised GitHub token does not expose Gitea or GitLab credentials.

## HMAC tamper-evidence

`AUDIT_SIGNING_KEY` is a server-side secret set in the launcher, per agent. When it is set, each
JSONL entry includes `hmac: HMAC-SHA256(canonical_json, key)`. This is symmetric (same key signs
and verifies) — it proves the file wasn't edited after write, not that the agent identity is
genuine. Agent identity proof is the scoped-mcp layer's job.

The key is **not enforced at startup**: an agent launched without one starts normally, logs an
`audit_signing_key_unset` warning naming itself, and writes unsigned entries from then on. Those
entries report as `unsigned` from `audit_log_query` (see [Audit Architecture](audit.md))
rather than as verified, and stay identifiable as unsigned after a key is later added — the
absence of an `hmac` is a property of the entry, not of the current config. Refusing to start
without a key is a deployment policy choice and is deliberately not made here; it would take an
agent offline for a missing secret rather than degrade visibly.

## Forwarded correlation ids

`run_id`, `task_id` and `session_id` are **attribution, not authorization**. githost-mcp trusts
any caller that holds its bearer token, and anyone holding the token can send any value in
the `X-Forge-*` headers. In a deployment where only an MCP proxy such as scoped-mcp holds it, a process running
as the same user that reads the token could forge a run id. Nothing in githost-mcp gates on
these ids, and nothing should: they are validated for shape, recorded, and that is all.

## HTTP transport surface

`TRANSPORT=http` (see [Deployment](deployment.md)) opens a local network listener where stdio mode has
none. Two controls are mandatory together, not either/or:

- **Loopback-only bind, fail closed.** `main()` refuses to start if `HTTP_HOST` resolves to
  anything other than `127.0.0.1` / `localhost` / `::1`, unless `GITHOST_MCP_ALLOW_NONLOOPBACK=1`
  is set explicitly. There is no default that silently exposes the port beyond the host.
- **Bearer token auth.** When `GITHOST_MCP_AUTH_TOKEN` is set, FastMCP's built-in
  `StaticTokenVerifier` rejects any request without a matching `Authorization: Bearer <token>`
  header (401). scoped-mcp's manifest `headers` block supplies it — see
  [Running as PM2 services](deployment.md#running-as-pm2-services). The token is included in the credential filter (`audit.py` / `security.py`),
  so it's never written to logs or the audit trail — **provided it's at least 16 characters**;
  the scrub only redacts tokens over 4 characters, so `main()` separately hard-fails on a
  shorter token rather than silently accepting one the filter can't reliably catch.

githost-mcp will not ship `TRANSPORT=http` with a reachable port and no token configured, or with
a token under 16 characters — both are config errors, not a supported deploy shape. In stdio mode
(the default), neither control is relevant: there's no listening port to protect.

## Grant coverage

A new githost verb must not reach an agent by accident, and a destructive one must not
ship without a HITL gate. Three pieces make that checkable by a machine:

- **Every tool is classified.** `effects.py` puts each tool in `READ_TOOLS` or
  `EFFECT_TOOLS`. `HITL_TOOLS` is the subset of effect tools a manifest may grant only
  behind a HITL approval: the three merges, `git_branch_delete_remote`,
  `git_push_force_with_lease`, the three `*_release_delete`, `woodpecker_pipeline_cancel`,
  `release`, `npm_publish`, `pypi_publish` and the two `*_repo_create` (14 tools). A
  closed-world test fails on a registered tool that is unclassified, and on a HITL tool
  that is not an effect tool. A new effect verb's author decides on `HITL_TOOLS` too.
  The rest, `UNGATED_EFFECT_TOOLS`, is pinned by a test as well, so taking a verb out of
  the class is a reviewed edit. Ungated is not the same as harmless: `git_tag` push, the
  release create/update tools and `github_actions` workflow dispatch can trigger an
  irreversible registry publish in a repo that publishes on a tag, a release or a
  dispatch, `github_actions`/`gitlab_pipeline` can cancel a pipeline, and `git_push` can
  fast-forward a default branch (the effect the merge gate exists for), with server-side
  branch protection as the only control. `woodpecker_trigger` and `woodpecker_restart`
  start or re-run whatever pipeline the repo defines. githost puts no control on those today. `effects.py` gives the reason for each, and their gating is
  an open decision.
- **`githost-mcp --list-tools [--json]`** prints every registered tool with its `kind`
  (`read` | `effect`) and `hitl` flag, then exits. It starts no server, needs no env var,
  and writes neither the audit log nor the app log, so it runs against a freshly built
  venv before the service restarts. Exit 0, or 2 on an internal error.

  ```bash
  $ githost-mcp --list-tools --json
  {"server": "githost-mcp", "version": "0.21.0",
   "tools": [{"name": "audit_log_query", "kind": "read", "hitl": false}, ...]}
  ```

- **A deploy-time grant linter consumes that JSON.** The one this project is deployed
  with refuses a manifest that grants a `hitl: true` tool not listed in its
  `hitl.approval_required`, and names allowlist entries the server no longer serves. It
  runs against the new venv before githost-mcp restarts on a new wheel.
