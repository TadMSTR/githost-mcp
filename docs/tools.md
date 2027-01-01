# Tools (79 total)

Higher-verb-count capabilities (PR/MR review, CI control, issues) are exposed as
**method-dispatch** tools — one tool takes a `method` argument and routes internally —
mirroring how the official GitHub/Gitea servers structure theirs. This adds ~40
operations without the tool count ballooning past what every agent pays for in context.
Each `method` still writes its own per-operation audit entry.

Every tool returns a dict. On failure it is `{"error": "<message>"}`, with the message
credential-scrubbed (see [Credential isolation](security.md#credential-isolation)); the few
tools that add keys to an error say so in the Returns column. The Parameters and What it
does columns are generated from the tool signatures and docstrings; Returns is read from
each tool's return statements. "The log view" is the bounded reader described under
[CI log reader](#ci-log-reader).

## Local Git (16)

| Tool | What it does | Parameters | Returns |
|---|---|---|---|
| `git_status` | Working tree status: staged, unstaged, and untracked files. | `repo_path` | `repo`, `branch`, `staged`, `unstaged`, `untracked`, `is_dirty` |
| `git_diff` | Show diff — staged or unstaged, optionally for a specific file. | `repo_path`; optional `staged`, `file_path` | `repo`, `staged`, `patches`, `truncated` |
| `git_log` | Recent commit log with author, date, and message. | `repo_path`; optional `limit`, `branch` | `repo`, `branch`, `commits` |
| `git_show` | Inspect a specific commit or object. | `repo_path`, `ref` | `sha`, `author`, `date`, `message`, `stats` (`files_changed`, `insertions`, `deletions`) |
| `git_branch` | List, create, or delete branches. | `repo_path`; optional `action`, `branch_name`, `force` | list: `branches`, `active`. create: `created`, `active_branch`. delete: `deleted`, `deleted_sha`, `forced` |
| `git_branch_delete_remote` | Delete a branch on the remote (push a delete refspec). | `repo_path`, `branch_name`; optional `remote` | `deleted`, `deleted_sha`, `remote`, `flags`; a branch already gone: `already_absent`, `branch`, `remote`, `note`; a rejected push: `error`, `remote`, `branch`, `flags`, `summary` |
| `git_checkout` | Switch branch or detach to a commit/tag. | `repo_path`, `ref` | `checked_out`, `detached` |
| `git_remote` | List, add, or remove git remotes. | `repo_path`; optional `action`, `name`, `url` | list: `repo`, `remotes` (userinfo redacted). add: `added`, `url`. remove: `removed` |
| `git_add` | Stage files or paths. | `repo_path`, `paths` | `staged` |
| `git_commit` | Create a commit, choosing the commit identity from the repo's remotes. | `repo_path`, `message`; optional `identity` | `sha`, `message`, `identity`, `identity_reason`, `author` |
| `git_push` | Push branch to remote. | `repo_path`; optional `remote`, `branch` | `pushed`, `pushed_sha`, `remote`, `flags`, `upstream_set`; a rejected push: `error`, `remote`, `branch`, `flags`, `summary`, and no `pushed` |
| `git_pull` | Pull from remote. | `repo_path`; optional `remote` | `remote`, `flags`, `note` when git printed one; a failed pull: `error`, `remote`, `flags`, `note` |
| `git_tag` | Create an annotated tag and optionally push it. | `repo_path`, `tag_name`; optional `message`, `push`, `remote` | `tag`, `sha`; with `push`: `pushed`, `flags`; a rejected push: `error`, `tag`, `sha`, `remote`, `flags`, `summary`, `local_tag_created` |
| `git_worktree` | Create, list or remove scratch worktrees in the one sanctioned location. | `repo_path`, `method`; optional `name`, `branch`, `base` | add: `path`, `branch`, `base`, `head_sha`, `note`. list: `repo`, `worktree_root`, `worktrees`. remove: `removed`, `note` |
| `git_push_force_with_lease` | Update a rebased branch on the remote, only if it is still where you last saw it. | `repo_path`, `branch`, `expected_sha`; optional `remote` | `pushed`, `pushed_sha`, `replaced_sha`, `remote`, `flags`; a rejected push: `error`, `remote`, `branch`, `flags`, `summary` |
| `git_clone` | Clone a repo forge owns into its standard checkout location. | `provider`, `owner`, `repo`; optional `depth`, `branch` | `path`, `provider`, `repo`, `url`, `branch`, `head_sha`, `empty`, `depth`, `note` |

`git_clone(provider, owner, repo, depth=None, branch=None)` (as of 0.16.0) clones **only
repos whose owner you control**:

- **GitHub**: owners listed in `FORGE_OWNED_OWNERS` (default `TadMSTR`). Any other owner
  is refused before any network or filesystem access.
- **Gitea**: **organizations** on the configured `GITEA_URL`, confirmed with one
  `GET /orgs/{owner}` call. A user namespace is refused.

Both refusals are audited as `denied:not_owned`. Forks are deliberately allowed: to work
on an upstream, `github_fork` it and clone the fork. Cloning the upstream itself stays an
operator step.

The tool takes **no URL and no destination**. It builds the scp-form SSH URL from the
arguments (still passed through the same remote-URL validation as `git_remote add`) and
computes the path:

| Provider | Destination |
|---|---|
| `github` | `~/repos/personal/<repo>` |
| `gitea` | `~/repos/gitea/<owner>-<repo>`, or `~/repos/gitea/<repo>` if `<repo>` already starts with `<owner>-` |

`~` is the broker's own home. The path is validated against the write roots. An existing
path is refused, never merged into, and a symlink at the destination is refused, never
followed. Submodules are not cloned, since `.gitmodules` URLs are content the cloned repo
controls. As of 0.21.0 the clone goes into a fresh temporary directory beside the
destination and is renamed into place with a rename that refuses an existing destination,
so a path that appears while git runs is refused too. On a system without `renameat2`
it falls back to a check followed by a plain rename and logs `rename_noreplace_unavailable`.
The clone is killed after 120 s, and a failed clone removes only its temporary directory.

Glob-scoped grants (see [Write glob scoping](security.md#write-glob-scoping)) are handled strictly:

- An agent whose grant carries `write_globs` is refused outright, because a clone writes a
  whole tree.
- An agent whose grant carries `write_globs_deny` (e.g. `manifests/**`) cannot pass
  `branch` at all, not even the default branch's name; omit it to clone the default
  branch. A clone whose tree contains a denied path is removed and refused as
  `denied:write_glob`, the same result `git_add` and `git_commit` write.
- A tracked symlink is refused if it sits above any denied area, at any depth
  (`config -> evil/` under a `config/secrets/*` deny). A file symlink such as
  `AGENTS.md -> CLAUDE.md` is not affected.

So an agent denied `manifests/**` cannot clone a repo that contains manifests.

`git_worktree(repo_path, method, name=None, branch=None, base=None)` (as of 0.15.0) is
the one sanctioned way to get a scratch checkout. The destination is **computed, never
caller-supplied**: `<worktree_root>/<repo>-<name>`, where `worktree_root` is
`GITHOST_WORKTREE_ROOT` (default `~/repos/personal/_worktrees`, `~` expanded at startup).
`add` returns the path; run every later call against it. `list` marks each worktree with
`under_worktree_root`. The root is a location, not a grant — each destination is still
checked against the agent's write roots.
`remove` never forces: a worktree with uncommitted or untracked files is refused with
git's own message. Before this verb, agents guessed `/tmp/…`, `~/scratch/…` and
`~/worktrees/…`, and githost-mcp refused every one.

`git_push_force_with_lease(repo_path, branch, expected_sha, remote="origin")` (as of
0.15.0) updates a rebased branch. It always sends
`--force-with-lease=refs/heads/<branch>:<expected_sha>`, with `expected_sha` required as a
full 40-hex sha — without an explicit sha the lease compares against the remote-tracking
ref, which a `git fetch` silently moves, and protects nothing. `main`, `master` and the
remote's default branch are refused before any push (and the default-branch check fails
closed when the default cannot be determined). It is a separate tool, not a flag on
`git_push`, for the same reason `git_branch_delete_remote` is: HITL gates on tool names.

Paths: `repo_path` may start with `~` (as of 0.15.0). Validation expands and resolves it,
and the git operation runs on that same resolved path — never on the literal string.

`git_branch` takes `force` (as of 0.13.0), which applies to `delete` only. Without it,
deletion uses `git branch -d` semantics, which require the branch be an ancestor of HEAD.
**A squash-merged branch never is** — squash rewrites the work into one new commit and
leaves the original tip unreachable — so an unforced delete fails for essentially every
branch merged the way this fleet merges. The default stays `False`: the caller knows
whether the work landed and the tool will not guess. The result carries `deleted_sha`,
captured before the delete, because after it the tip is only reachable from the reflog.

`git_branch_delete_remote` deletes a branch on the remote by pushing a delete refspec. It
is a separate tool rather than a `remote=` flag on `git_branch`, deliberately: every
scoped-mcp enforcement layer keys on the tool **name** and never on arguments — HITL
matches `tool_name` by fnmatch, the proxy allow/denylist is exact-string set membership,
and `argument_filters` is a single regex over a field list with no conjunction. As a
parameter it would be ungateable, since restricting it would mean denying `git_branch`
outright and losing `list` and `create` with it.

Three behaviours worth knowing before you call it:

- **`main`, `master` and the remote's default branch are refused**, the same rule
  `git_push_force_with_lease` applies, and so is any branch when the remote's default
  can't be determined. The refusal is audited as `denied:protected_branch`.
- **A ref that is already absent is not reported as a deletion.** Git exits 0 and prints
  `[deleted]` for a branch that never existed, which would make a typo'd branch name
  indistinguishable from a successful cleanup while the real branch survives. The tool
  queries the remote with `ls-remote` first and returns `already_absent` instead —
  carrying neither `deleted` nor `error`, because nothing was destroyed and nothing went
  wrong.
- **A rejected delete surfaces as an error result with no `deleted` key**, the same
  contract `git_push` uses. Note that GitPython cannot report this one through
  `PushInfo` flags: git's porcelain line for a denied deletion carries control character
  `!`, so `PushInfo._from_line` does not take its `flags & DELETED` branch and instead
  calls `Reference.from_path(repo, "")` on the empty source side, raising `ValueError`.
  `_get_push_info` swallows that, is left with no parsed lines, and re-raises the process
  error. The rejection is therefore only ever visible as a `GitCommandError`, which this
  tool catches explicitly and audits as `error:PushRejected`.

Branch names are validated before being interpolated into the refspec. GitPython passes
the refspec as one argv element, so this is not a shell boundary — but a refspec is
`src:dst`, and an embedded colon would silently retarget the deletion at a ref the caller
never named.

The same check covers every caller-supplied name that reaches a push (as of 0.20.0):
`git_push`'s `branch` (and `remote`), `git_tag`'s `tag_name` and `release`'s tag. Anything
that is not a plain name is refused before anything is pushed. The ref namespace is pinned
as well: `git_push` pushes one existing local branch to the same-named remote branch
(`refs/heads/<name>:refs/heads/<name>`), never a tag or another ref, and `git_tag` and
`release` push under `refs/tags/` only.

The `ref` of `gitea_commit_status` and `github_commit_checks`, and the `branch`/`ref`
filters of `woodpecker_list_pipelines`, go through `validate_ref`: a SHA or a plain
branch/tag name. Its `commit` filter is not a ref: it must be 7 to 64 lowercase hex
characters. As of 0.21.0 it accepts a leading `_` and `#`, which are valid branch names, and
refuses a path component that starts with `.` and a `.lock` suffix.

`git_remote` refuses a URL that embeds credentials rather than redacting it — unlike text
on its way out to a caller, a remote URL is written to `.git/config`, where a token would
outlive the call and be reused by every later fetch and push. Only `http(s)://`, `ssh://`,
`git://` and scp-style `user@host:path` are accepted; `ext::`/`fd::` remote helpers are
refused because git runs them as commands on the next fetch. URLs returned by `list` have
any pre-existing userinfo redacted, so a remote added out-of-band cannot leak a token back
through this tool.

`git_push` reports failure explicitly (as of 0.9.0): if any of `ERROR` / `REJECTED` /
`REMOTE_REJECTED` / `REMOTE_FAILURE` is set on the push result — including an empty
ref-update ack — it returns `{"error": ..., "summary": ..., "flags": [...]}` with **no**
`pushed` key. A caller that only checks for `pushed` will no longer silently treat a
rejected push as a success. `flags` are decoded to reason names (e.g. `["REJECTED",
"ERROR"]`), not a raw integer bitmask. `summary` is the remote's human-readable reason,
credential-scrubbed (see [Credential isolation](security.md#credential-isolation)). On success, a missing upstream is
set automatically and reported as `upstream_set: true`.

## GitHub (21)

| Tool | What it does | Parameters | Returns |
|---|---|---|---|
| `github_create_release` | Create a GitHub release for a tag. | `repo`, `tag`; optional `name`, `body`, `draft`, `prerelease`, `generate_release_notes` | `id`, `tag`, `url`, `draft` |
| `github_get_release` | Get GitHub release metadata by tag. | `repo`, `tag` | `id`, `tag`, `name`, `url`, `draft`, `prerelease`, `published_at` |
| `github_list_releases` | List recent releases for a GitHub repository. | `repo`; optional `limit` | `repo`, `releases` |
| `github_workflow_list` | List workflow runs for a repo, optionally filtered by ref. | `repo`; optional `ref`, `limit` | `repo`, `runs` |
| `github_workflow_status` | Get status and conclusion for a specific workflow run. | `repo`, `run_id` | `id`, `name`, `status`, `conclusion`, `created_at`, `updated_at`, `url` |
| `github_pr_list` | List pull requests by state. | `repo`; optional `state`, `limit` | `repo`, `prs` |
| `github_pr_comments` | List comments on a pull request. | `repo`, `pr_number` | `repo`, `pr`, `comments` |
| `github_fork` | Fork a GitHub repository to your account, or to an organization. | `owner`, `repo`; optional `org` | `fork`, `source`, `clone_url`, `ssh_url`, `url`, `default_branch`, `created_at` |
| `github_pr_create` | Open a pull request on a GitHub repository. | `repo`, `title`, `head`, `base`; optional `body`, `draft` | `number`, `title`, `state`, `draft`, `url` |
| `github_pr_get` | Get details of a GitHub pull request. | `repo`, `pr_number` | `number`, `title`, `state`, `mergeable`, `merged`, `draft`, `head`, `base`, `url`, `created_at`, `updated_at`, `labels` |
| `github_pr_update` | Edit a GitHub pull request, and/or take it out of draft. | `repo`, `pr_number`; optional `title`, `body`, `base`, `ready_for_review` | `number`, `title`, `base`, `draft`, `was_draft`, `marked_ready`, `updated_fields`, `url` |
| `github_pr_merge` | Merge a GitHub pull request. | `repo`, `pr_number`; optional `merge_method`, `commit_title`, `commit_message` | `merged`, `sha`, `message` |
| `github_pr_review` | Read or submit reviews on a GitHub pull request (method-dispatch). | `repo`, `pr_number`, `method`; optional `body`, `event`, `review_id`, `message` | get_diff: `repo`, `pr`, `diff`. get_files: `repo`, `pr`, `files`. get_reviews: `repo`, `pr`, `reviews`. submit_review: `repo`, `pr`, `review_id`, `state`, `event`. dismiss_review: `repo`, `pr`, `review_id`, `dismissed` |
| `github_actions` | Control and read GitHub Actions workflow runs (method-dispatch). | `repo`, `method`; optional `workflow`, `ref`, `run_id`, `inputs`, `job_id`, `mode`, `offset`, `log_limit`, `grep`, `ignore_case`, `context` | run_workflow: `repo`, `workflow`, `ref`, `dispatched`. rerun_workflow: `repo`, `run_id`, `rerun`. rerun_failed_jobs: `repo`, `run_id`, `rerun_failed_jobs`. cancel_run: `repo`, `run_id`, `cancelled`. list_jobs: `repo`, `run_id`, `jobs`. get_run_logs: `repo`, `run_id`, `jobs`, `note`. get_job_log: `repo`, `job_id` and the log view (below), `download_cut` when the download was cut |
| `github_commit_checks` | Did CI pass on this commit? Combined status plus check runs for a SHA or branch. | `repo`, `ref`; optional `annotations` | `repo`, `ref`, `sha`, `state`, `statuses`, `statuses_truncated`, `check_runs`, `check_runs_truncated`; with `annotations`: `annotations`, `annotations_truncated`, `annotations_error` if the read failed |
| `github_release_update` | Update an existing GitHub release identified by tag. | `repo`, `tag`; optional `name`, `body`, `draft`, `prerelease` | `id`, `tag`, `name`, `url`, `draft`, `prerelease` |
| `github_release_delete` | Delete a GitHub release by tag. | `repo`, `tag` | `repo`, `tag`, `deleted` |
| `github_issue_read` | Read GitHub issues (method-dispatch). | `repo`, `method`; optional `issue_number`, `state`, `limit` | get: `number`, `title`, `state`, `body`, `author`, `labels`, `assignees`, `created_at`, `updated_at`, `url`. list: `repo`, `issues`. comments: `repo`, `issue`, `comments` |
| `github_issue_write` | Create or modify GitHub issues (method-dispatch). | `repo`, `method`; optional `issue_number`, `title`, `body`, `labels`, `assignees`, `comment` | create: `number`, `title`, `state`, `url`. update: `repo`, `number`, `updated`. add_comment: `repo`, `issue`, `comment_id`, `url`. close/reopen: `repo`, `number`, `state` |
| `github_repo_get` | Read a GitHub repo's metadata: visibility, default branch, empty, settings. | `repo` | `exists: true`, `full_name`, `visibility`, `default_branch`, `empty`, `archived`, `fork`, `parent`, `delete_branch_on_merge`, `ssh_url`, `html_url`; an absent repo: `exists: false`, `full_name` |
| `github_repo_create` | Create an EMPTY GitHub repo under the authenticated account. HITL gated. | `name`, `visibility`; optional `description` | `created`, `full_name`, `requested_visibility`, `visibility` (read back), `empty`, `ssh_url`, `html_url`; `warning` when the read-back failed or disagreed |

`github_pr_update(repo, pr_number, title=None, body=None, base=None,
ready_for_review=False)` (as of 0.15.0) edits title, body or base, and with
`ready_for_review=True` takes a draft out of draft through PyGithub's
`mark_ready_for_review()` — REST cannot change `draft`. The PR number and its review
threads survive, which close-and-recreate did not. It cannot close a PR.

`github_repo_get(repo)` and `gitea_repo_get(repo)` (as of 0.16.0) return a repo's
`full_name`, `visibility` (`public`/`private`/`internal`), `default_branch`, `empty`,
`archived`, `fork`, `parent`, `delete_branch_on_merge`, `ssh_url` and `html_url`. They are
read-only and work for any repo, owned or not. An absent repo, or one the token cannot
see, returns `{"exists": false}` rather than an error. `delete_branch_on_merge` is `null`
when the token is not an admin of the repo, because GitHub only returns that field to
admins: read `null` as "unknown", not "off". On Gitea the field carries the
repo's merge-UI default, `default_delete_branch_after_merge`.

`github_repo_create(name, visibility, description=None)` and
`gitea_repo_create(owner, name, visibility, description=None)` (as of 0.16.0) create an
**empty** repo, with no initial commit, so existing local work can be pushed in
(`git_remote add`, then `git_push`).

- `visibility` (`public`/`private`) is required, with no default.
- GitHub creates under the token's own account. Gitea creates in an **organization
  only**; a user name as `owner` is refused.
- An existing name is refused before the create call.
- The reported `visibility` is read back from the provider, not echoed. If the read-back
  fails or disagrees, the result still says `created: true` and carries a `warning`, and
  the audit record says `ok:visibility_unconfirmed` or `ok:visibility_mismatch` rather
  than plain `ok`.
- `description` refuses control characters and Unicode line breaks, so it cannot print a
  forged `visibility:` line in the HITL notification.

There is deliberately no delete verb and no visibility-change verb; both stay operator
steps. **Gate both create tools with HITL.**

`github_pr_merge(repo, pr_number, merge_method="merge", commit_title=None,
commit_message=None)`: `commit_message` (0.21.0) sets the merge commit body. For a squash
merge GitHub otherwise fills it with every branch commit message concatenated. The audit
entry records `custom_body: true|false`, never the text.

## Gitea (17)

| Tool | What it does | Parameters | Returns |
|---|---|---|---|
| `gitea_create_release` | Create a release on the configured Gitea instance (GITEA_URL). | `repo`, `tag`; optional `name`, `body`, `draft`, `prerelease` | `id`, `tag`, `url` |
| `gitea_get_release` | Get a Gitea release by tag. | `repo`, `tag` | `id`, `tag`, `name`, `url`, `draft`, `prerelease`, `published_at` |
| `gitea_list_releases` | List recent releases for a Gitea repository. | `repo`; optional `limit` | `repo`, `releases` |
| `gitea_pr_list` | List pull requests on a Gitea repository. | `repo`; optional `state`, `limit` | `repo`, `prs` |
| `gitea_pr_create` | Open a pull request on a Gitea repository. | `repo`, `title`, `head`, `base`; optional `body`, `draft` | `number`, `title`, `url`, `state` |
| `gitea_pr_get` | Get details of a Gitea pull request. | `repo`, `pr_number` | `number`, `title`, `state`, `mergeable`, `head`, `base`, `url`, `created_at`, `updated_at`, `labels` |
| `gitea_pr_comment` | Post a comment on a Gitea pull request. | `repo`, `pr_number`, `body` | `id`, `url`, `created_at` |
| `gitea_pr_merge` | Merge a Gitea pull request. | `repo`, `pr_number`; optional `merge_style`, `message`, `delete_branch_after_merge` | `merged`, `pr_number` |
| `gitea_pr_review` | Read or submit reviews on a Gitea pull request (method-dispatch). | `repo`, `pr_number`, `method`; optional `body`, `event`, `review_id`, `message` | get_diff: `repo`, `pr`, `diff`. get_files: `repo`, `pr`, `files`. submit_review: `repo`, `pr`, `review_id`, `state`. dismiss_review: `repo`, `pr`, `review_id`, `dismissed` |
| `gitea_actions` | Control Gitea Actions workflow runs (method-dispatch). | `repo`, `method`; optional `run_id`, `workflow`, `ref`, `inputs`, `job_id`, `limit`, `mode`, `offset`, `log_limit`, `grep`, `ignore_case`, `context` | list_runs: `repo`, `runs`. get_run: `id`, `status`, `conclusion`, `event`, `head_branch`, `head_sha`, `run_number`, `title`, `url`, `started_at`, `completed_at`. list_jobs: `repo`, `run_id`, `jobs`. get_job_log: `repo`, `job_id` and the log view (below). dispatch_workflow: `repo`, `workflow`, `ref`, `dispatched`. rerun_run / rerun_failed_jobs: `repo`, `run_id`, and the method name set to `true` |
| `gitea_commit_status` | Did CI pass on this commit? Gitea's combined commit status for a SHA or branch. | `repo`, `ref` | `repo`, `ref`, `sha`, `state` (worst across every page read), `total_count`, `statuses_truncated`, `statuses` |
| `gitea_release_update` | Update an existing Gitea release identified by tag. | `repo`, `tag`; optional `name`, `body`, `draft`, `prerelease` | `id`, `tag`, `name`, `url`, `draft`, `prerelease` |
| `gitea_release_delete` | Delete a Gitea release by tag. | `repo`, `tag` | `repo`, `tag`, `deleted` |
| `gitea_issue_read` | Read Gitea issues (method-dispatch). | `repo`, `method`; optional `issue_number`, `state`, `limit` | get: `number`, `title`, `state`, `body`, `author`, `labels`, `assignees`, `created_at`, `updated_at`, `url`. list: `repo`, `issues`. comments: `repo`, `issue`, `comments` |
| `gitea_issue_write` | Create or modify Gitea issues (method-dispatch). | `repo`, `method`; optional `issue_number`, `title`, `body`, `labels`, `assignees`, `comment` | create: `number`, `title`, `state`, `url`. update: `repo`, `number`, `updated`. add_comment: `repo`, `issue`, `comment_id`, `url`. close/reopen: `repo`, `number`, `state` |
| `gitea_repo_get` | Read a repo's metadata on the configured Gitea (GITEA_URL). | `repo` | `exists: true`, `full_name`, `visibility`, `default_branch`, `empty`, `archived`, `fork`, `parent`, `delete_branch_on_merge` (Gitea's merge-UI default), `ssh_url`, `html_url`; an absent repo: `exists: false`, `full_name` |
| `gitea_repo_create` | Create an EMPTY repo in an organization on our Gitea. HITL gated. | `owner`, `name`, `visibility`; optional `description` | `created`, `full_name`, `requested_visibility`, `visibility` (read back), `empty`, `ssh_url`, `html_url`; `warning` when the read-back failed or disagreed |

`gitea_pr_merge(repo, pr_number, merge_style="merge", message=None,
delete_branch_after_merge=False)`: `delete_branch_after_merge` (0.21.0) deletes the PR's
head branch once merged, and the effect records `branch_delete_requested` (what was asked;
Gitea answers 200 even when it declines or fails the deletion). It is Gitea-only:
GitHub has no merge parameter for it, and the repository's "Automatically delete head
branches" setting does it there. Before 0.21.0 `message` went out under a field name
Gitea does not have (`merge_message_title`), so it was ignored; it is now sent as
`merge_title_field`.

`gitea_commit_status(repo, ref)` reads every page of contexts (0.21.0). Gitea computes
the combined `state` over one page and puts the page's length in `total_count`, so a
failure past the first page read as success. githost reads up to 10 pages of 50, takes
the worst state, returns the real `total_count`, and sets `statuses_truncated` when
contexts remain unread.


## GitLab (13)

| Tool | What it does | Parameters | Returns |
|---|---|---|---|
| `gitlab_create_release` | Create a GitLab release for a tag. | `project`, `tag`; optional `name`, `description` | `tag`, `name`, `url` |
| `gitlab_get_release` | Get a GitLab release by tag. | `project`, `tag` | `tag`, `name`, `description`, `released_at` |
| `gitlab_list_releases` | List recent releases for a GitLab project. | `project`; optional `limit` | `project`, `releases` |
| `gitlab_mr_list` | List merge requests by state. | `project`; optional `state`, `limit` | `project`, `mrs` |
| `gitlab_mr_create` | Open a merge request on a GitLab project. | `project`, `title`, `source_branch`, `target_branch`; optional `description` | `iid`, `title`, `state`, `source_branch`, `target_branch`, `web_url` |
| `gitlab_mr_get` | Get details of a GitLab merge request. | `project`, `mr_iid` | `iid`, `title`, `state`, `merge_status`, `source_branch`, `target_branch`, `author`, `web_url`, `created_at`, `updated_at`, `labels` |
| `gitlab_mr_merge` | Merge a GitLab merge request. | `project`, `mr_iid`; optional `merge_commit_message`, `squash` | `iid`, `state`, `merged`, `web_url` |
| `gitlab_mr_review` | Review operations on a GitLab merge request (method-dispatch). | `project`, `mr_iid`, `method` | get_diffs: `project`, `mr_iid`, `diffs`. get_changed_files: `project`, `mr_iid`, `files`. approve / unapprove: `project`, `mr_iid`, `approved`. get_approval_state: `project`, `mr_iid`, `approvals_required`, `approvals_left`, `approved_by` |
| `gitlab_pipeline` | Control GitLab CI pipelines (method-dispatch). | `project`, `method`; optional `pipeline_id`, `ref`, `job_id`, `limit` | list: `project`, `pipelines`. get: `project`, `id`, `status`, `ref`, `sha`, `web_url`. create: `project`, `id`, `status`, `ref`, `web_url`. retry: `project`, `id`, `retried`. cancel: `project`, `id`, `cancelled`. get_job_log: `project`, `job_id`, `log` |
| `gitlab_release_update` | Update an existing GitLab release identified by tag. | `project`, `tag`; optional `name`, `description` | `tag`, `name`, `description` |
| `gitlab_release_delete` | Delete a GitLab release by tag. | `project`, `tag` | `project`, `tag`, `deleted` |
| `gitlab_issue_read` | Read GitLab issues (method-dispatch). | `project`, `method`; optional `issue_iid`, `state`, `limit` | get: `iid`, `title`, `state`, `description`, `author`, `labels`, `assignees`, `created_at`, `updated_at`, `web_url`. list: `project`, `issues`. comments: `project`, `issue_iid`, `comments` |
| `gitlab_issue_write` | Create or modify GitLab issues (method-dispatch). | `project`, `method`; optional `issue_iid`, `title`, `description`, `labels`, `comment` | create: `iid`, `title`, `state`, `web_url`. update: `project`, `iid`, `updated`. add_comment: `project`, `issue_iid`, `comment_id`. close/reopen: `project`, `iid`, `state` |

## Release Orchestration (1)

| Tool | What it does | Parameters | Returns |
|---|---|---|---|
| `release` | Coordinated multi-target release: tag → GitHub/Gitea/GitLab → PyPI → npm. | `repo_path`, `version`; optional `targets`, `github_repo`, `gitea_repo`, `gitlab_project`, `notes`, `dry_run` | `success`, `version`, `tag`, `targets`, `urls`; `dry_run`: `dry_run`, `version`, `tag`, `targets`, `repo_path`; a failure after the tag: `error`, `rolled_back` (and `tag`, `flags` when the tag push was rejected) |

Coordinated multi-target release: git tag → GitHub/Gitea/GitLab release → PyPI → npm, with rollback on failure.

## Registry (2)

| Tool | What it does | Parameters | Returns |
|---|---|---|---|
| `pypi_publish` | Build and publish a Python package to PyPI, TestPyPI, or a Gitea registry. | `repo_path`; optional `target`, `dist_dir` | `target`, `dist_dir`, `stdout` |
| `npm_publish` | Publish an npm package. Token is injected via environment, not CLI args. | `repo_path`; optional `registry`, `tag` | `stdout`, `registry` |

Both run their tools (`python -m build`, `twine`, `npm`) with an allowlisted environment
(see [Credential isolation](security.md#credential-isolation)). As of 0.21.0:

- `pypi_publish` `dist_dir` must be a relative path inside `repo_path`. `..`, an absolute
  path, or a symlink that resolves outside the repo is refused.
- `npm_publish` `registry` must be an `https://` URL with a host and no credentials, and
  `tag` must be 1-64 of `[A-Za-z0-9._-]`.
- The effect's `target` is the host of the registry npm picks for this package: a scoped
  package's `@scope:registry` when one is set, else the `registry` argument, else
  `npm config get registry` (`.npmrc` included). It is null, and named in
  `effect_incomplete`, when `package.json` `publishConfig` sets a registry, when a scope
  registry competes with an explicit `registry` argument, when the URL's host is
  ambiguous, or when the lookup fails.
- The effect's `package`/`version` are null (and incomplete) when `dist/` holds more than
  one package or version, when it holds a file whose name cannot be read as a
  distribution, and when `package.json` is not a regular file, is over 1 MiB, or is not a
  JSON object.


## Woodpecker CI (8)

| Tool | What it does | Parameters | Returns |
|---|---|---|---|
| `woodpecker_trigger` | Trigger a Woodpecker CI pipeline for a repository. | `repo`; optional `branch` | `pipeline_id` (the per-repo number), `internal_id`, `status`, `branch` |
| `woodpecker_list_pipelines` | List pipeline runs for a Woodpecker repository, newest first. | `repo`; optional `limit`, `status`, `branch`, `event`, `ref`, `commit`, `before`, `after` | `repo`, `pipelines`; with `ref` or `commit`: also `scanned`, `scan_complete` |
| `woodpecker_get_logs` | Read a bounded, scrubbed view of one step's output from a Woodpecker pipeline. | `repo`, `pipeline_id`; optional `step_name`, `workflow`, `mode`, `offset`, `limit`, `grep`, `ignore_case`, `context` | `pipeline_id`, `workflow`, `step`, `state`, `exit_code`, `selected_by`, then the log view (below); a step that has not run: `lines: null` and a `note` |
| `woodpecker_pipeline_cancel` | Cancel a running Woodpecker pipeline. | `repo`, `pipeline_id` | `cancelled`, `id` |
| `woodpecker_status` | Get the status of a Woodpecker pipeline run, with per-step state. | `repo`, `pipeline_id` | `pipeline_id`, `internal_id`, `status`, `event`, `branch`, `ref`, `commit`, `message`, `started_at`, `finished_at`, `errors`, `cancel_info`, `steps`, `stalled_hint` |
| `woodpecker_restart` | Restart a Woodpecker pipeline, keeping its original event. | `repo`, `pipeline_id` | `pipeline_id`, `internal_id`, `restarted_from`, `status`, `event`, `branch`, `commit` |
| `woodpecker_pipeline_config` | Read the compiled config files a Woodpecker pipeline actually ran with. | `repo`, `pipeline_id`; optional `file`, `mode`, `offset`, `limit`, `grep`, `ignore_case`, `context` | `pipeline_id`, `files` (every config file name), `file` (the one shown), then the log view (below) |
| `woodpecker_queue_info` | Show what Woodpecker's queue is running and waiting on. | none; optional `repo` | `paused`, `running`, `pending`, `waiting_on_deps` (items: `repo_id`, `pipeline_id`, `name`, `agent_name`, `age_seconds`), `stats` |

`pipeline_id` means the per-repo pipeline **number** in every Woodpecker tool, as input and
as output (status, list and restart return it since 0.18.0; trigger since 0.9.0). The global
id comes back separately as `internal_id`, for reference only; no tool accepts it.

- `woodpecker_status` returns the event, ref, commit, `errors[]` (config and linter, with
  `is_warning`), `cancel_info`, `steps[]` (`workflow`, `name`, `type`, `state`,
  `exit_code`, `error`, `started`, `finished`, `uuid`) and a `stalled_hint`: the first
  unfinished step and how long it has been in that state.
- `woodpecker_list_pipelines` sends `perPage`, and passes `status`, `branch`, `event`,
  `ref`, `before` and `after` to the server as filters (`branch` and `ref` follow the
  same rule as every other ref argument), so a failure older than the latest
  page is still found. Rows carry `commit` and a bounded `message`. Woodpecker matches
  `ref` as a substring (`refs/pull/1` also finds PR 12), so the rows are then kept only
  where `ref` is an exact match: pass the full ref, e.g. `refs/pull/12/head`.
  `commit` (a full sha, or a prefix of 7+ lowercase hex characters) keeps only that
  commit's pipelines. Woodpecker has no commit filter, so it is applied client-side and
  never sent. With `ref` or `commit`, up to 5 pages of 50 rows (Woodpecker's own
  maximum) are read until `limit` rows match, and the result adds `scanned` (rows read)
  and `scan_complete` (false when the scan stopped before the oldest row, or dropped
  matches past `limit`, so older matches may exist). A pipeline deleted mid-scan can
  shift one older row past the scan unseen, so `scan_complete: true` is not proof
  against concurrent deletions. Combine `commit`
  with `branch`, `event` or `after` to narrow the scan on a busy repo.
- `woodpecker_restart` re-runs a pipeline's original event at that pipeline's commit, so
  an event-specific failure reproduces. That includes tag, release, deployment and cron
  pipelines (re-running whatever they publish or deploy) and old commits. `woodpecker_trigger` creates a `manual` run
  instead. No event or deploy-target override is exposed. It is a write verb: grant it as
  you grant `woodpecker_trigger`.
- `woodpecker_pipeline_config` returns the compiled config files a run used, through the
  same bounded reader as the logs.
- `woodpecker_queue_info` lists running and pending queue items (repo id, pipeline
  number, workflow, agent, age; never labels or environment). It needs an admin token.


## CI log reader

`woodpecker_get_logs`, `woodpecker_pipeline_config`, `gitea_actions get_job_log` and
`github_actions get_job_log` share one bounded, scrubbed reader (`logview.py`, 0.18.0):

- `mode`: `tail`, `head` or `range` (`offset`, and `limit` on the Woodpecker tools or
  `log_limit` on `gitea_actions`/`github_actions`). Line numbers are 0-based;
  `returned_to` is exclusive, so the next page starts at `offset=returned_to`. A `range`
  page that returns nothing (a grep with no hit) still sets `returned_to` to the end of
  the scanned range, so paging advances.
- `grep`: a **literal substring**, not a regex (at most 200 characters, no control
  characters), with `ignore_case` and `context` (0–20 lines). Hits come back as
  `segments`, with overlapping windows merged. Matching runs on the whole scrubbed line,
  before the 2,000-character display cut, and each hit is taken before its context.
- At most 500 lines and about 64 KB per response; `total_lines` and `truncated` are
  present whenever lines come back (a step that has not started returns `lines: null`
  and a `note` instead). Carriage-return progress redraws collapse to the last one.
- Every line goes through `scrub()`, which removes githost-mcp's own configured tokens,
  URL userinfo, `Authorization` values and vendor-prefixed tokens (see
  [Credential shapes](security.md#credential-isolation)). Other credentials a pipeline prints
  (unmasked environment values, unprefixed third-party tokens) pass through, so treat log text as sensitive and don't
  paste it into public PRs or issues. See [Credential isolation](security.md#credential-isolation).
- Log text and the `grep` string are never written to the audit trail or the app log.

`woodpecker_get_logs` with no `step_name` reads the first failed step, else the first
running step, else the first step, and says which in `selected_by`. A failed step defaults
to `tail`, anything else to `head`. A step name used in more than one workflow needs
`workflow`. A step that has not started returns its `state` and `lines: null`.

`github_actions get_job_log` reads one job's plain-text log. GitHub redirects that request
to a signed blob URL; githost-mcp checks the redirect host against an allowlist of Actions
log hosts and fetches it **without** the GitHub token. `github_actions list_jobs` gives the
job ids and their steps.

`gitea_commit_status(repo, ref)` and `github_commit_checks(repo, ref, annotations=False)`
answer "did CI pass on this commit". Woodpecker posts to Gitea as a commit status, so the
Gitea read covers it. With `annotations=True`, the GitHub read returns up to 50 annotations
from failed check runs, which is where GitHub puts readable failure text.


## Audit (1)

| Tool | What it does | Parameters | Returns |
|---|---|---|---|
| `audit_log_query` | Query the structured JSONL audit log. | none; optional `agent_id`, `tool`, `repo`, `since`, `limit`, `run_id`, `task_id`, `trace_id` | `entries` (each with `integrity`), `total_matched`, `sources_searched`, `integrity_summary`, `signing_key_configured` |

`audit_log_query` filters by agent, tool, repo, time range, or (0.19.0+) `run_id`, `task_id` or
`trace_id`. The audit trail itself is described in [Audit](audit.md).
