# Changelog

## [Unreleased]

Documentation, tests and CI only; nothing in the server changes.

### Changed

- **docs: README rewritten to the repo README standard.** The README is a landing page now
  (what it is, one diagram, features, a four-command quickstart, required configuration),
  and the reference moved into `docs/`: `tools.md`, `configuration.md`, `deployment.md`,
  `security.md`, `audit.md` and an `index.md` that also carries the comparison with other
  git MCP servers. `docs/tools.md` adds a table per tool group with every tool's parameters
  and return shape, generated from the signatures and read from the return statements.
- **docs: the install recipe's checks stop the install.** `docs/deployment.md` runs it as a
  script under `set -euo pipefail`, picks the `ls-remote` line whose refname is exactly the
  tag, and compares the installed version with `$VERSION`; the launcher assigns each secret
  before exporting it. The README's credential-scrubbing line now matches `docs/security.md`,
  and that page's first sentence, lost in the move, is back.
- **The "no subprocess" claim is gone.** The README said local git ran "entirely through
  gitpython — no subprocess, no injection risk". GitPython runs the `git` binary, and the
  publish tools run `python -m build`, `twine` and `npm`. `docs/security.md` "How git and
  other programs are run" now says what the code does: argument lists, no shell, timeouts,
  and the input validation in front of git.
- Forge-specific deployment detail left the public docs (the `forge-deploy` paragraph, a
  reference to forge's proxy wiring, internal tracker numbers). The code's own defaults
  (`/etc/forge/workspace-policy.yml`, `~/.claude/manifests/{AGENT_ID}-agent.yml`,
  `~/repos/personal/_worktrees`, `{AGENT_ID}@forge`, `TadMSTR`) are still documented as
  defaults, because they are.
- The tool-count tests read `docs/tools.md`, and a new one checks that the tool tables name
  exactly the registered tools. Adds a `docs-lint` workflow (markdownlint and an offline
  lychee link check) and `.markdownlint-cli2.yaml`; Dependabot's `github-actions` limit rises
  from 6 to 8 for the two actions it brings.

## [0.23.0] — 2026-12-26

`woodpecker_list_pipelines` can filter by commit. The release also carries the repository
security baseline, which changes CI and repository metadata only.

### Added

- **`commit` filter on `woodpecker_list_pipelines`**: a full sha, or a prefix of at least 7
  lowercase hex characters. A 40- or 64-character value matches only that exact sha. Any
  other value (uppercase, non-hex, fewer than 7 characters) is refused before a request is
  made. Woodpecker has no server-side commit filter and silently ignores unknown query
  parameters, so the value is never sent: rows are matched here.
- **`scanned` and `scan_complete`** in the response when `commit` or `ref` is set.
  `scanned` is the number of rows read. `scan_complete` is true only when the scan read
  through to the oldest pipeline the server filters allow and returned every match it read.
  It is false when the scan stopped first, at `limit` matches or at the 250-row bound, or at
  a page body that is not a list.
  An empty list with `scan_complete: false` does not mean no pipeline ran. A row that a
  pipeline created mid-scan pushes onto the next page is returned once. A pipeline deleted
  mid-scan pulls every older row up one place, so one row can fall between two pages
  unread: `scan_complete: true` is not proof against concurrent deletions.

### Changed

- **The exact-`ref` filter scans past the first page.** It used to read one page, which
  asked for 100 rows but got 50 (Woodpecker v3.21.0 caps a page at 50), so a page of
  near-misses (Woodpecker matches `ref` as a substring) could return fewer rows than
  `limit` even when more matches existed. `ref` and `commit` now share a bounded scan:
  pages of 50, stopping at `limit` matches, at the end of the history (an empty page, or a
  page shorter than one already served), or at 5 pages, which caps the requests one call
  makes. The end is never inferred from the page size asked for, since the server can
  lower it. With neither filter set, the tool still makes one request with
  `perPage=limit` and returns the same fields as before.

### Security

- **docutils 0.23 → 0.23.2 in the lock** (dev only, through `readme-renderer`), for two
  published advisories that failed the dependency audit.

- **`.gitleaks.toml` had no rules.** It set an allowlist but neither `[[rules]]` nor
  `[extend] useDefault = true`, and gitleaks reads such a file as a complete config with
  zero rules, so any scan that loaded it reported "no leaks found" whatever the tree held.
  It now extends the default ruleset. The blanket `tests/` exemption is replaced by the four
  exact synthetic fixture values, exempt under `tests/` only, so a new credential-shaped
  string in a test fails the scan unless gitleaks' inline allow comment or a
  `.gitleaksignore` entry suppresses it (gitleaks honours both; review them like the
  config). A full-history
  scan under the default rules finds nothing else.
- **Secret scanning in CI** (`secret-scan.yml`): gitleaks 8.30.1, pinned by version and
  archive SHA-256, on every PR and push to `main`, plus a weekly full-history scan.
  The scan passes `-m` to `git log`, so a line that exists only in a hand-resolved merge
  conflict is scanned too. `tests/check_gitleaks_gate.py` proves the gate can fail first:
  it plants a synthetic credential in throwaway copies (at the root, under `tests/`, under a
  nested `tests/`, and only in a merge resolution) and a listed fixture value outside
  `tests/` (at the root, and under `tests2/`), requires each scan to go red, then requires
  the real tree to go green. It reads the scan's `--log-opts` from the workflow and fails if
  `-m` is missing. The binary is staged in a `mktemp -d` before install.
- **CodeQL** (`codeql.yml`) for `python` and `actions`, `security-and-quality` queries.
- **OSSF Scorecard** (`scorecard.yml`), results published.
- **Dependabot** (`.github/dependabot.yml`): `uv` (the lock CI tests) and `github-actions`,
  with codeql-action grouped on both the version and security channels.
- `.github/CODEOWNERS`, and `*.key` / `*.pem` in `.gitignore`.

### CI

- The coverage floor is ratcheted from 80 to 93, the measured total (93.52% on Python 3.11
  to 3.14, 2026-12-16), and the comment above it records the number and the date.

## [0.22.0] — 2026-12-14

Hardening of the local git tools. No new tool and no new parameter. `git_diff` gains a
`truncated` field. Several calls that used to succeed are now refused; each is listed below.

### Security

- **Caller strings no longer reach git as options.** `git_checkout`'s `ref` and
  `git_log`'s `branch` are refused when they start with `-` or hold whitespace or control
  characters, the rule `git_worktree`'s `base` already had. `git_checkout` also ends the
  revision with `--`, so a ref that names no revision is an error rather than a path to
  restore. A remote branch's short name still checks out. `git_pull` validates `remote`
  like `git_push` does, and `git_worktree add` ends options before its path.
- **`git_add` stages literal paths.** The write-glob scope is checked against the strings
  passed, so git now reads them as literal paths too (`GIT_LITERAL_PATHSPECS`). **A
  wildcard or `:(magic)` argument no longer expands: name the files or a directory.**
- **The directories git uses must be inside the allowed roots.** A repo is refused when its
  git dir, common dir, object dir or work tree resolves outside the roots the tool checks:
  read roots for read tools, write roots for write tools. Each is checked both as GitPython
  reports it and as git itself resolves it. Every object store listed in
  `objects/info/alternates` (followed recursively) is checked the same way, the object dir
  before anything under it is read. The file is split on newlines only, as git reads it;
  an entry that is C-quoted or holds another control or line-break character is refused,
  and so is a link at `objects/info` or `info/alternates`. A `.git` file,
  `core.worktree` (in the repo's config or `config.worktree`) or an alternates entry could
  previously point git elsewhere. A linked worktree whose main checkout is under a write
  root is unaffected. **A worktree whose main checkout sits under a read-only root can no
  longer be written through.**
- **`git_branch_delete_remote` refuses `main`, `master` and the remote's default branch**,
  the same rule `git_push_force_with_lease` applies, and also refuses when the default
  can't be determined. Refusals are audited as `denied:protected_branch`. An absent branch
  is still reported as `already_absent`.
- **A workspace-policy grant value that is not a list of strings refuses to load.** A
  scalar `write_globs` or `write_globs_deny` used to read as an empty list, which means no
  glob restriction. `write_roots` and `read_roots` get the same check. A missing key, or
  one present with a null value, still means none.

### Fixed

- **`git_diff` returns patch text.** It called the diff without patch generation, so `diff`
  was always empty. `staged=True` compares HEAD to the index in the forward direction (a
  staged new file used to read as deleted) and lists staged files on an unborn branch.
  Patch text is capped at 200,000 bytes across all files, and the first 1,000 changed files
  are listed. Each file's patch is read from git only while the cap has room, and git is
  stopped at the cap, so a large change costs no more than the cap. `truncated` says when
  a patch was cut or emptied, or a file was left out. A file whose patch git fails to
  produce, or doesn't finish within 30 seconds, makes the call an error, never an empty
  patch.
- **`git_push` reports `pushed_sha` only from a ref the push updated** (vikunja#1450). It
  read the tracking ref by name. A fetch refspec that doesn't map the branch leaves that ref
  stale, and the stale sha was reported. It now follows the remote's fetch refspecs,
  including negative ones. With no mapping, `pushed_sha` is `null` and the audit effect
  names `new_sha` in `effect_incomplete`. `git_push_force_with_lease` now does the same:
  it used to report the local sha read before the push in that case.

### Tests

- Tool-level tests for every write tool on a repo under a read-only root, for every write
  tool on a `.git` file pointing into a read-only root, and for the guards above.
- `git_diff` is tested against real git with a configured external diff command and diff
  driver command, neither of which may run.

## [0.21.2] — 2026-11-15

The tool surface is unchanged: no new tool, no new parameter.

### Fixed

- **`woodpecker_list_pipelines(ref=...)` is an exact match** (vikunja#1449). Woodpecker
  v3.19.0 matches the `ref` filter as a substring (`GetPipelines` sets `RefContains`, and the
  datastore applies a `LIKE`), so `ref="refs/pull/1"` also returned PR 12's and PR 123's
  pipelines. The filter is still sent, to narrow the page, and the rows are then kept only
  where `ref` is equal to the argument. With `ref` set, up to 100 rows are requested before
  that filter, then cut to `limit`. **A caller that passed a partial ref, such as
  `refs/pull/12`, now gets nothing back. Pass the full ref, e.g. `refs/pull/12/head`.**
- **Three paginated reads now page inside the provider span** (vikunja#1451):
  `github_pr_comments`, `github_actions` `list_jobs` and `get_run_logs`, and
  `github_commit_checks(annotations=True)`. They iterated a PyGithub `PaginatedList` after
  `github_call` had closed its span, so every page request missed the span and its
  credential masking. They now go through `github_list()`. The 50-annotation cap,
  `annotations_truncated` and `annotations_error` are unchanged, with one difference: a check
  run whose annotation paging fails part-way now contributes none of its annotations, where it
  used to keep the ones read before the failure. Annotations from the runs before it are kept.
- **The `git_clone` branch refusal names the branch it refused** (vikunja#1230). For an agent
  whose grant carries `write_globs_deny`, any explicit `branch=` is refused, the default
  branch's own name included, but the message always said `(non-default branch)`. It now
  says `(explicit branch 'main')` and to omit `branch`.

### Changed

- `LOG_FILE` and `AUDIT_LOG_FILE` default to `~/.local/state/githost-mcp/logs/githost-mcp.log`
  and `~/.local/state/githost-mcp/audit/githost.jsonl`, replacing one host's `/opt/appdata`
  paths (vikunja#1274). A leading `~` in a set value is now expanded too; an absolute path is
  unchanged. A deployment that sets both variables, as the shipped `ecosystem.config.js` does
  through each agent's env file, sees no change. `ecosystem.config.js` names its shared env
  file once, as `SHARED_ENV_FILE`.

## [0.21.1] — 2026-11-14

### Security

- `uv.lock`: dnspython 2.9.0 → 2.9.2 (CVE-2026-128089) and opentelemetry-api 1.45.1 →
  1.45.2 (CVE-2026-126360), with opentelemetry-sdk 1.45.2 and
  opentelemetry-semantic-conventions 0.66b2 moving alongside. The Dependency audit job
  failed on both once the advisories were published. No code change.
- `pyproject.toml`: the `otel` extra's `opentelemetry-api` floor rises to 1.45.2, so a pip
  install of `githost-mcp[otel]` can no longer keep 1.45.1.

### Added

- `ecosystem.config.js`: a `githost-mcp-memory-sync` process on port 8629, for the
  memory-sync agent's weekly commit of distilled notes. Its manifest grants five verbs
  (`git_status`, `git_add`, `git_commit`, `git_push`, `git_log`), and the workspace policy
  gives it write on one repo. No code change.

## [0.21.0] — 2026-11-08

Correctness sweep (githost-scoped-2026-11 part 4). Every tool does what it says and records
what it did. The tool surface is unchanged: 79 tools, 14 `hitl: true`. Two tools gain
optional parameters.

### Added

- `github_pr_merge(commit_message=None)`: the merge commit body. The audit entry records
  `custom_body: true|false`, never the text (vikunja#1445).
- `gitea_pr_merge(delete_branch_after_merge=False)`: delete the head branch once merged;
  the effect records `branch_delete_requested` (vikunja#628).
- `git_commit`'s effect records `merge_parents` (every parent, first first) for a merge
  commit (vikunja#1300).

### Fixed

- `git_commit` concluding a conflicted merge now records every parent and clears
  `MERGE_HEAD`/`MERGE_MSG`/`MERGE_MODE`/`MERGE_RR`/`AUTO_MERGE`, in a plain clone and in a
  linked worktree. Before, it wrote a one-parent commit and left the merge state behind
  (vikunja#1300).
- `git_commit` with `GIT_SIGNING_KEY` set failed on every commit with an agent identity:
  the identity was passed after the subcommand, where git reads `-c` as
  `--reedit-message`. It now goes in the author/committer environment.
- `gitea_pr_merge` sent its title as `merge_message_title`, which Gitea does not have, so
  `message` was ignored. It is now `merge_title_field`.
- `gitea_commit_status` reads every page of contexts (up to 10 × 50) and takes the worst
  state. Gitea computes the combined `state`, and `total_count`, over one page, so a
  failure past the first page read as success (vikunja#1430).
- `validate_ref` accepts a leading `_` and `#`, which are valid branch names, and now
  refuses a dot-led path component and `.lock` (vikunja#1429).
- PyGithub list calls read their pages inside the call's span; they were fetched later,
  outside it.
- `git_add` reports the staged set from the index. On an unborn branch it echoed its
  arguments, so a directory counted as one path.
- `git_push` reports the sha git actually pushed (the remote-tracking ref), not one read
  before the push.
- `git_push_force_with_lease` refuses to report success for an up-to-date push whose
  `expected_sha` was stale: git skips the lease check when nothing moves.
- `push_effect_fields` marks its fallback (`ref_matched: null`, in `effect_incomplete`)
  when no PushInfo names the branch (vikunja#1434).
- `npm_publish` records the host of the registry npm picks for the package (scope
  registry, argument, or `.npmrc`), and null when `publishConfig` or a competing scope
  registry leaves it in doubt, not an assumed `registry.npmjs.org` (vikunja#1435). `npm_identity` reads a regular file only, bounded,
  and a JSON object; `dist_identity` is null when `dist/` holds more than one package or
  version, or a file whose name it can't read (vikunja#1434).
- README: the effect table now matches what each tool emits.

### Security

- `scrub()` redacts credential shapes too: an `Authorization` value after a `Bearer`,
  `token`, `Basic`, `Digest` or `Negotiate` scheme word (or a bare value of 20+
  characters), in header, dict, JSON and `HTTP_AUTHORIZATION=` forms; and vendor-prefixed
  tokens (`ghp_` and the other GitHub prefixes, `glpat-`, `xoxb-`/`xoxp-`, `npm_`, `pypi-`). Tested against a corpus of real failure text in both directions
  (vikunja#913).
- Publish children (`python -m build`, `twine`, `npm`) get an allowlisted environment, not
  githost's own (vikunja#610).
- `pypi_publish` `dist_dir` must stay inside the repo; `npm_publish` `registry` must be
  credential-free `https://` and `tag` a plain name. `release` and `audit_log_query` no
  longer return exception text (vikunja#1340).
- One URL authority parser for the remote-URL validator, the redactor, `url_host` and the
  npm target (vikunja#1434).
- Allowed roots are matched as written, and a root that is a symlink is refused
  (vikunja#996).
- `git_clone` clones into a temporary sibling and renames it into place, refusing an
  existing destination (vikunja#1228).
- Commit-status `target_url` is scrubbed and bounded (vikunja#1431). Subprocess output is
  scrubbed before it is cut.
- The audit directory is created `0700` (vikunja#1434).

### Changed

- On a GitHub repo under a forge-owned account that is not a fork, `git_commit` uses the
  agent identity only when GitHub says the repo is private. A public repo gets the public
  identity, as does an undetermined answer. The audit log still records the acting agent
  (vikunja#609).
- The HTTP server starts with no FastMCP banner, no update check and no uvicorn INFO lines
  on stderr (vikunja#1437).
- `woodpecker_list_pipelines` `branch`/`ref` filters use `validate_ref`. The
  `woodpecker_restart` docstring and README say it re-runs tag, release, deployment and
  cron pipelines and old commits too (vikunja#1431).
- `ecosystem.config.js` starts the six live agents only; harlock and steward are gone,
  and their ports 8625 and 8627 stay reserved (vikunja#367).
- `build` joins the dev extra (the child-environment tests run a real `python -m build`).

## [0.20.0] — 2026-11-08

Grant model. githost-mcp now says which of its tools are
destructive enough to need a HITL gate, and prints its tool surface for a deploy gate to
check before the service restarts. The tool surface is unchanged: 79 tools.

### Added

- `effects.HITL_TOOLS`: the 14 effect tools a manifest may grant only behind a HITL
  approval (three merges, `git_branch_delete_remote`, `git_push_force_with_lease`, three
  `*_release_delete`, `woodpecker_pipeline_cancel`, `release`, `npm_publish`,
  `pypi_publish`, two `*_repo_create`). The closed-world classification test now also
  checks `HITL_TOOLS` is a subset of `EFFECT_TOOLS` and that every name in it is
  registered. The class is pinned by a test, so changing it is a visible review decision.
- `githost-mcp --list-tools [--json]` prints every tool with `kind` and `hitl`, then exits.
  It does not import the server module, so it needs no env var and writes no log. It
  registers the tools through the same `tools.register_all()` the server now uses.
  host-forge/scripts `grant-lint.py` and `githost-grant-gate.sh` consume the JSON
  (vikunja#947, #1225).
- README: "Grant coverage".

### Security

- `git_push`, `git_tag` and `release` validate the branch, tag and remote names they push
  before anything is pushed, using one shared refname check (`validate_branch_name`,
  new `validate_tag_name`), and push with the ref namespace pinned. `git_push` pushes an
  existing local branch only, never a tag or another ref; `git_tag` and `release` push
  under `refs/tags/` only.
- `effects.UNGATED_EFFECT_TOOLS` is pinned by a test alongside `HITL_TOOLS`. The comment
  on the ungated publish and pipeline paths (`git_tag` push, release create/update, the
  `github_actions` dispatch and cancel methods, `gitlab_pipeline`, the Woodpecker
  triggers) now says they are not reversible in every repo and have no githost-side
  control today. The gating decision is vikunja#1440.

### Changed

- The `githost-mcp` console script now points at `githost_mcp.cli:main`. With no arguments
  it runs the server as before. PM2 runs `python -m githost_mcp.server`, which is
  unchanged.

## [0.19.0] — 2026-11-08

Attribution and telemetry (githost-scoped-2026-11 part 2). An audit entry now records what a
write call changed and which dispatcher run, task and trace it belonged to, and the
`githost.<tool>` span covers the real work. Covers vikunja#1426 except its Loki item
(programme part 6), and closes vikunja#530 by removing the NATS publisher.

### Audit entry: before and after

A `git_push` with the branch left to default, as 0.18.0 wrote it (developer, 2026-11-08):

```json
{"tool": "git_push", "provider": "local", "repo": "/srv/repos/example",
 "params": {"repo_path": "/srv/repos/example", "remote": "origin", "branch": null},
 "result": "ok", "duration_ms": 766}
```

The same call in 0.19.0, through scoped-mcp ≥ 1.20.0 with `forward_identity: true`:

```json
{"tool": "git_push", "provider": "local", "repo": "/srv/repos/example",
 "params": {"repo_path": "/srv/repos/example", "remote": "origin", "branch": null},
 "result": "ok", "duration_ms": 766,
 "run_id": "<uuid>", "task_id": "<uuid>", "session_id": "<scoped-mcp session>", "trace_id": "<32 hex>",
 "effect": {"remote": "origin", "ref": "main", "new_sha": "<40 hex>", "old_sha": "<40 hex>",
            "lease": false, "forced": false, "flags": ["FAST_FORWARD"]}}
```

`run_id`, `task_id`, `session_id` and `trace_id` are on every entry, rejections included, and
`null` when absent. `effect` is on successful write calls only. A real pair from the worktree
probe is in the build report.

### Added

- **`effect` on every write verb**: SHAs, the resolved ref, PR/issue/review/comment/release/
  run/pipeline numbers and counts (README, "What a call changed"). Never a commit message,
  body, file name or URL; strings are scrubbed, then bounded. A field that cannot be
  determined is `null` and listed in `effect_incomplete`; the call still succeeds.
  `gitea_pr_merge` reads the merge sha back from the PR, since the merge endpoint returns no
  body.
- **Closed-world classification** (`effects.py`): every tool is in `EFFECT_TOOLS` or
  `READ_TOOLS`, and a test fails on an unclassified one. Multi-method tools name their write
  methods in `EFFECT_SELECTORS`. A successful write call that records no effect logs
  `effect_not_recorded`; under test it fails the test.
- **Correlation ids**: `X-Forge-Run-Id`, `X-Forge-Task-Id` and `X-Forge-Session-Id`, sent by
  scoped-mcp ≥ 1.20.0, are validated (UUID / `[A-Za-z0-9._:-]{1,128}`) and written to the
  audit entry and the span (`forge.run_id`, `forge.task_id`, `forge.session_id`). An invalid
  header is dropped and named in `correlation_invalid`. **Attribution only**: any holder of the
  bearer token can send any value, and nothing gates on them. Works with or without the
  headers.
- **`trace_id`** on every entry: the OTel trace of the call, so an entry joins to SigNoz even
  without a run id.
- **`audit_log_query`** filters `run_id`, `task_id` and `trace_id` (exact match, validated). It
  still reads the calling agent's own file only.
- **Child spans**: `git.push`/`fetch`/`pull`/`clone`/`commit`/`add`/`checkout`/`worktree`/
  `ls_remote` around git operations; `http.gitea`, `http.woodpecker`, `http.github` per request
  and `http.github`/`http.gitlab` per PyGithub/python-gitlab call. Attributes are method,
  host, status, remote name, API method name and a path template built from a fixed word list
  (`/api/v1/repos/{}/{}/pulls`); no URL, query, token, body or exception message.
- **`CallScopeMiddleware`**: reads the correlation headers once per call and finishes any
  `AuditCtx` a tool left open (`error:unfinished`), so no span leaks. `AuditCtx` is also a
  context manager.

### Changed

- **The `githost.<tool>` span opens when the `AuditCtx` is created** and ends when the entry is
  written. It used to open inside `finish()`, after the work: 23 µs long, starting at the end
  of a 1.49 s push (trace `9113fefe1e69c4185a50818bcdaddc17`). `githost.duration_ms` stays as an
  attribute. A call ending in `error:*` marks the span ERROR. Trace propagation itself was
  already working (FastMCP carries `traceparent`) and is unchanged.
- **stderr carries WARNING and above only**, whatever `LOG_LEVEL` says. PM2's
  `githost-mcp-<agent>-error.log` received every INFO line (764 of 764 on 2026-11-07). The
  file log keeps `LOG_LEVEL`.
- **A second `finish()` on one `AuditCtx` is ignored** with `audit_ctx_finished_twice`: one
  call, one audit entry.
- Audit entries are about 80 bytes longer (the four correlation fields), so the audit file
  reaches `AUDIT_LOG_MAX_BYTES` sooner.

### Removed

- **The Loki push, NATS publisher and Prometheus endpoint.** The async `emit_tool_event()` that
  fed Loki and NATS had no caller, and no scrape job read ports 9620–9628. The OTel metrics
  (`githost.tool.calls`, `.denied`, `.duration`, `githost.release.targets`) already reach
  SigNoz and are unchanged. `METRICS_PORT`, `LOKI_URL`, `LOKI_LABELS`, `NATS_URL` and
  `NATS_SUBJECT_PREFIX` are ignored; a set one logs `config_ignored_removed_backend` once, by
  name. Closes vikunja#530 ("provision a NATS user or drop the emitter": dropped).
- **The `loki`, `prometheus` and `nats` extras.** `observability` keeps its name and is now
  `githost-mcp[otel]`. `prometheus-client` and `nats-py` leave the lock; the denial-counter
  test now asserts against a real OTel counter through an in-memory reader.
- **`metricsPort` / `METRICS_PORT` in `ecosystem.config.js`.** The harlock and steward rows
  stay (part 4 removes them). A process started from the old file keeps `METRICS_PORT` in its
  PM2 env across a plain restart; 0.19.0 ignores it, so this needs no deploy step.

### Fixed (security audit, round 1)

- `git_remote add` no longer reports an error, after creating the remote, for a URL that
  `urlsplit` refuses (an unbalanced `[`). `url_host` is total, which also covers
  `git_clone`. The npm effect's registry host read is deferred the same way.
- `git_show` builds its result before `finish("ok")`, so a failing `commit.stats` read is
  audited as an error rather than ok.
- An `OSError` creating the audit directory no longer escapes `finish()` and leaks the
  tool span.
- The traced httpx clients keep `HTTP(S)_PROXY` / `NO_PROXY`. Passing `transport=` had
  turned env proxies off. The client's own transport and every proxy mount are wrapped
  instead, so proxied requests are traced too, and `verify`/`cert` reach the inner
  transports.
- A followed tag (`push.followTags`) no longer marks the pushed branch `created: true`
  and drops its `old_sha`.
- A failing correlation-header read logs `correlation_header_read_failed` once, instead of
  silently dropping every entry's ids.
- A removed backend variable set to an empty string is still named in the startup warning.

## [0.18.0] — 2026-11-07

CI diagnostics (githost-scoped-2026-11 part 1). An agent can now find out, with githost-mcp
tools alone, why a CI run failed or stalled on Woodpecker, Gitea Actions or GitHub Actions.
Before this, `woodpecker_get_logs` kept the **first** 500 lines of a step, so the failure at
the end was never reached, and `woodpecker_status` returned the wrong pipeline handle.
Closes vikunja#1425; the githost half of vikunja#1389.

### Added

- **`logview.py`: one bounded, scrubbed log reader** for every CI log tool. `tail`/`head`/
  `range` modes, a literal-substring `grep` (never a regex; at most 200 characters, no
  control characters) with `ignore_case` and 0–20 lines of `context`. At most 500 lines
  and about 64 KB per response, with `total_lines`, `returned_from`, `returned_to` and
  `truncated` for paging. Carriage-return progress redraws collapse to the last one. Every
  line goes through `scrub()` (githost-mcp's own tokens and URL userinfo only; other
  credentials in a log pass through), and grep matches on the scrubbed text. Log text and the grep string
  never reach the audit trail or the app log.
- **`woodpecker_restart`** (write): re-runs a pipeline with its original event, so a
  push-only failure reproduces. `woodpecker_trigger` makes a `manual` run. No event or
  deploy-target override is exposed.
- **`woodpecker_pipeline_config`**: the compiled config files a run used, through the reader.
- **`woodpecker_queue_info`**: running and pending queue items (repo id, pipeline number,
  workflow, agent, age; never labels or environment). Needs an admin Woodpecker token.
- **`github_actions` `list_jobs` and `get_job_log`**. `get_job_log` reads one job's
  plain-text log. The redirect to GitHub's signed blob URL is not followed automatically:
  its host must match an allowlist of Actions log hosts, and the second request carries no
  `Authorization` header. The download is capped at 32 MB. httpx's own request log line
  (which reaches the app log and Loki) has the blob URL's signed query replaced.
- **`gitea_commit_status`** and **`github_commit_checks`**: "did CI pass on this SHA".
  Woodpecker reports to Gitea as a commit status. `github_commit_checks` returns check runs
  and, with `annotations=True`, up to 50 annotations from failed runs.

### Changed

- **`woodpecker_status`** returns the per-repo number as `pipeline_id` and the global id as
  `internal_id`. It used to return the global id as `id`, and agents fed that into
  `get_logs`/`cancel` and got 404s. It also adds `event`, `ref`, `commit`, a bounded
  `message`, `errors[]`, `cancel_info`, `steps[]` (state, exit code, error, times, uuid)
  and a `stalled_hint`.
- **`woodpecker_list_pipelines`** sends `perPage` (it sent `limit`, which Woodpecker
  ignores, so `limit=2` returned 50), and sends `status`, `branch`, `event`, `ref`,
  `before` and `after` to the server instead of filtering one page locally. Rows are now
  `pipeline_id` (the number) and `internal_id` instead of `number` and `id`, and carry
  `ref`, `commit` and a bounded `message`.
- **`woodpecker_get_logs`** reads through the reader. With no `step_name` it picks the first
  failed step, else the first running one, else the first, and says which in
  `selected_by` (it always took `clone`). A failed step defaults to `tail`. A step name in
  two workflows needs `workflow` instead of silently taking the first. A step that has not
  started returns its `state` and `lines: null`, not an empty list. The `notice` field is
  gone; `truncated` is always present.
- **`gitea_actions get_job_log`** returns a bounded, scrubbed view (`lines`, or `segments`
  with `grep`) instead of the whole raw log under `log`. New view parameters: `mode`,
  `offset`, `log_limit`, `grep`, `ignore_case`, `context`.
- The `github_actions get_run_logs` docstring no longer says job logs are only a zip.

### Security

- **Path-segment and anchor hardening in the argument validators.** The `owner/repo` check
  used by the Woodpecker, Gitea and GitHub tools now refuses `.` and `..` as a segment (both
  segments go into request paths), and every `^…$` validator is anchored with `\Z`, so a
  trailing newline no longer passes. This covers repo, owner, tag, workflow, ref, remote-name,
  scp-remote and GitLab project checks.
- **CI log bodies are byte-capped before parsing** (32 MiB), and the read stops at the cap:
  Woodpecker log and config responses (refused at or past the cap), and Gitea job logs (cut, and
  flagged `download_cut`).
- **A cut log drops its partial last line.** The cap can fall inside a token, which the
  scrubber can't recognise by halves; `tail` returned exactly that line. Everything after
  the last newline of a cut body is now dropped (GitHub and Gitea job logs).
- **The signed Actions log URL no longer reaches the DEBUG log** when GitHub sends it, as
  a lowercase `https://` Location. httpcore's trace line for the 302 carried the `Location`
  header; its query is now redacted, as the httpx INFO line's already was. A Location with
  an upper- or mixed-case scheme, or `http://`, is not redacted in that trace line
  (DEBUG only; deferred).

### Fixed (review of this release, before merge)

- `grep` matched only the first 2,000 characters of a line (the display cut), so a later
  hit read as `match_count: 0`. It now matches the whole scrubbed line.
- With `context`, `grep` spent the line budget on the context before a hit; each hit is now
  taken first. A `range` grep with no hit returns `returned_to` at the end of the scanned
  range, so paging advances.
- A body that ends exactly on the cap no longer waits for one more chunk.
- Log and config reads from a server that compresses responses (`content-encoding: gzip`)
  failed while rebuilding the response; the body-framing headers are now dropped.
- `github_commit_checks`: an error while reading annotations keeps the status answer and
  sets `annotations_error`; `statuses_truncated` flags a partial first page;
  `annotations_truncated` is also true when check runs past 100 were never inspected.
- `woodpecker_pipeline_cancel` validates `pipeline_id` like the other pipeline tools.

## [0.17.0] — 2026-10-26

Dependencies are locked. No tool or behaviour changes.

### Changed

- **`uv.lock` is committed**, and CI installs from it (`uv sync --frozen`) on Python
  3.11–3.13 with the `observability` extra, so a green run describes the dependency set
  that is deployed. Install from the lock: see README, Installation.
- **Dependency floors raised.** `fastmcp>=3.4.10,<4` (capped below the next major),
  `mcp>=1.30,<2`, `cryptography>=50.0.0`, and new floors on the transitive dependencies
  `python-multipart`, `pyjwt`, `urllib3`, `anyio`, `h11`, `requests`, `idna`, `authlib`,
  `joserfc` and (in the `otel` extra) `opentelemetry-api`. Each floor carries a comment in
  `pyproject.toml` naming what it fixes. `uv.lock` is the control; the floors are a second
  line for an install that re-resolves into an existing venv. They cover the HTTP transport
  (including fastmcp's auth stack) and the GitHub/Gitea client path. The packages off those
  paths that are held only by the lock are listed in `pyproject.toml`.
- **CI audits the lock.** The dependency audit now exports the locked runtime and dev
  sets and audits those with a pinned `pip-audit`. It used to audit a fresh resolve of
  the declared ranges, which is not what is installed. `uv lock --check` fails the build
  when `uv.lock` and `pyproject.toml` disagree.

### Added

- A **`latest`** CI job, gating, that resolves the newest versions the ranges allow and
  runs the suite on them, plus a weekly scheduled run, so a forward-compatibility break
  shows up in CI rather than at the next deploy.
- A **wheel build** job that installs the wheel outside the tree and imports it.

## [0.16.0] — 2026-10-25

Repo bootstrap (agent-build-workflow-2026-09 part 4b). Before this, githost-mcp assumed a
working tree already existed: no tool could create a repo, obtain one, or say whether a
repo was public. Closes #546 and #764. Ted decided the three constraints below on
2026-10-25: clone is owned-only, writer gets no clone, and visibility is required.

### Added

- **`git_clone(provider, owner, repo, depth=None, branch=None)`**. Only repos whose owner
  forge controls: GitHub owners in `forge_owned_owners` (anything else is refused before
  any network or filesystem access, as `denied:not_owned`), and **organizations** on our
  Gitea, confirmed with `GET /orgs/{owner}` (a user namespace is refused as `NotOwned`).
  Forks are deliberately allowed (fork, then clone the fork); cloning an upstream directly
  is an operator step. There is **no `url` and no destination parameter.** The scp-form SSH
  URL is built from the arguments and still passed through `validate_remote_url()`. The
  path follows forge's checkout convention: GitHub → `~/repos/personal/<repo>`, Gitea →
  `~/repos/gitea/<owner>-<repo>` (or `<repo>` if it already starts with `<owner>-`). It is
  validated against the write roots, and an existing path is refused rather than merged
  into. The convention is not one-to-one (`a/foo` and `b/foo` on GitHub share a
  directory), so the refusal says "use that checkout" only when the existing checkout's
  `origin` is this repo, and names the other origin otherwise. A symlink at the
  destination is refused, never followed. Submodules are never cloned. The clone is
  killed after 120 s, and a failed clone removes only the directory this call created.
  An agent whose grant is scoped by `write_globs` (writer) is refused: a clone writes a
  whole tree. An agent whose grant
  carries `write_globs_deny` cannot pass `branch`, and a clone whose tree holds a denied
  path is removed and refused as `denied:write_glob`, the same result `git_add` and
  `git_commit` write. A tracked symlink above any denied area is refused too, at any
  depth (`manifests -> evil/`, or `config -> evil/` under a `config/secrets/*` deny),
  while a file symlink such as `AGENTS.md -> CLAUDE.md` still clones. A Gitea org
  refusal is `denied:not_owned`, like the GitHub one.
- **`github_repo_create(name, visibility, description=None)`** and
  **`gitea_repo_create(owner, name, visibility, description=None)`**. `visibility` is
  `public` or `private`, required, with no default. Repos are created **empty**
  (`auto_init=False`), ready for existing local work to be pushed in. An existing name
  is refused before the create call. The result's `visibility` is read back from the
  provider. A `warning` is added if it differs from the request, or if the read-back
  fails; a failed read-back never turns a successful create into an error. Those two
  cases are audited as `ok:visibility_mismatch` / `ok:visibility_unconfirmed`, with the
  warning as the reason. `description` refuses control characters and Unicode line
  breaks (the HITL notification renders arguments unescaped). GitHub creates under the
  authenticated account. Gitea creates in an **organization only**: forge's token has no
  `write:user` scope, so `owner` must be an org, and a user name is refused with a clear
  message rather than a bare 404. There is no delete verb and no visibility-change verb;
  both stay operator steps. **Manifests must HITL-gate both.**
- **`github_repo_get(repo)`** and **`gitea_repo_get(repo)`**. Read-only metadata, not
  limited to owned repos: `full_name`, `visibility`, `default_branch`, `empty`,
  `archived`, `fork`, `parent`, `delete_branch_on_merge`, `ssh_url`, `html_url`. A repo
  that is absent or invisible to the token returns `{"exists": false}`, not an error.
  GitHub's `delete_branch_on_merge` is only on the single-repo representation, and
  `empty` comes from the commits endpoint's 409, because REST has no `empty` field and
  `size` is recomputed lazily.
- **`reason_class` members `not_owned` and `already_exists`.**
- **`WriteGlobDenied` names at most 20 paths** in its message (`and N more`); the full
  list stays on the exception. A denied clone can otherwise list a whole tree.

### Deploy order

Writer and research (and harlock and the desktop manifests) restrict githost-mcp with a
`tool_denylist`, so every new tool is live for them the moment this version loads. Deny
`git_clone` and both `*_repo_create` tools there, and HITL-gate both create tools for the
allowlist agents, **before** installing 0.16.0. Then restart the allowlist agents' proxies
a second time: they skip allowlist entries for tools the old upstream did not serve.

### Notes

- `git_clone` does not use `Repo.clone_from()`. GitPython runs that clone with
  `as_process=True`, and `kill_after_timeout` only applies when GitPython waits on the
  process itself, so clone_from has no working timeout. GitPython's unsafe-protocol and
  unsafe-option checks are called explicitly instead.
- Owner and repo names refuse `.` and `..`. On Gitea they are interpolated into API
  paths, and httpx resolves dot segments.

## [0.15.0] — 2026-10-24

Scoped from 14 days of measured denials (agent-build-workflow-2026-09 part 4), not from
a wish list: the one gap with repeated hits, the two ticketed gaps with no workaround at
all, and the audit blind spot hiding the largest denial group.

### Added

- **`git_worktree`** *(add/list/remove)*. Scratch worktrees in one sanctioned place:
  `<worktree_root>/<repo>-<name>`, computed rather than caller-supplied, and returned by
  `add`. `worktree_root` is `GITHOST_WORKTREE_ROOT` (default `~/repos/personal/_worktrees`,
  `~` expanded at startup). It is a location, not a grant: each destination is validated
  against the write roots. `remove` never forces, so a dirty worktree is refused. Agents
  had been guessing `/tmp/…`, `~/scratch/…` and `~/worktrees/…`: 15 `PathNotAllowed`
  refusals since 2026-09-27.
- **`git_push_force_with_lease`** (#950). Updates a rebased branch with
  `--force-with-lease=refs/heads/<branch>:<expected_sha>`. `expected_sha` is required and
  must be a full 40-hex sha. `main`, `master` and the remote's default branch are refused
  before any push. The default is asked of the remote first, because `git fetch` never
  updates a stale local `origin/HEAD` after a rename. If the remote cannot be asked, the
  push is refused rather than trusting the local value. A separate tool so it can be
  HITL-gated by name. **Manifests must gate it.**
- **`github_pr_update`** (#925). Edits title/body/base, and `ready_for_review=True` marks a
  draft ready through PyGithub's `mark_ready_for_review()`, so the PR keeps its number
  and review threads. It has no `state` parameter and cannot close a PR.
- **Rejected values in the audit record.** An enum rejection now records
  `params.argument` and `params.rejected_value` (null when absent). The value is scrubbed
  first, then bounded to 64 characters, flagged by `rejected_value_truncated`. The scrub
  removes githost-mcp's own configured tokens and URL userinfo only; an unknown
  credential outside a URL passes through (#913). **Audit
  consumers that parse `params` will see the new keys.** Before this, the largest
  denial group (a wrong `method` on `github_issue_write`/`github_actions`, 34 calls in a
  month) recorded that agents guessed wrong but never what they guessed.
- **`reason_class` members `missing_argument` and `protected_branch`.** An empty enum
  value and "X is required for Y" are now `missing_argument`, distinct from
  `invalid_argument`. The in-body "required" errors used to be bare `ValueError`s,
  counted as `other`. Their audit `result` changes from `error:ValueError` to
  `error:MissingArgument`, and in-body unknown event/action/identity values change to
  `error:InvalidArgument`.
- **Rejection messages name the value and, where it applies, the sibling tool.**
  `github_actions` points read-shaped requests at `github_workflow_list` /
  `github_workflow_status`. Each `*_issue_write` points at its `*_issue_read`.

### Fixed

- **A `~` repo path was refused.** `_validate_path()` resolved without `expanduser()`, so
  `~/repos/x` became `<cwd>/~/repos/x`. Validation now expands and resolves, returns the
  path it checked, and every tool runs on that return value rather than the caller's
  string.
- **`<root>/$VAR` paths opened a different directory from the one validated.** GitPython
  runs `expandvars()` on a repo path by default, so a literal `$VAR` segment passed
  validation inside a root and then opened wherever the variable pointed. Repos are now
  opened with `expand_vars=False`. This was not reachable from forge's deployed brokers,
  whose cwd sits outside their own write roots, but nothing guaranteed that.

- **`scrub()`'s URL-userinfo regex was quadratic.** A long run of scheme characters with
  no `://` took 8.6 s at 128k chars, and the new rejected-value path feeds it caller
  strings directly. It is now linear and output-equivalent.

### Changed

- **`gitpython>=3.2.1`** (was `>=3.1`; the deployed venv held 3.1.50). This clears every
  GitPython advisory pip-audit reports, CVE-2026-114145 included, which has no 3.1.x fix
  (#912).
- **`pygithub>=2.6.0`** (was `>=2.0`). `PullRequest.mark_ready_for_review()`, which
  `github_pr_update` needs, first shipped in 2.6.0.

## [0.14.0] — 2026-09-19

### Added

- **`reason` on every non-ok audit record.** The record carried the exception type and
  not its message (`"result": "error:ValueError"`), so allowlist rejection, bad repo
  format and missing remote were indistinguishable — 242 of the 466 non-ok records on
  forge were `error:ValueError` with nothing to tell them apart. `AuditCtx.finish()` now
  takes the exception itself and records `str(e)`, scrubbed through `security.scrub()` as
  well as the audit module's own token pass. The former strips URL userinfo by shape,
  which is the only thing that catches a PAT a human embedded in a git remote by hand.

  `reason` is an audit-record field and deliberately never a metric label: messages carry
  repo paths and branch names, which is unbounded cardinality.

- **`githost_tool_denied_total{tool, agent_id, reason_class}`**, plus the OTel counter
  `githost.tool.denied`. `reason_class` is drawn from a closed vocabulary in the new
  `errors.py` and is derived from the exception *type*, never from a regex over its
  message — a message regex rots silently, into the wrong bucket. `other` is counted
  rather than dropped: a rising `other` is the signal that agents are hitting a limit the
  vocabulary cannot name yet.

  `security.py`'s bare `ValueError` raises are now typed (`PathNotAllowed`,
  `BranchNameInvalid`, `RemoteNameInvalid`, `InvalidArgument`), as are `git_local`'s
  (`RepoNotFound`, `NoSuchRemote`). All subclass `ValueError`, so existing `except
  ValueError` handlers and `pytest.raises(ValueError)` assertions are unaffected.

- **OTLP export configured on the forge deploy.** `ecosystem.config.js` sets
  `OTEL_EXPORTER_OTLP_ENDPOINT`, `OTEL_EXPORTER_OTLP_PROTOCOL` and a per-agent
  `OTEL_SERVICE_NAME`. The protocol is set explicitly even though `grpc` is already the
  default — an exporter correct only because a variable is unset is how `:4318` ends up
  paired with a gRPC exporter and fails without a word.

### Fixed

- **`githost_tool_calls_total` had never incremented.** `emit_tool_event()` was defined
  and called by nothing, so the counters were declared at startup and never touched.
  `prometheus_client` emits no series for a labelled counter until its first `.inc()`,
  which meant all five live metrics ports answered `200` with 42 lines of
  `process_*`/`python_*` defaults and zero `githost_*` series — indistinguishable from a
  healthy idle server.

  It is now driven from `AuditCtx.finish()`. `emit_tool_event()` is split into a sync core
  (spans, OTel counters, Prometheus — all sync, thread-safe APIs) and an async tail (Loki,
  NATS), because 45 of the 65 tools are sync functions that FastMCP runs on a worker
  thread where there is no running event loop to await into.

- **66 pre-flight guards produced no audit record at all.** `repo`/`project` format
  checks, `_bad_tag`, and the `method`/`merge_style` enum guards all returned before the
  tool built its `AuditCtx`, so an agent that hit one left no record, no metric and no
  trace. They now route through `audit_rejection()`, which reuses each tool's own
  `tool`/`provider`/`repo` expressions so a rejection and a success are comparably shaped.

- **`test_init_prometheus_missing_dep_is_swallowed` asserted its behaviour by relying on
  `prometheus-client` being absent** from the environment rather than simulating it. It
  therefore proved nothing once the package was installed — and bound a real TCP port.
  Absence is now simulated via `sys.modules`. `prometheus-client` moves into the `dev`
  extra, because the denial-counter tests assert on real `Counter` label behaviour and a
  stub cannot show that `reason_class` is bounded.

## [0.13.0] — 2026-08-30

### Added — remote branch deletion, and `force` for squash-merged local branches (vikunja #383, id 402)

githost-mcp had **no way to delete a remote branch at all**, and its local delete refused
squash-merged branches. `repo.delete_head()` defaults to `git branch -d` semantics, which
require the branch be an ancestor of HEAD; a squash merge rewrites the work into one new
commit and leaves the original tip unreachable, so it never is. Squash is the standard
merge method on this fleet, which made the local delete fail for essentially every branch
worth removing after a merge. Both gaps forced a `system-ops` fallback outside the audited
path, losing the HMAC entry that is the whole reason for routing git through this server.

- **`git_branch` takes `force`** (`delete` only; ignored for `list`/`create`). Default
  stays `False` — the caller knows whether the work landed and the tool will not guess.
  The result now carries `deleted_sha`, captured before the delete, since afterwards the
  tip is only reachable from the reflog.
- **`git_branch_delete_remote`** — new tool. Pushes a delete refspec, validates the write
  path, and writes its own audit entry.

**⚠️ This tool ships UNGATED for five of the six agents.** #383's title calls it
"HITL-gated"; that is **not** true as of this release. `developer` and `sysadmin` have no
`tool_allowlist` and no `tool_denylist` on githost-mcp at all, and `research`, `security`
and `writer` have denylists that do not name it. Only `steward` is excluded, and only
incidentally — its allowlist is exact-match and so fails closed. The per-agent grants that
make the gate meaningful are deliberately **out of scope here** and tracked in
**vikunja#526**. Until that lands, this is a destructive capability reachable by
default.

It is a separate tool rather than a `remote=` flag on `git_branch`, and that is a design
constraint rather than a preference: every scoped-mcp enforcement layer keys on the tool
**name** and never on arguments — HITL matches `tool_name` by fnmatch (`hitl.py:166`), the
proxy allow/denylist is exact-string set membership (`mcp_proxy.py:239`), and
`argument_filters` is a single regex over a field list with no conjunction. As a parameter
it would be structurally ungateable: restricting it would mean denying `git_branch`
outright and losing `list` and `create` with it. Do not fold it back in.

#### GitPython cannot report a rejected delete through `PushInfo`

The build plan asked whether GitPython's flag reporting is reliable for delete refspecs.
It is reliable for a **successful** delete (`DELETED`, flag 64, `local_ref` None) and
**absent** for a rejected one. Git's porcelain line for a denied deletion carries control
character `!`, so `PushInfo._from_line` does not take its `flags & DELETED` branch
(`remote.py:230`) and instead calls `Reference.from_path(repo, "")` on the empty source
side, raising `ValueError`. `_get_push_info` swallows that, is left with no parsed lines,
and re-raises the process error (`if not output: raise`). The rejection is therefore only
ever visible as a `GitCommandError`, which the new tool catches explicitly and audits as
`error:PushRejected` rather than letting it fall through to a generic exception.

#### An already-absent ref is no longer reported as a deletion

Git exits 0 and prints `[deleted]` for a branch that never existed. Passing that through
would make a typo'd branch name indistinguishable from a successful cleanup, while the
branch the caller meant survives untouched. The tool queries the remote with `ls-remote`
first and returns `already_absent` instead — carrying neither `deleted` nor `error`,
because nothing was destroyed and nothing went wrong.

### Fixed — `evaluate_push` could call a partially-rejected push a success

Found while implementing the above; affects `git_push`, not only the new tool. GitPython
raises only when it parsed **no** porcelain lines at all; when some lines parsed and git
still exited non-zero, it swallows the exception onto `PushInfoList.error` and returns the
list normally. A push whose rejected ref is a line GitPython cannot parse — a delete
refspec rejection is exactly that — then yields a list holding only the *successful*
entries, every one of them error-free. `evaluate_push` read the per-ref flags alone and
would have reported success. It now honours the list-level error too, scrubbed like every
other remote-supplied string.

This is the same class as vikunja #265 (`git_push` reported success on a rejected push)
and #274 (`git_pull` discarded `FetchInfo` error bits), in a third shape.

### Added — `validate_branch_name`

`git_branch_delete_remote` builds `":refs/heads/" + branch_name`. GitPython passes that as
a single argv element, so this is not a shell-injection boundary — but a refspec is
`src:dst`, so an embedded colon would silently retarget the deletion at a ref the caller
never named, with nothing in the result to show it. Rejects empty names, a leading `-`,
colons, whitespace, control characters, glob/revision metacharacters, `..`, `@{`, and the
trailing forms git itself refuses. Written as a denylist rather than a character allowlist
so legitimate names like `fix/#383` and `release/v1.2.0+build` still work.

### Fixed — README tool count was stale

The headline claimed 63 tools while 65 were registered, even though every per-section
count beneath it was correct: three places record this one fact and only the un-derived
one had drifted. Corrected to 66, and both the headline and the sum of the section counts
are now asserted against the registered tools in `tests/test_server.py`.

## [0.12.0] — 2026-08-25

### Fixed — `woodpecker_get_logs` never returned logs (vikunja #478, id 526)

Every call returned `{"error": "Expecting value: line 1 column 1 (char 0)"}`, on every
pipeline, with or without `step_name`. Three stacked defects, two beyond what #478 diagnosed:

- **Steps request hit a nonexistent route.** `/repos/{id}/pipelines/{n}/steps` matches no
  Woodpecker API path; the SPA fallback served the frontend `index.html` with a **200**. Steps
  are nested under the pipeline-detail response instead, as `workflows[].children[]` — the same
  endpoint `woodpecker_status` already calls successfully. This defect predates the log-decode
  bug in the call chain and was not caught by the build plan, which had verified only the
  downstream log URL live.
- **Log request hit a nonexistent route.** `/repos/{id}/pipelines/{n}/{step}/logs` — same
  SPA-fallback failure mode. Corrected to `/repos/{id}/logs/{n}/{step}`.
- **Log entries were decoded with the wrong field.** Woodpecker 3.x returns each line as
  base64 in `data`; the code read `out`, the Woodpecker 1.x field name, and silently fell back
  to dumping the raw dict as a "line" when the key was absent. A `data` value of `null` is a
  real blank output line (149 of 2219 entries on one verified step) and decodes to `""`; a
  missing `data` key is now a hard error instead of silent garbage.

`_check_response` now rejects any non-`4xx` response whose `content-type` isn't JSON, naming
the received type and the requested URL — a 200 serving HTML means the route didn't match, and
now says so instead of surfacing as an opaque `JSONDecodeError` at the `.json()` call.

Verified against a live pipeline (`host-forge/scripts` #55, step `python`, 2219 real log
entries) post-fix: correct step resolution, correct decode, 500-line truncation, and a clean
"not found" error for a bad `step_name` — no decode errors.

### Docs

Corrected the `ecosystem.config.js` header comment: `GITHOST_MCP_AUTH_TOKEN` is fleet-wide via
`~/.secrets/forge.env`, not per-agent — `buildApp()` applies the shared value after the
per-agent file, silently overwriting anything set there. No behavior change; tracked fix for
making it actually per-agent is vikunja #408.

## [0.11.0] — 2026-08-11

Two builds land in this release. The upstream-contribution work below is new; the
workspace-policy Phase 1/Phase 3 entries after it had been sitting in `[Unreleased]` since
2026-08-08 and ship here rather than waiting for a release of their own.

### Added — `git_remote` (vikunja #189, id 200)

`git_remote(repo_path, action, name, url)` with `action` in `list | add | remove`. `list`
validates against the read allowlist, `add`/`remove` against the write allowlist — a
remote-management tool that skipped the allowlist would be a hole in the boundary this server
exists to enforce.

Remote URLs that embed credentials are **refused, not redacted**. `redact_url_credentials()`
exists for text on its way out to a caller; a remote URL is on its way into `.git/config`,
where a token outlives the call that supplied it and is reused by every later fetch and push —
redacting there would silently store a broken remote instead. Any userinfo is refused over
`http(s)`, where `https://<token>@host/…` is how a PAT is normally embedded; `ssh://` and
scp-style remotes keep their bare `git@` login, which is a username rather than a secret, but
are refused if they carry a password.

Only `http(s)://`, `ssh://`, `git://` and scp-style `user@host:path` are accepted. `ext::` and
`fd::` remote helpers are shaped exactly like `host:path` and are executed by git as shell
commands on the next fetch, so a tool that exists to be the audited write path must not be a
way to plant one. Names and URLs beginning with `-` are refused so git cannot parse them as
options. URLs returned by `list` have any pre-existing userinfo redacted, so a remote added
out-of-band cannot leak a token back out through this tool.

### Added — `github_fork` (vikunja #189, id 200)

`github_fork(owner, repo, org=None)` wraps `POST /repos/{owner}/{repo}/forks` through the
existing PyGithub client — not `gh`, which is unauthenticated on forge — and returns the
fork's `clone_url` so it can be handed straight to `git_remote(action="add")`. GitHub's fork
endpoint is idempotent and asynchronous: it returns an existing fork rather than an error, and
the repository can take a few seconds to become clonable.

### Changed — `git_commit` selects a public identity for third-party repos (vikunja #310, id 321)

`git_commit` wrote `<agent>-agent <agent@forge>` and an `agent-id:` trailer into every commit,
including commits destined for third-party public repos, where that names forge's internal
agents in permanent public git history. Fork commit `e17739f7` in `TadMSTR/claudecodeui`
carries it. It was caught last time only because someone remembered to run `git show`.

Identity is now resolved from the repo's remotes rather than from a flag the caller must
remember, since forgetting the flag is how the contamination happened. The rule is **public
unless every remote is forge-controlled**, not the owner of `origin`: which remote is `origin`
is an artifact of how the clone was made, so an origin-only rule answers the same situation
two different ways, and it reads a fork living under a forge-controlled account as internal
while its commits go to a third-party PR.

Because a project of ours and our fork of someone else's are byte-identical from the remotes
alone, a repo that resolves as forge-controlled *and* is a GitHub repo under a forge-owned
account has its fork status checked against GitHub, cached per repo in `.git/config` under
`githost-mcp.upstream-provenance`. Repos on the `GITEA_URL` host, and repos already resolved
third-party, never trigger a lookup. An undetermined lookup resolves to the public identity
and is not cached.

An unparseable remote URL is refused rather than guessed at, and a resolved public identity
that still looks like an agent identity (`*@forge`, `*-agent`) is refused too. New
`GIT_PUBLIC_NAME`, `GIT_PUBLIC_EMAIL` and `FORGE_OWNED_OWNERS` settings, all optional — the
public identity falls back to the repo's own git config.

**The audit trail is unchanged.** `write_audit_entry` reads the process-wide agent ID and never
consults identity resolution, so both modes record the real acting agent. Public-identity mode
changes what external maintainers see, not what forge can hold an agent to.

`git_commit(identity=...)` overrides the detection: `auto` (default), `agent`, or `public`.

### Security — unsigned audit entries no longer report as verified (vikunja #301, id 312)

`verify_entry_hmac()` returned `True` when no signing key was configured, so `audit_log_query`
reported `tamper_detected: false` for entries carrying no `hmac` at all — a false assurance
rather than a missing one. An operator auditing an agent that had never had a key was told the
record was intact when nothing had ever been checked.

`verify_entry_integrity()` replaces the bool with four states: `verified`, `tampered`,
`unsigned`, `unverifiable`. The absence of an `hmac` is treated as a property of the entry, so
entries written during an unsigned window stay identifiable as such after a key is added.
`audit_log_query` returns `integrity` per entry plus `integrity_summary` and
`signing_key_configured`; `tamper_detected` is retained for older callers and is now `null` —
never `false` — wherever integrity could not be established. Startup logs an
`audit_signing_key_unset` warning naming the agent.

`verify_entry_hmac()` now returns `False` for unsigned and unverifiable entries where it
previously returned `True`. Callers needing to distinguish "failed verification" from "nothing
to verify" must use `verify_entry_integrity()`.

The server still starts without a key: refusing would take an agent offline for a missing
secret, which is a deployment policy choice and deliberately not made here.

**Expect a visible change on deploy.** Any agent without an `AUDIT_SIGNING_KEY` will have its
entire audit history report as `unsigned`. That is correct and is the point of the change.

### Security — `validate_write_globs()` normalizes paths before matching (workspace-policy Phase 3 audit, MEDIUM)

Audit finding: `validate_write_globs()` matched the raw, caller-supplied path string against
each glob pattern. `fnmatch` has no path-segment awareness, so a traversal-shaped path like
`docs/../src/exploit.py` textually matched the `docs/**` allow glob while resolving, once
handed to the real `git add`, to a location outside the intended scope entirely. `git_add()`
reported false success and logged a misleading `"ok"` audit-trail entry for it. No live bypass
existed — `git_commit()` independently re-validates the actual git-normalized staged set and
correctly denied the resulting commit — but `git_add()`'s own check was unreliable in
isolation, which matters once `system-ops` is locked down and `git_add`/`git_commit` become
the only write path. Paths are now normalized with `os.path.normpath()` before matching, and
any path whose normalized form is absolute or still starts with `..` is denied outright,
independent of glob match.

### Added — writer glob scope enforcement in `git_add`/`git_commit` (workspace-policy Phase 3, vikunja #349)

`validate_write_globs()` (`security.py`) enforces `Config.write_globs`/`write_globs_deny`
against the paths passed to `git_add` and against the full staged set at `git_commit` time —
not just the paths a prior `git_add` call itself validated, since `git_commit` commits
whatever is staged regardless of what staged it. The deny list is evaluated after the allow
list and wins, so an allow pattern like `**/*.md` can never override a deny entry such as
`**/AGENT_WORKSPACE.md`. An agent with no `write_globs`/`write_globs_deny` configured (e.g.
sysadmin, developer) is unrestricted within its `allowed_write_roots`, matching prior
behaviour — this only narrows an agent whose grant already carries a glob scope (writer).

Patterns are plain `fnmatch` globs, not path-aware doublestar globs: `**/*.md` requires a
literal `/` before the filename and will not match a bare top-level `README.md` — the
workspace policy accounts for this with separate `README*`/`CHANGELOG*` entries for
root-level files. Rejections raise `WriteGlobDenied`, a distinct exception type so `git_add`/
`git_commit` can write a `denied:write_glob` audit-trail result instead of the generic
`error:ValueError` other failures get.

**Reordered ahead of Phase 2 (sysadmin) — see plan.md.** This phase was originally specified
to land after the central policy file is deployed; that ordering would have left writer
locked out of all githost-mcp writes for the gap between Phase 2 landing and this phase
merging, because Phase 1's `_GLOB_ENFORCEMENT_IMPLEMENTED` guard fails closed whenever a
grant carries `write_globs` but no enforcement exists yet. This build has no live effect
until Phase 2 deploys `/etc/forge/workspace-policy.yml` — `write_globs` is populated only by
the policy loader, which is unreachable while the file is absent.

### Security — `_GLOB_ENFORCEMENT_IMPLEMENTED` flipped to `True`

Now that `validate_write_globs()` is wired into `git_add`/`git_commit`, the fail-closed guard
added in Phase 1 (`security.py`, MEDIUM finding) is no longer needed to prevent a glob-scoped
grant from silently becoming unrestricted — enforcement now exists. The flag stays in the
code as a fail-closed backstop: if it is ever flipped back to `False` without also removing
enforcement, glob-scoped agents are denied rather than silently widened. A test
(`test_glob_enforcement_flag_is_true`) asserts the flag stays `True`.

### Added — read/write allowlist split + workspace-policy.yml loader (workspace-policy Phase 1, vikunja #349)

`Config` now has separate `allowed_read_roots` and `allowed_write_roots`, and
`validate_read_path`/`validate_write_path` check the matching list instead of both running
identical logic against one shared list. `allowed_repo_roots` remains as a deprecated alias of
`allowed_write_roots` for any caller not yet migrated.

Resolution order is now `ALLOWED_REPO_ROOTS` env (applies to both lists — unchanged as the
break-glass override) → `/etc/forge/workspace-policy.yml` (new; path overridable via
`WORKSPACE_POLICY_PATH`) → agent manifest `workspace_access` (unchanged, now the third
fallback rather than the second) → empty, fail closed. This build ships with the policy file
**absent** in production — sysadmin deploys it in a follow-on phase — so today's live
behaviour is unchanged: with no policy file, resolution falls straight through to the manifest,
exactly as before this release.

### Security — write denied when a grant carries write_globs but enforcement isn't implemented yet

Audit finding (MEDIUM, `githost-workspace-policy-2026-08`): `_load_policy` loads
`write_globs`/`write_globs_deny` into `Config`, but glob enforcement itself is Phase 3, not yet
built. Without a guard, an agent granted a glob-scoped write (e.g. writer, meant to be limited
to `docs/**`) would silently get **unrestricted** write across its full `allowed_write_roots`
instead — the glob loaded but never checked. `validate_write_path` now fails closed whenever
`write_globs`/`write_globs_deny` is non-empty for the resolved config and
`_GLOB_ENFORCEMENT_IMPLEMENTED` (`security.py`) is `False`. Phase 3 flips that flag when it adds
enforcement. No live effect today — the policy file isn't deployed yet.

### Changed — policy load failure now logs at error level with a distinct event name

Audit finding (LOW, `githost-workspace-policy-2026-08`): `_load_policy` is only called after
its caller confirms the policy file exists, so every failure inside it (unreadable, corrupt
YAML, not a mapping) means "exists but broken", not "absent" — yet it silently falls through
to the broader, un-globbed manifest allowlist exactly like an absent file would. That was
logged at `log.warning` under the same event name (`policy_load_failed`) either way. It now
logs `policy_load_failed_present` at `log.error`, so this failure mode is distinguishable and
loud enough to alert on once this agent's Loki forwarding is enabled — it is not today (see
Known Risks in the audit request). The underlying TOCTOU between `os.path.exists()` and
`open()`, and the case for atomic policy-file writes, is Phase 2's responsibility (sysadmin) —
tracked separately, not fixed here.

### Changed — `access: readonly` in an agent manifest now grants read (behaviour change, not a bugfix)

Previously, `_load_manifest_roots` admitted an entry to the single shared allowlist only when
`access: readwrite`; any other value — including `readonly` — was dropped entirely, so
`access: readonly` granted **no githost-mcp access at all**, not even read. This was documented
and deferred (see the removed docstring at old `config.py:86-90`) and was the root cause behind
repeated per-agent read-grant gaps (vikunja #203/#332/#308).

With the read/write split, `access: readonly` now populates `allowed_read_roots` (still not
`allowed_write_roots`). **This changes what an existing `access: readonly` entry in a deployed
manifest means** — any agent manifest already carrying a `git_backed: true`, `access: readonly`
entry gains read access to that path, which it did not have before. One `access: readonly`
entry exists on forge today (`sysadmin-agent.yml`, `/mnt/atlas/`), but it is not `git_backed:
true` and so remains excluded by that separate, unchanged gate — no live entry is affected by
this deploy. Still a semantics change to a manifest key already in the schema, not merely a fix
to unreleased code, and the next `git_backed: true` + `access: readonly` entry added to any
manifest will grant read the moment this ships, with no code change required.

## [0.10.0] — 2026-08-01

### Fixed — reliability batch 2: unchecked pushes, empty-result crash, audit log rotation (vikunja id 311)

Second batch of the defect class v0.9.0 started and did not finish: **a tool reports success,
or drops the information needed to diagnose failure.**

**Tag pushes were never checked (highest severity).** `git_tag(push=True)` discarded the
`PushInfo` and set `"pushed": True` unconditionally. Worse, `release()` did the same and then
proceeded through every provider step, creating GitHub/Gitea/GitLab releases pointing at a tag
the remote may never have received. Both now decode the push result and fail loudly; `release()`
aborts into `_rollback` before any provider step runs. Two further defects surfaced while
testing that rollback: the local tag was only marked for rollback *after* the push returned
(so a create-succeeds/push-raises path orphaned it), and `_rollback` deleted the **remote** tag
whenever the local one existed — so a rejected push followed by a rollback destroyed a
pre-existing remote tag the release never pushed. Local and remote tag creation are now tracked
separately.

**`github_pr_list` crashed on zero results** (vikunja #178, id 189), returning
`{"error": "list index out of range"}` and making "no open PRs" indistinguishable from a real
API failure. Root cause is PyGithub's `PaginatedList._Slice.__iter__`, so it hit
`github_workflow_list` and `github_issue_read` too — wider than filed. Fixed with
`itertools.islice`. Gitea and GitLab were verified unaffected.

**The audit JSONL never rotated.** `audit_log_max_bytes` / `audit_log_backup_count` were
consumed by the *application* log's handler instead — named for a file they did not govern.
The audit log now rotates as those settings promise, under a lock (the HTTP transport writes
from a threadpool), and `audit_log_query` streams the file in reverse rather than pulling it
entirely into memory, searching rotated backups as well as the live file.

Also: `git_pull` decodes `FetchInfo` flags and surfaces `note` instead of returning a
stringified bitmask; Woodpecker API errors carry a bounded, scrubbed response body;
`git_branch(create)` reports the unchanged `active_branch` and `git_push` reports `pushed_sha`;
the Gitea rollback branch actually deletes the release now that a delete client exists.

#### Result-shape changes

Additive except where noted — no key was removed from a success path.

| Tool | Change |
|---|---|
| `git_tag(push=True)` | success gains `flags`; **failure now returns `error` with no `pushed` key**, plus `local_tag_created` so the caller knows to clean up |
| `git_push` | gains `pushed_sha` (full sha of the pushed ref — compare against local HEAD) |
| `git_pull` | `flags` are now decoded names, not a stringified bitmask; gains `note`; **failure returns `error` with no success-shaped key** |
| `git_branch(action="create")` | gains `active_branch`. `create` still does not check out — it is `git branch`, not `git checkout -b` |
| `release` | tag-push failure returns `error` + `rolled_back` instead of proceeding |
| `audit_log_query` | gains `sources_searched` |

#### New configuration

`LOG_MAX_BYTES` / `LOG_BACKUP_COUNT` split the application log's rotation from the audit log's.
Both default to the `AUDIT_LOG_*` values, so **no deployed env file needs to change.**

#### Operational note

Existing audit files are untouched — rotation applies going forward. Retention is now bounded
where it previously was not: at the deployed defaults (10 MB × 5) that is roughly 11 years at
the observed ~15 KB/day/agent, so it is a ceiling rather than a practical retention limit.

Five tickets closed by this batch (ids 285, 288, 189, 300, 290) plus seven findings with no
prior ticket. Four further tickets (ids 36, 38, 41, 43) were verified already fixed and closed
without work.

#### Security audit

Audited 2026-08-01 — no Critical, one High, one Low, three Info.

The **Low was fixed before merge**: `_rotate_if_needed` suppressed `OSError` at each rename
with no log line, making two failure modes invisible — an inconsistent backup chain, and (the
one that matters) a failed final rename leaving the live file to grow past
`audit_log_max_bytes` indefinitely while every subsequent write re-failed identically. Rotation
failures now log, with the persistent case at `error` rather than `warning`. Failures are still
tolerated, so a rotation problem never costs an audit entry.

The **High is not in this release** — it is a live deployment gap rather than a code defect:
the `writer` agent's audit trail is unsigned, because `~/.secrets/githost-mcp-writer.env` lacks
the `AUDIT_SIGNING_KEY` its five siblings all carry. `verify_entry_hmac` returns `True` when no
key is configured, so `audit_log_query` reports `tamper_detected: false` for entries that were
never signed — tamper detection failing open. Tracked as vikunja#301; fix is a
one-line env addition plus a restart, owned by sysadmin.

Confirmed and not overruled: the Phase 4 Woodpecker error widening (`gitea_client.py` was
already the precedent, not the exception). Retention bounding was accepted at the defaults.

### Security — the manifest allowlist is read from a deployed copy, not a git working tree (vikunja #271, id 282)

**Deployment change only — no Python source change.** It was deliberately left untagged at the
time, since the installed package was then byte-identical to 0.9.0; it ships under 0.10.0
because that is the first release cut after it landed. It still needs saying, because it
changes where githost-mcp reads its security configuration from, and a deployment that misses
the new step behaves differently from one that does not.

When `ALLOWED_REPO_ROOTS` is unset, `_resolve_allowed_roots()` falls back to the agent
manifest. `config.py`'s default for that path is `~/.claude/manifests/<agent>-agent.yml`,
which on forge is a symlink into the `host-forge-scripts` git working tree — a tree five
agents hold `readwrite`, `git_backed` access to at the repo root. The effective allowlist was
therefore a function of whichever branch happened to be checked out: a routine `git checkout`
silently re-authorized five agents on their next restart, and any of the five could widen its
own or another agent's allowlist with an uncommitted edit no PR ever saw.

`ecosystem.config.js` now sets `AGENT_MANIFEST_PATH=/etc/forge/manifests/<agent>-agent.yml`
for every agent, pointing at a root-owned `0644` copy published from `origin/main` by
`host-forge-scripts/scripts/agent-manifests-deploy.sh`. The parent directory matters as much
as the file mode — directory write permission governs `rename` and `unlink` regardless of who
owns the file — so the target lives under `/etc` (root-owned) rather than `/opt/appdata`
(`ted`-owned).

No loader change was required: `config.py` already read `AGENT_MANIFEST_PATH` and already
overrode the default. Two regression tests were added because that guarantee rests on a single
`or` short-circuit at `config.py:157`, and the plausible refactor — treating the default as a
fallback when the explicit path is unreadable — would undo the decoupling with no visible
symptom, since the allowlist would still be populated, just from the agent-writable file again.

**Deployers must create and populate `/etc/forge/manifests` before unsetting
`ALLOWED_REPO_ROOTS` for any agent.** If the file is absent the allowlist resolves empty
(fail-closed) rather than falling back, so the agent loses all repo access.

## [0.9.0] — 2026-07-27

### Security — credential scrubbing applied to every caller-facing error return (SC-14, vikunja #36 / id 44)

Audit finding (MEDIUM) on this batch: `git_push`'s new failure return surfaced
`PushInfo.summary`, which is the remote's raw text. If a git remote carried a credential
(`https://user:token@host`), it reached the calling agent verbatim. Neither existing scrub
layer covered it — `audit.py`'s structlog `_credential_filter` and `write_audit_entry`
both operate on log/audit-JSONL output, not on a tool's return dict.

This was the **third** audit to catch this gap class, crossing the recurrence-3 threshold
into a `security-baseline` universal check, so it is closed module-wide here rather than
deferred a fourth time.

**New `security.scrub()`** = `redact_url_credentials(mask_credentials(text))`.

`mask_credentials()` alone was insufficient: it only replaces githost-mcp's *own
configured* token values, so a PAT a human embedded in a remote by hand survived it
entirely. `redact_url_credentials()` strips the userinfo component from any
scheme-qualified URL by shape. scp-style remotes (`git@github.com:owner/repo.git`) have no
scheme and stay readable — that is the form every forge remote actually uses.

Applied to all 27 caller-facing sites: `git_local.py` (12), `release.py` (5),
`woodpecker.py` (5), `registry.py` (2), `gitea.py`/`github.py`/`gitlab.py` (1 each —
upgraded from `mask_credentials` to `scrub`). `release.py`'s four `log.warning(stderr=...)`
sites, which pass twine/npm output through, are scrubbed too. No
`return {"error": str(e)}` remains anywhere in the package.

The end-to-end regression test was proven red before the fix: without the scrub, a
credential in the remote's rejection text reaches both the tool's return value **and** the
warning log — the latter confirming that the structlog filter does not catch an
unconfigured token.

### Fixed — `git_push` reported success on a rejected push (vikunja #265, id 276)

`tools/git_local.py` stringified `PushInfo.flags` (`[str(p.flags) for p in push_info]`)
and returned `{"pushed": <branch>}` unconditionally. Nothing tested the error bits, so a
non-fast-forward rejection came back as `{"pushed": "main", "flags": ["1032"]}` — where
`1032` is `ERROR (1024) | REJECTED (8)`. sysadmin only caught a live instance by
independently running `git rev-list --count @{u}..HEAD`.

**Blast radius: any past build report asserting a push landed is unverified.** This is a
correctness problem in the audit trail, not a cosmetic one.

Now:

- `PushInfo.flags` is checked against `ERROR | REJECTED | REMOTE_REJECTED | REMOTE_FAILURE`.
  Any bit set returns `{"error": ...}` — matching the module's existing failure idiom — and
  the result carries **no** `pushed` key. A result holding both would be the same bug in a
  new shape.
- Flags are decoded to names (`["REJECTED", "ERROR"]`) rather than an opaque integer, so a
  failure is diagnosable from the audit log without a bitmask lookup.
- `PushInfo.summary` — the human-readable reason, previously discarded — is surfaced in
  both `error` and `summary`.
- An empty `push_info` (remote acknowledged no ref updates) is treated as a failure.
- Upstream is set when missing, and reported as `upstream_set`. Without it a genuine
  success left the caller unable to verify: `git rev-list @{u}..HEAD` *errors* rather than
  confirming when there is no tracking branch.

Tested against a real local bare remote — asserting both that a rejection reports failure
and that a genuine push still reports success, since a filter that failed everything would
pass a one-sided test.

### Fixed — `woodpecker_trigger` returned HTTP 400 (vikunja #269, id 280)

`tools/woodpecker.py` sent `branch` as a **query parameter**; Woodpecker 3.x requires a
JSON body. The POST returned HTTP 400 with an empty body, so the tool never worked and
pipelines had to be triggered by hand.

`branch` is now sent as `json={"branch": ...}`, and omitted entirely when unset so the
repo default applies server-side rather than sending `null`. The existing unit test
asserted `request.url.params["branch"]` and had locked the wrong form in; it now asserts
the request body, the absence of the query param, and the content type.

Verified live against Woodpecker 3.x on `127.0.0.1:8100`: HTTP 200, pipeline created,
pipeline ran to `success`.

### Fixed — `woodpecker_trigger` returned an unusable pipeline handle

Found while live-verifying the above, per the plan's "check sibling calls" step.
`woodpecker_trigger` returned the pipeline's **global `id`**, but `woodpecker_status`,
`woodpecker_get_logs` and `woodpecker_pipeline_cancel` all interpolate their
`pipeline_id` argument into a path segment that Woodpecker resolves as the **per-repo
`number`**. `GET /repos/2/pipelines/26` 404s where `.../18` succeeds — so chaining
`trigger` into `status` never worked. The confusion was visible in the code: one docstring
already read "Pipeline ID or number from woodpecker_trigger".

`trigger` now returns the `number` as `pipeline_id` (the chainable handle) and keeps the
global id as `internal_id`. Sibling docstrings say "Pipeline number" explicitly. No
back-compat concern: `trigger` returned HTTP 400 for its entire life, so nothing can have
depended on its output.

### Fixed — Prometheus metrics endpoint bound `0.0.0.0` (vikunja #272, id 283)

`observability.py` called `start_http_server(config.metrics_port)` with no `addr=`.
`prometheus_client` defaults to `0.0.0.0`, making the endpoint LAN-reachable while every
other githost-mcp listener is loopback-only by design.

The 2026-07-16 stopgap was to leave `METRICS_PORT` unset fleet-wide, which left
githost-mcp with **no metrics for 11 days** — the exact capability the HTTP/PM2 migration
existed to enable.

`addr` is now `127.0.0.1`, hardcoded via `observability.METRICS_BIND_ADDR` rather than
made configurable — no deployment wants otherwise, and an env knob is how this regresses.
`ecosystem.config.js` re-enables `METRICS_PORT` from the per-agent `metricsPort` values
already declared in its `AGENTS` map (9620-9625, mirroring the 8620-8625 HTTP block).

Acceptance is `ss -tlnp` showing `127.0.0.1`, not a successful `curl` to localhost — that
confusion is how the `0.0.0.0` bind shipped in the first place.

## [0.8.0] — 2026-07-27

### Fixed — manifest-fallback allowlist ignored `access:` (M-2, vikunja#47)

`config.py:_load_manifest_roots()` selected `workspace_access` entries on
`git_backed: true` alone and never read the `access:` field, so a `readonly` entry
would have granted **full write**. Recorded as accepted risk M-2 in
`host-forge/security/accepted-risks.md` and dormant only because every agent still
has an explicit `ALLOWED_REPO_ROOTS` env var set, which takes precedence.

An entry is now included only when it is `git_backed: true` **and**
`access: readwrite`. Any other value — including a missing `access:` key, or a
near-miss like `read-only`, `rw`, or `READWRITE` — is treated as not readwrite and
fails closed, consistent with the rest of the module.

**Behavioural change, hence the minor bump:** an agent relying on the manifest
fallback with entries that lack `access: readwrite` will see a narrower allowlist
than under 0.7.0. No production agent is affected today (all six are on the env
path), but reconcile manifests before removing any `ALLOWED_REPO_ROOTS`.

`readonly` means **no githost-mcp access at all**, not read-only access:
`allowed_repo_roots` is a single list consulted by both `validate_read_path()` and
`validate_write_path()`. Splitting it into separate read and write allowlists is a
larger change that needs its own security review, and is deliberately not done here.

Skipped entries emit a `manifest_allowlist_entry_skipped` warning (path, entry path,
access value, reason) so a narrowed allowlist is diagnosable rather than mysterious.

Tests cover all four `access:`/`git_backed:` combinations, near-miss `access:` values,
mixed manifests, and — the case M-2 describes — that a `readonly` + `git_backed: true`
root is rejected by `validate_write_path()` and `validate_read_path()` both when it is
the only entry and when other readwrite roots are present.

## [0.7.0] — 2026-07-21

### Added — Tier 1 parity (GHOST-12, vikunja#40)

Closes the four Tier-1 capability gaps vs the official single-provider MCP servers via
consolidated **method-dispatch** tools (one tool + a `method` argument, per-operation
audit). Tool count 45 → 63; ~40 new operations. No existing tool was renamed.

- **PR/MR review + diff:**
  - `github_pr_review` — `get_diff` (raw unified diff via the diff media type),
    `get_files`, `get_reviews`, `submit_review` (APPROVE/REQUEST_CHANGES/COMMENT),
    `dismiss_review`. Unblocks the CodeRabbit `/pr-review` pipeline.
  - `gitea_pr_review` — `get_diff`, `get_files`, `submit_review` (APPROVE → Gitea
    APPROVED), `dismiss_review`.
  - `gitlab_mr_review` — `get_diffs`, `get_changed_files`, `approve`, `unapprove`,
    `get_approval_state`.
- **CI control:**
  - `github_actions` — `run_workflow`, `rerun_workflow`, `rerun_failed_jobs`,
    `cancel_run`, `get_run_logs` (job breakdown; GitHub raw logs are a zip archive).
  - `gitea_actions` — `list_runs`, `get_run`, `list_jobs`, `get_job_log`,
    `dispatch_workflow`, `rerun_run`, `rerun_failed_jobs`. Gitea 1.26 exposes no
    cancel-run API (only rerun/delete), so cancel is intentionally not offered.
  - `gitlab_pipeline` — `list`, `get`, `create`, `retry`, `cancel`, `get_job_log`.
  - Read-only workflow listing/status stays in `github_workflow_list`/
    `github_workflow_status`. CI secrets/variables endpoints deliberately excluded (risk).
- **Release CRUD completion:** `github_release_update`/`github_release_delete`,
  `gitea_release_update`/`gitea_release_delete`, `gitlab_release_update`/
  `gitlab_release_delete` (previously create/get/list only). update tools are partial —
  omitted fields keep current values.
- **Issues:** `{github,gitea,gitlab}_issue_read` (`get`/`list`/`comments`) and
  `{github,gitea,gitlab}_issue_write` (`create`/`update`/`add_comment`/`close`/`reopen`).
  Discrete label add/remove methods omitted — label identifiers diverge per provider
  (GitHub/GitLab names vs Gitea numeric IDs); labels are settable at create time only.
  Milestones, time-tracking, and issue-links stay out of scope (Tier 3).

### HITL gating required (companion scoped-mcp manifest change — NOT automatic)

The following (tool, method) pairs are state-changing and must be gated at the method
level in the per-agent scoped-mcp manifests, same treatment as `*_pr_merge` in v0.5.0.
Method-level gating is tracked by the companion plan
`scoped-mcp-hitl-method-aware-gating-2026-07`; until it lands, gate the whole tool.

| Tool | Destructive methods |
|------|---------------------|
| `github_pr_review` / `gitea_pr_review` | `submit_review` (event=APPROVE or REQUEST_CHANGES), `dismiss_review` |
| `gitlab_mr_review` | `approve`, `unapprove` |
| `github_actions` | `run_workflow`, `rerun_workflow`, `rerun_failed_jobs`, `cancel_run` |
| `gitea_actions` | `dispatch_workflow`, `rerun_run`, `rerun_failed_jobs` |
| `gitlab_pipeline` | `create`, `retry`, `cancel` |
| `github_release_delete` / `gitea_release_delete` / `gitlab_release_delete` | (whole tool) |
| `github_issue_write` / `gitea_issue_write` / `gitlab_issue_write` | `close` (and `create`/`update`/`add_comment` at operator discretion) |

### Security

- Audit `githost-mcp-tier1-parity-2026-07` (1 Medium, 1 Low, 3 Info; full report:
  `host-forge/build-reports/githost-mcp-tier1-parity-2026-07/audit.md`). Both findings
  remediated before merge:
  - **Medium (SC-14 / GHOST-8):** `gitea.py` now routes every exception return through a
    `mask_credentials` `_err()` helper, matching `github.py`/`gitlab.py`. Closes the
    long-open GHOST-8 for all Gitea tools (the audit log was already scrubbed
    independently; this covers the direct tool-return value). Restores the build plan's
    credential-isolation invariant across all three providers.
  - **Low:** added the missing unsafe-tag rejection test for `gitea_release_update`.
- Pre-audit baseline also fixed IV-01 (unvalidated `tag`/`workflow` interpolated into raw
  Gitea httpx paths — now guarded by `_bad_tag`/`_WORKFLOW_RE`).

### Fixed

- `__init__.py` `__version__` was stuck at `0.5.0` while `pyproject.toml` had moved to
  `0.6.0`; both now agree at `0.7.0`.

### Notes

- No Woodpecker work — githost already exceeds the only real Woodpecker MCP (6 read-only
  tools) with its existing trigger + cancel.
- No new required env vars. Existing per-provider tokens must carry the added scopes:
  `GITHUB_TOKEN` (repo + workflow), `GITEA_TOKEN` (write:repository, write:issue),
  `GITLAB_TOKEN` (api).
- GitLab tools are unit-tested with mocks but not live-smoke-tested (forge runs no GitLab).

## [0.6.0] — 2026-07-16

### Added
- Env-selectable transport: `TRANSPORT=stdio|http` (default `stdio`, unchanged behavior). `http`
  mode runs `mcp.run(transport="http", host=HTTP_HOST, port=HTTP_PORT)` as a long-lived process —
  fixes Prometheus/OTEL/Loki/NATS observability, which rarely survived the per-turn stdio recycle
  scoped-mcp does today — and lets githost-mcp restart independently of scoped-mcp.
  (GHOST-13, Phase 1 of 2; Phase 2 — sysadmin PM2 cutover — is a separate follow-up build.)
- HTTP transport hard requirements, both fail-closed in `server.py::main()`, not just documented:
  - Refuses to bind any `HTTP_HOST` other than `127.0.0.1`/`localhost`/`::1` unless
    `GITHOST_MCP_ALLOW_NONLOOPBACK=1` is set explicitly.
  - Refuses to start `TRANSPORT=http` at all unless `GITHOST_MCP_AUTH_TOKEN` is set — FastMCP's
    built-in `StaticTokenVerifier` then rejects any request missing a matching
    `Authorization: Bearer <token>` header (401). The token is included in the existing
    credential filter (audit JSONL + structlog), so it is never written to logs.
- Real per-agent `ecosystem.config.js`: one PM2 app per agent (developer, sysadmin, security,
  writer, research, harlock — 6, corrected from the original build plan's list of 5 during
  `shared-build-review`), generated from a single `AGENT_ID -> {httpPort, metricsPort}` map and
  reusing the same per-agent secrets files the stdio launchers already read.
- README "Deploy" section (stdio vs http tradeoffs, PM2 usage) and a new Security Model
  subsection on the HTTP transport surface; `AGENTS.md` and `.env.example` updated to match.

### Security
- Audit `githost-mcp-http-pm2-migration-2026-07` (2 Low, 2 Info; full report:
  `host-forge/build-reports/githost-mcp-http-pm2-migration-2026-07/audit.md`). Both Low findings
  remediated before merge:
  - `main()` now also refuses to start `TRANSPORT=http` if `GITHOST_MCP_AUTH_TOKEN` is shorter
    than 16 characters — the credential filter only redacts tokens over 4 characters, so a
    shorter token could have appeared in cleartext in logs/audit trail despite the README's
    claim otherwise.
  - Bumped `starlette` (>=1.3.1, fixes PYSEC-2026-248/249), `mcp` (>=1.28.1, fixes
    CVE-2026-59950), and `cryptography` (>=48.0.1, fixes GHSA-537c-gmf6-5ccf) — none of these
    were reachable through githost-mcp's actual routes, but this is the first build where the
    dependency chain backs a real network listener instead of stdio.

## [0.5.1] — 2026-07-16

### Fixed
- `security.clean_env()`: new shared helper strips `NODE_CHANNEL_FD`, `NODE_CHANNEL_SERIALIZATION_MODE`,
  and `NODE_UNIQUE_ID` from subprocess environments before spawning `npm`, `twine`, or `python -m build`
  children. PM2 injects these for its own IPC channel; leaking them into a spawned Node.js child causes
  a SIGABRT during teardown. Applied to all 4 env-construction sites (`registry.py` twine/npm upload envs,
  `release.py` twine/npm upload envs) and the 2 bare `subprocess.run` calls that previously passed no
  `env=` at all (`registry.py` build and twine-check). (GHOST-11, sibling to HLOPS-1)

## [0.5.0] — 2026-07-13

### Added
- `LICENSE` (MIT) and the repo-standards Baseline README badges (Built with Claude Code, License: MIT).
- GitHub Actions CI (`.github/workflows/ci.yml`): ruff lint + format check, pytest with
  coverage, and `pip-audit --strict`, across Python 3.11/3.12/3.13, with every action pinned
  to a commit SHA. Replaces the non-functional Woodpecker config, which was never wired to the
  GitHub repo (GHOST-10).
- `[tool.ruff]` / `[tool.ruff.lint]` and `[tool.coverage]` configuration in `pyproject.toml`;
  `ruff` and `pip-audit` added to the `dev` extra.
- Two Mermaid architecture diagrams in the README (provider-dispatch → audit-log flow, and the
  `ALLOWED_REPO_ROOTS` env-vs-manifest resolution flow).
- GitHub and GitLab PR/MR write tooling, for provider parity with Gitea (39 → 45 tools):
  `github_pr_create`, `github_pr_get`, `github_pr_merge`, `gitlab_mr_create`, `gitlab_mr_get`,
  `gitlab_mr_merge`. Each mirrors the existing `gitea_pr_*` shape, records an `AuditCtx` entry,
  and routes errors through the `mask_credentials` wrapper. This closes the asymmetry that
  forced the prior build to route around githost-mcp when opening its own GitHub PR.
  `github_pr_merge` and `gitlab_mr_merge` are DESTRUCTIVE and need HITL gating in scoped-mcp
  manifests (same treatment as `gitea_pr_merge`) — a companion manifest change tracked
  separately, not automatic on tool registration.

### Fixed
- `pypi_publish` / `npm_publish`: a failing `twine check` was captured but its result never
  inspected, so a distribution that failed metadata/render validation could still proceed to
  upload. The check now aborts the publish on non-zero exit, matching the adjacent build and
  upload checks.

### Changed
- Applied `ruff format` across the codebase and resolved all `ruff check` findings (import
  ordering, PEP 604 optionals, exception chaining, `contextlib.suppress`, unused bindings).
- Corrected the README tool inventory to 39 tools (was mislabeled 32); Gitea (4→8) and
  Woodpecker (2→5) counts were stale.
- Test coverage raised 64% → 84%; the repo-standards 80% floor is now enforced via
  `[tool.coverage.report] fail_under = 80` and the CI pytest step. Newly covered:
  `tools/github.py` 41→100%, `tools/gitlab.py` 48→100%, both provider clients →100%,
  `tools/woodpecker.py` 65→96%, `server.py` 0→97%, `observability.py` 20→74% (OTEL-endpoint
  init path deferred to the `[otel]` extra's own suite).

### Removed
- `.woodpecker.yml` — non-functional CI config, superseded by GitHub Actions.

### Security
- Audited 2026-07-13 (`githost-mcp-baseline-and-ci-2026-07`): 1 high, 1 low, 3 info. Repo-level
  checks (credential masking, audit logging, baseline/CI compliance) all passed; the new
  GitHub/GitLab tools mask credentials on every error path and each records an audit entry.
- IV-01 (low, fixed): `repo` (GitHub) and `project` (GitLab) arguments are now validated before
  reaching the client library, across all 17 tools in `tools/github.py` and `tools/gitlab.py` —
  matching the guard `tools/gitea.py`/`tools/woodpecker.py` already apply. GitHub uses the
  strict `owner/repo` grammar; GitLab accepts nested group paths and bare numeric project IDs.
- The high finding is a scoped-mcp manifest gap, out of this repo's scope: the new destructive
  merge tools (`github_pr_merge`, `gitlab_mr_merge`) were live and ungated in all six agent
  manifests (denylist-based access model), not "inert until granted." Remediated via manifest
  change, tracked in Plane (SMCP) and an urgent sysadmin task — no githost-mcp code change.

## [0.4.0] — 2026-07-13

### Added
- Manifest-aware fallback for `ALLOWED_REPO_ROOTS`: when the env var is unset or empty,
  the allowlist now resolves from the requesting agent's manifest
  (`AGENT_MANIFEST_PATH`, default `~/.claude/manifests/{AGENT_ID}-agent.yml`), using
  `git_backed: true` entries from `workspace_access`. Explicit `ALLOWED_REPO_ROOTS`
  always wins when set — no behavior change for any existing deployment. Root-cause fix
  for GHOST-7, GHOST-5, GHOST-2 (allowlist drift).
- `pytest-cov` wired into CI (`.woodpecker.yml`) with a `--cov-fail-under=60` gate.

### Fixed
- `audit_log_query(since=...)` raised an uncaught `TypeError` (naive vs. aware datetime
  comparison) whenever `since` was passed without a timezone suffix — exactly the format
  shown in its own docstring example (`'2026-05-20'`).

### Changed
- Test coverage: `tools/registry.py` 0% → 96%, `tools/audit_query.py` 0% → 97%,
  `tools/release.py` 22% → 69%. Overall coverage 49% → 64%.

### Docs
- `AGENTS.md`: fixed `ALLOWED_REPO_ROOTS` colon/comma mismatch; documented the new
  `AGENT_MANIFEST_PATH` fallback.

### Security
- Audited 2026-07-13 (`githost-mcp-allowlist-and-coverage-2026-07`): 0 critical/high, 2
  medium, 1 low, 2 info. M-2 (manifest fallback doesn't honor `access: readonly`, dormant
  until manifest reconciliation) accepted as known risk — see
  `host-forge/security/accepted-risks.md`. M-1 (credential-masking asymmetry, pre-existing)
  and L-1 (transitive dependency CVEs) filed as follow-up tickets (GHOST-8, GHOST-9).

## [0.3.0] — 2026-06-01

### Added
- Per-agent git committer identity: `GIT_AGENT_NAME` and `GIT_AGENT_EMAIL` env vars set the
  git author and committer fields on every `git_commit` call. When unset, defaults are derived
  from `AGENT_ID` (`{id}-agent` / `{id}@forge`). Enables `git log --author` filtering by agent.
- `validate_read_path` in `security.py`: read tools (`git_status`, `git_diff`, `git_log`,
  `git_show`, `git_branch list`) now enforce the same `ALLOWED_REPO_ROOTS` allowlist as write
  tools, preventing unrestricted filesystem reads.
- `git_log` limit capped at 200 (consistent with existing list tool caps).

### Security
- Read tools previously bypassed `ALLOWED_REPO_ROOTS` entirely; an agent could call them on
  any path on the filesystem. All five read tools now call `validate_read_path` (same allowlist
  logic as write path, distinct error message).

## [0.2.1] — 2026-05-31

### Fixed
- All 5 Woodpecker tools now resolve `owner/name` to a numeric repo ID via
  `GET /api/repos/lookup/{owner}/{name}` before constructing any pipeline URL.
  Woodpecker 3.x removed name-based repo routing; all pipeline endpoints now
  require a numeric ID. Previously, name-based paths returned the SPA frontend
  (HTTP 200, HTML body), causing a JSON parse error in every Woodpecker tool.
- 404 from the lookup endpoint returns a clear "not found in Woodpecker" error
  rather than an uncaught exception.

## [0.2.0] — 2026-05-31

### Added
- `woodpecker_list_pipelines` — list recent pipeline runs with optional status filter; limit capped at 100
- `woodpecker_get_logs` — fetch step output by name or first step; truncated at 500 lines; log content excluded from audit trail
- `woodpecker_pipeline_cancel` — cancel a running pipeline; HITL gated in scoped-mcp manifests
- `gitea_pr_create` — open a pull request from a feature branch
- `gitea_pr_get` — get PR details including mergeable status and labels
- `gitea_pr_comment` — post a comment on a PR (via Gitea issues endpoint)
- `gitea_pr_merge` — merge a PR with style (merge/squash/rebase); HITL gated; validates merge_style enum
- `gitea_post_void` internal helper for 204 No Content responses (Gitea merge endpoint)
- `.woodpecker.yml` CI pipeline: test + pip-audit steps

### Security
- `repo` arg now validated against `^[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+$` in all 9 Woodpecker/Gitea tools (IV-01)
- `limit` param capped at 100 in all list tools to prevent unbounded memory allocation (I-03)
- `step_id` cast to `int()` before URL construction in `woodpecker_get_logs` (I-04)
- `gitea_pr_merge` and `woodpecker_pipeline_cancel` HITL gated in sysadmin and developer scoped-mcp manifests
- Research agent manifest denylists both destructive tools

## [0.1.0] — 2026-05-27

### Added
- 32 tools across 8 categories: local git (11), GitHub (7), Gitea (4), GitLab (4),
  release orchestration (1), registry (2), Woodpecker CI (2), audit query (1)
- Per-agent JSONL audit trail with HMAC-SHA256 tamper-evidence for every tool call
- `ALLOWED_REPO_ROOTS` allowlist enforced on all write operations; fails closed when unset
- Credential filter processor via structlog — tokens scrubbed from all log output, JSONL
  entries, OTEL span attributes, and tool return values
- 401/403 sanitization in all three provider clients (GitHub, Gitea, GitLab)
- Coordinated multi-target release tool (`release`) with rollback: git tag → GitHub/Gitea/
  GitLab release → PyPI → npm; rollback deletes remote releases on downstream failure
- `pypi_publish` and `npm_publish` — tokens injected via `env=` kwarg, never in CLI args
- OTEL traces, Prometheus metrics, Loki push, NATS publisher — all opt-in via env vars
- FastMCP stdio transport; runs as a subprocess via scoped-mcp on forge
