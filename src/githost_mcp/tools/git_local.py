"""Local git operations via gitpython (no subprocess)."""

from __future__ import annotations

import configparser
import contextlib
import ctypes
import errno
import os
import re
import selectors
import shutil
import stat
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

import git
import structlog

from .._providers.gitea_client import gitea_org_exists_sync
from .._providers.github_client import get_github, github_call
from ..audit import AuditCtx, audit_rejection, reject_enum
from ..bootstrap import (
    CLONE_PROVIDERS,
    checkout_origin,
    clone_args,
    clone_destination,
    clone_url,
    ensure_gitea_org,
    ensure_no_branch_for_denied_paths,
    ensure_owned,
    ensure_whole_tree_writer,
    first_bad_segment,
    occupied_message,
    raw_clone_destination,
    run_clone,
    symlinks_above_denied,
    tree_check_paths,
    validate_depth,
)
from ..config import get_config
from ..errors import (
    AlreadyExists,
    InvalidArgument,
    MissingArgument,
    NoSuchRemote,
    NotOwned,
    PathNotAllowed,
    ProtectedBranch,
    RepoNotFound,
)
from ..gitflags import evaluate_fetch, evaluate_push
from ..identity import (
    IDENTITY_AGENT,
    IDENTITY_AUTO,
    IDENTITY_PUBLIC,
    PROVENANCE_OWN,
    PROVENANCE_THIRD_PARTY,
    IdentityUndetermined,
    classify_fork_provenance,
    github_forge_owned_repos,
    resolve_ownership,
    resolve_public_identity,
)
from ..security import (
    RemoteUrlRejected,
    WriteGlobDenied,
    canonical_path,
    redact_url_credentials,
    scrub,
    url_host,
    validate_branch_name,
    validate_read_path,
    validate_remote_name,
    validate_remote_url,
    validate_tag_name,
    validate_write_globs,
    validate_write_path,
)

log = structlog.get_logger(__name__)


def _open_repo(repo_path: str, *, write: bool) -> git.Repo:
    """Open the repo at the canonical `repo_path` validation returned.

    `write` names the root set the caller validated `repo_path` against. The directories
    git will actually use are checked against the same set: a `.git` gitfile
    (`gitdir: <anywhere>`), `core.worktree` or an alternates file moves them away from
    `repo_path`, and the path check alone never sees that.
    """
    # expand_vars=False: GitPython runs os.path.expandvars() on the path by default, so
    # `<root>/$VAR` would pass validation as a literal path and then open wherever $VAR
    # points. Callers pass the canonical path validation returned; open exactly that.
    try:
        repo = git.Repo(repo_path, search_parent_directories=False, expand_vars=False)
    except git.InvalidGitRepositoryError:
        raise RepoNotFound(f"Not a git repository: {repo_path}") from None
    except git.NoSuchPathError:
        raise RepoNotFound(f"Path does not exist: {repo_path}") from None
    try:
        check_repo_dirs(repo, repo_path, write=write)
    except BaseException:
        repo.close()
        raise
    return repo


# git itself stops following alternates five levels down; a list this long is refused.
MAX_ALTERNATES = 64
# An alternates file is a few short paths; anything larger is refused unread.
MAX_ALTERNATES_BYTES = 64 * 1024
# C0 controls, DEL, C1 controls and the Unicode line/paragraph separators: str.splitlines()
# breaks on several of these and git doesn't, so an entry holding one is refused.
_ALTERNATES_BAD_CHAR = re.compile("[\x00-\x1f\x7f-\x9f\u2028\u2029]")


def _read_alternates(store: str) -> str | None:
    """The `info/alternates` file of object store `store`, or None when there is none.

    It sits in a directory the caller can write, so `info` and the file are opened
    beneath the store's real path without following a link and without blocking, the
    file is checked to be a regular file on the open fd, and read only up to
    MAX_ALTERNATES_BYTES: a link, a FIFO or a device is refused rather than read
    through, hung on or read into memory.
    """
    nofollow = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        store_fd = os.open(os.path.realpath(store), os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    except FileNotFoundError:
        return None
    except OSError as e:
        raise PathNotAllowed(f"cannot open an object store: {type(e).__name__}") from None
    try:
        info_fd = os.open("info", nofollow | os.O_DIRECTORY, dir_fd=store_fd)
    except FileNotFoundError:
        return None
    except OSError as e:
        raise PathNotAllowed(f"cannot open an alternates file: {type(e).__name__}") from None
    finally:
        os.close(store_fd)
    try:
        fd = os.open("alternates", nofollow | os.O_NONBLOCK, dir_fd=info_fd)
    except FileNotFoundError:
        return None
    except OSError as e:
        raise PathNotAllowed(f"cannot open an alternates file: {type(e).__name__}") from None
    finally:
        os.close(info_fd)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise PathNotAllowed("an alternates file is not a regular file; refusing")
        data = os.read(fd, MAX_ALTERNATES_BYTES + 1)
    finally:
        os.close(fd)
    if len(data) > MAX_ALTERNATES_BYTES:
        raise PathNotAllowed(f"an alternates file is over {MAX_ALTERNATES_BYTES} bytes")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise PathNotAllowed("an alternates file is not UTF-8") from None


def _git_dirs(repo: git.Repo) -> dict[str, str]:
    """The git dir, common dir, object dir and work tree as git, not GitPython, resolves them.

    GitPython reads `core.worktree` only when the opened path is itself a git dir. git
    honours it (and `config.worktree` under extensions.worktreeConfig) from a normal
    checkout's `.git/config` too, so only git's own answer covers that layout.
    """
    git_dir, common_dir, objects, bare = repo.git.rev_parse(
        "--path-format=absolute",
        "--git-dir",
        "--git-common-dir",
        "--git-path",
        "objects",
        "--is-bare-repository",
    ).split("\n")
    dirs = {"git dir": git_dir, "common dir": common_dir, "object dir": objects}
    if bare != "true":
        # Fails when git has no work tree to use, and then no later command touches one.
        with contextlib.suppress(git.GitCommandError):
            dirs["work tree"] = repo.git.rev_parse("--show-toplevel")
    return dirs


def _check_alternates(objects: str, check_one) -> None:
    """Pass every object store git borrows from through `objects/info/alternates`,
    recursively, to `check_one`, which raises to refuse it.

    The caller checks `objects` itself first; each later store is checked before its own
    alternates file is opened, and `info/alternates` is opened beneath a store's real
    path without following a link, so the walk never reads under a directory outside
    the roots. Lines are split on `\\n` only, as git splits them, and an entry holding
    any other control or line-break character is refused. A C-quoted entry (git's form
    for a path with a newline or a leading quote) is refused, not unquoted. Relative
    entries are relative to the object dir that lists them, and resolved by the OS as git
    leaves them (git 2.47 doesn't collapse `..` by text first).
    """
    found: list[str] = []
    seen = {os.path.realpath(objects)}
    pending = [objects]
    while pending:
        current = pending.pop()
        text = _read_alternates(current)
        if text is None:
            continue
        for line in text.split("\n"):
            if not line or line.startswith("#"):
                continue
            if line.startswith('"'):
                raise PathNotAllowed("an alternates entry is quoted; refusing")
            if _ALTERNATES_BAD_CHAR.search(line):
                raise PathNotAllowed(
                    "an alternates entry holds a control or line-break character; refusing"
                )
            path = os.path.realpath(os.path.join(current, line))
            if path in seen:
                continue
            seen.add(path)
            found.append(path)
            if len(found) > MAX_ALTERNATES:
                raise PathNotAllowed(f"more than {MAX_ALTERNATES} alternate object stores")
            check_one(path)
            pending.append(path)


def check_repo_dirs(repo: git.Repo, repo_path: str, *, write: bool) -> None:
    """Refuse a repo when a directory git uses is outside the caller's roots.

    Checks the git dir, common dir, work tree and object dir as GitPython reports them
    (the object dir before anything under it is read), the same four as git itself
    resolves them, and every alternate object store. The refusal names `repo_path` and
    the directory's label, never the outside path.

    Assumes no concurrent writer: git re-reads the `.git` file, `core.worktree` and the
    alternates on every later call, so a process that can write the checkout (the same
    uid, today) can repoint them between this check and the operation. It stops a
    redirect planted beforehand.
    """
    kind = "write" if write else "read"
    validate = validate_write_path if write else validate_read_path

    def check(dirs) -> None:
        for label, path in dirs:
            try:
                validate(str(path))
            except PathNotAllowed:
                raise PathNotAllowed(
                    f"Refusing {repo_path}: its {label} is outside the allowed {kind} roots"
                ) from None

    def check_alternate(path: str) -> None:
        check([("alternate object store", path)])

    # GitPython's view first: git runs with its cwd in GitPython's work tree, so that
    # has to be inside the roots before git is asked anything.
    dirs = [("git dir", repo.git_dir), ("common dir", repo.common_dir)]
    if repo.working_tree_dir is not None:
        dirs.append(("work tree", repo.working_tree_dir))
    check(dirs)
    # The alternates too, before any git runs: git can read them while it sets up, and a
    # planted FIFO or device there would hang or exhaust it before this check refused.
    objects = os.path.join(repo.common_dir, "objects")
    check([("object dir", objects)])
    _check_alternates(objects, check_alternate)
    try:
        resolved = _git_dirs(repo)
    except (git.GitCommandError, ValueError):
        raise PathNotAllowed(
            f"Refusing {repo_path}: git could not report its directories"
        ) from None
    check(resolved.items())
    if os.path.realpath(resolved["object dir"]) != os.path.realpath(objects):
        _check_alternates(resolved["object dir"], check_alternate)


def _staged_paths(repo: git.Repo) -> list[str]:
    """Every path currently staged for the next commit.

    Mirrors git_add's own HEAD-validity fallback: before the first commit there is no
    HEAD to diff against, so every index entry is staged by definition. Used to
    enforce write_globs at commit time against what is actually staged, not just what
    the most recent git_add call named — git_commit commits whatever is staged
    regardless of what staged it.
    """
    if repo.head.is_valid():
        return [item.a_path for item in repo.index.diff("HEAD")]
    return [path for path, _stage in repo.index.entries]


def _gitea_host(gitea_url: str) -> str:
    """Host portion of the configured Gitea URL, or '' if none is configured."""
    if not gitea_url:
        return ""
    return urlsplit(gitea_url).hostname or ""


# Patch bytes git_diff reads from git across all files, and the files it lists.
MAX_DIFF_CHARS = 200_000
MAX_DIFF_FILES = 1_000
# Seconds a per-file `git diff` gets, from start to exit, before it is killed.
DIFF_TIMEOUT_S = 30

# No external diff drivers or textconv filters: both run commands named in git config.
_DIFF_ARGS = ["--no-color", "--no-ext-diff", "--no-textconv", "--full-index", "-M"]


def _change_type(d) -> str:
    if d.new_file:
        return "A"
    if d.deleted_file:
        return "D"
    if d.renamed_file:
        return "R"
    return "M"


def _bounded_patch(repo: git.Repo, args: list[str], limit: int) -> tuple[bytes, bool]:
    """At most `limit` bytes of `git diff <args>`, and whether git had more.

    git is stopped once the limit is read, so a large change costs at most the limit in
    memory, not the whole patch. When git ran to the end, a non-zero exit raises
    GitCommandError: a failed read is an error, never an empty patch. stderr is read
    alongside stdout and thrown away, so git never blocks on a full stderr pipe (a
    repository's invalid `.gitattributes` lines each print a warning, audit R3-01). Once
    stdout has ended, the call waits for git to exit, not for stderr to close, which a
    child git started may hold. git that hasn't exited within DIFF_TIMEOUT_S of starting
    is killed, and that is an error too.
    """
    proc = repo.git.diff(*args, as_process=True)
    p = proc.proc
    deadline = time.monotonic() + DIFF_TIMEOUT_S
    out = bytearray()
    cut = False
    status = None
    sel = selectors.DefaultSelector()
    try:
        sel.register(p.stdout, selectors.EVENT_READ)
        sel.register(p.stderr, selectors.EVENT_READ)
        while not cut:
            stdout_open = p.stdout in (k.fileobj for k in sel.get_map().values())
            if not stdout_open:
                status = p.poll()
                if status is not None:
                    break
            left = deadline - time.monotonic()
            if left <= 0:
                break
            if not sel.get_map():
                # Both pipes ended but git hasn't exited yet.
                with contextlib.suppress(subprocess.TimeoutExpired):
                    status = p.wait(timeout=left)
                break
            # A short wait once stdout has ended, so git's exit is noticed while a child
            # it started still holds stderr open.
            for key, _ in sel.select(left if stdout_open else min(left, 0.05)):
                chunk = os.read(key.fd, 65536)
                if not chunk:
                    sel.unregister(key.fileobj)
                elif key.fileobj is p.stdout:
                    out += chunk
                    cut = len(out) > limit
    finally:
        sel.close()
        if status is None:
            p.kill()
            p.wait()
        p.stdout.close()
        p.stderr.close()
    if not cut and status != 0:
        raise git.GitCommandError(["git", "diff", *args], "killed" if status is None else status)
    return bytes(out[:limit]), cut


def diff_patches(repo: git.Repo, diffs, mode: list[str]) -> tuple[list[dict], bool]:
    """One entry for each of the first MAX_DIFF_FILES changed files, with at most
    MAX_DIFF_CHARS of patch text in total.

    `diffs` are GitPython's patch-less entries. Each file's patch is read from git on its
    own, only while budget is left, so git never produces more than the cap. Returns
    `(patches, truncated)`: `truncated` says a file was left out or a patch was cut or
    emptied at the cap.
    """
    patches: list[dict] = []
    budget = MAX_DIFF_CHARS
    truncated = False
    for i, d in enumerate(diffs):
        if i == MAX_DIFF_FILES:
            truncated = True
            break
        text = ""
        if budget > 0:
            paths = dict.fromkeys(p for p in (d.a_path, d.b_path) if p)
            raw, cut = _bounded_patch(
                repo, [*_DIFF_ARGS, *mode, "--", *(f":(literal){p}" for p in paths)], budget
            )
            truncated = truncated or cut
            budget -= len(raw)
            text = raw.decode("utf-8", errors="replace")
        else:
            truncated = True
        patches.append({"file": d.b_path or d.a_path, "change_type": _change_type(d), "diff": text})
    return patches, truncated


_ABBREV_SHA_RE = re.compile(r"[0-9a-f]{4,40}")


def _head_sha(repo: git.Repo) -> str | None:
    """Full sha HEAD points at, or None (unborn branch)."""
    try:
        return repo.head.commit.hexsha
    except Exception:
        return None


def _head_ref(repo: git.Repo) -> str:
    """The checked-out branch name, or 'HEAD' when detached."""
    try:
        return "HEAD" if repo.head.is_detached else repo.active_branch.name
    except Exception:
        return "HEAD"


def _resolve_sha(repo: git.Repo, abbrev: str | None) -> str | None:
    """Expand a PushInfo's abbreviated sha to the full one when the object is local."""
    if not abbrev or not _ABBREV_SHA_RE.fullmatch(abbrev):
        return None
    try:
        return repo.commit(abbrev).hexsha
    except Exception:
        return abbrev


def push_effect_fields(
    repo: git.Repo, push_info, new_sha: str | None, ref: str | None = None
) -> dict:
    """`created`/`old_sha` and `forced` for a push effect, read from the PushInfo list.

    A new branch has no old sha (`created: true`); an up-to-date push did not move the ref
    (old == new). Otherwise the old sha comes from the porcelain line, which GitPython
    keeps abbreviated; it is expanded when the object exists locally.

    With `ref`, only the PushInfo for `refs/heads/<ref>` counts: a tag pushed alongside
    (push.followTags) would otherwise mark the branch `created` and drop its old sha. If
    no PushInfo names the ref, every one is used, as before, but the fields may then
    describe another ref: `ref_matched: None` is added, so AuditCtx names it in
    `effect_incomplete`, and a warning is logged (#1434 R2-01).
    """
    infos = list(push_info)
    unmatched = False
    if ref is not None:
        wanted = f"refs/heads/{ref}"
        matching = [i for i in infos if getattr(i, "remote_ref_string", None) == wanted]
        if matching:
            infos = matching
        else:
            unmatched = True
            log.warning("push_effect_ref_unmatched", ref=ref, infos=len(infos))
    created = forced = up_to_date = False
    old: str | None = None
    for info in infos:
        flags = info.flags
        forced = forced or bool(flags & git.remote.PushInfo.FORCED_UPDATE)
        created = created or bool(
            flags & (git.remote.PushInfo.NEW_HEAD | git.remote.PushInfo.NEW_TAG)
        )
        up_to_date = up_to_date or bool(flags & git.remote.PushInfo.UP_TO_DATE)
        # Private GitPython attribute (git/remote.py PushInfo.__init__): the public
        # `old_commit` resolves a Commit object and raises when it is not local.
        # test_effects.py::test_pushinfo_private_old_sha_attr_exists fails if it is renamed.
        old = old or _resolve_sha(repo, getattr(info, "_old_commit_sha", None))
    fields: dict = {"forced": forced}
    if created:
        fields["created"] = True
    elif up_to_date:
        fields["old_sha"] = new_sha
    else:
        fields["old_sha"] = old
    if unmatched:
        fields["ref_matched"] = None
    return fields


_RENAME_NOREPLACE = 1
_AT_FDCWD = -100


def rename_noreplace(src: str, dst: str) -> None:
    """rename(2) that refuses an existing `dst`, even an empty directory or a symlink.

    Plain os.rename replaces an empty directory silently, so a `dest` created between the
    existence check and the rename would be overwritten. renameat2(RENAME_NOREPLACE) is
    atomic. Where the kernel or filesystem does not offer it, the fallback checks and
    renames, which leaves a window, and logs that it did.
    """
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        renameat2 = libc.renameat2
    except (OSError, AttributeError):
        renameat2 = None
    if renameat2 is not None:
        renameat2.argtypes = [
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_uint,
        ]
        rc = renameat2(_AT_FDCWD, os.fsencode(src), _AT_FDCWD, os.fsencode(dst), _RENAME_NOREPLACE)
        if rc == 0:
            return
        err = ctypes.get_errno()
        if err == errno.EEXIST:
            raise AlreadyExists(f"{dst} already exists")
        if err not in (errno.ENOSYS, errno.EINVAL):
            raise OSError(err, os.strerror(err), dst)
    log.warning("rename_noreplace_unavailable", dst=dst)
    if os.path.lexists(dst):
        raise AlreadyExists(f"{dst} already exists")
    os.rename(src, dst)


def _refspec_capture(pattern: str, ref: str) -> str | None:
    """What one refspec side's `*` matches in `ref` ("" for an exact match), or None."""
    if "*" not in pattern:
        return "" if pattern == ref else None
    prefix, _, suffix = pattern.partition("*")
    if len(ref) < len(prefix) + len(suffix):
        return None
    if not (ref.startswith(prefix) and ref.endswith(suffix)):
        return None
    return ref[len(prefix) : len(ref) - len(suffix)]


def tracking_ref(repo: git.Repo, remote: str, branch: str) -> str | None:
    """The ref the remote's fetch refspecs map `refs/heads/<branch>` to, or None.

    git push updates a remote-tracking ref only through this mapping. A refspec that
    excludes the branch (or a negative `^` refspec matching it) leaves whatever ref a
    plain name lookup would find stale (vikunja#1450 CR-17).
    """
    ref = f"refs/heads/{branch}"
    try:
        specs = repo.config_reader().get_values(f'remote "{remote}"', "fetch")
    # GitPython raises KeyError for a missing section or option here.
    except (KeyError, configparser.NoSectionError, configparser.NoOptionError):
        return None
    mapped = None
    for spec in map(str, specs):
        if spec.startswith("^"):
            if _refspec_capture(spec[1:], ref) is not None:
                return None
            continue
        src, sep, dst = spec.lstrip("+").partition(":")
        capture = _refspec_capture(src, ref) if sep and dst else None
        if mapped is None and capture is not None:
            mapped = dst.replace("*", capture, 1)
    return mapped


def sent_sha(repo: git.Repo, remote: str, branch: str, captured: str) -> str | None:
    """The sha a successful push actually sent: the remote-tracking ref git just updated.

    `captured` is read before the push, but git resolves `refs/heads/<branch>` itself when
    it runs, so a concurrent commit in that window was pushed while the captured sha was
    reported (CodeRabbit CR-11, p4; probed). git updates the tracking ref its fetch
    refspec maps the branch to, to the value it pushed, so that is the answer. With no
    such mapping the tracking ref was not updated and nothing local records what was
    sent: None, which the effect record names as incomplete.
    """
    dst = tracking_ref(repo, remote, branch)
    if dst is None:
        log.warning("push_sent_sha_unknown", remote=remote, branch=branch)
        return None
    try:
        sha = git.Reference(repo, dst).commit.hexsha
    except Exception:
        return None
    if sha != captured:
        log.warning("push_sent_a_moved_ref", remote=remote, branch=branch)
    return sha


def lease_unchecked(push_info, branch: str) -> bool:
    """True when the push of `refs/heads/<branch>` was up to date, so git skipped the lease."""
    wanted = f"refs/heads/{branch}"
    return any(
        getattr(i, "remote_ref_string", None) == wanted
        and bool(i.flags & git.remote.PushInfo.UP_TO_DATE)
        for i in push_info
    )


def commit_effect_fields(commit) -> dict:
    """`sha`, `parent_sha` (absent on a root commit, with `root: true`) and a file count.

    A merge commit also records every parent, first parent first, as `merge_parents`.
    The count only: commit messages and file names never go in an effect record.
    """
    fields: dict = {"sha": commit.hexsha}
    parents = list(commit.parents)
    if parents:
        fields["parent_sha"] = parents[0].hexsha
        if len(parents) > 1:
            fields["merge_parents"] = [p.hexsha for p in parents]
    else:
        fields["root"] = True
    try:
        fields["files_changed"] = len(commit.stats.files)
    except Exception:
        fields["files_changed"] = None
    return fields


# The files `git commit` removes when it concludes a merge (builtin/commit.c,
# remove_merge_branch_state). AUTO_MERGE is git 2.42+; unlinking a missing one is a no-op.
_MERGE_STATE_FILES = ("MERGE_HEAD", "MERGE_MSG", "MERGE_MODE", "MERGE_RR", "AUTO_MERGE")
_OBJECT_SHA_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


def merge_head_shas(repo: git.Repo) -> list[str]:
    """The shas in MERGE_HEAD, or [] when no merge is in progress.

    `repo.git_dir` is the per-worktree git directory, which is where a linked worktree
    keeps its MERGE_HEAD (not the common dir).
    """
    try:
        text = (Path(repo.git_dir) / "MERGE_HEAD").read_text(encoding="ascii")
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError):
        raise InvalidArgument("A merge is in progress but MERGE_HEAD is unreadable") from None
    shas = [line.strip() for line in text.splitlines() if line.strip()]
    if not shas or not all(_OBJECT_SHA_RE.fullmatch(s) for s in shas):
        raise InvalidArgument("A merge is in progress but MERGE_HEAD is malformed")
    return shas


def clear_merge_state(repo: git.Repo) -> None:
    """Remove the merge state, as `git commit` does once the merge commit exists."""
    for name in _MERGE_STATE_FILES:
        with contextlib.suppress(FileNotFoundError):
            (Path(repo.git_dir) / name).unlink()


_PROVENANCE_SECTION = "githost-mcp"
_PROVENANCE_KEY = "upstream-provenance"


def _read_cached_provenance(repo: git.Repo) -> str | None:
    try:
        value = repo.config_reader().get_value(_PROVENANCE_SECTION, _PROVENANCE_KEY, "")
    except Exception:
        return None
    return str(value) if value in (PROVENANCE_OWN, PROVENANCE_THIRD_PARTY) else None


def _write_cached_provenance(repo: git.Repo, verdict: str) -> None:
    try:
        with repo.config_writer() as cw:
            cw.set_value(_PROVENANCE_SECTION, _PROVENANCE_KEY, verdict)
    except Exception as e:  # a cache we cannot write is a slow path, not a failure
        log.warning("provenance_cache_write_failed", error=str(e))


def _lookup_fork_provenance(
    repo: git.Repo, full_names: list[str], forge_owners: list[str]
) -> str | None:
    """Ask GitHub whether any of these repos is a fork of one we do not own.

    Returns a PROVENANCE_* verdict, or None if it could not be determined — no
    token, no network, rate limited, repo not visible. Undetermined is deliberately
    not cached, so a transient failure does not pin the answer for the repo's life.

    Cached in the repo's own .git/config, so this costs one API call per repo rather
    than one per commit.
    """
    cached = _read_cached_provenance(repo)
    if cached:
        return cached
    try:
        gh = get_github()
        verdict = PROVENANCE_OWN
        for full_name in full_names:
            gh_repo = github_call(gh.get_repo, full_name)
            _remember_visibility(full_name, getattr(gh_repo, "private", None))
            parent = getattr(gh_repo, "parent", None)
            if (
                classify_fork_provenance(
                    full_name,
                    bool(getattr(gh_repo, "fork", False)),
                    parent.full_name if parent else None,
                    forge_owners,
                )
                == PROVENANCE_THIRD_PARTY
            ):
                verdict = PROVENANCE_THIRD_PARTY
                break
    except Exception as e:
        log.warning("fork_provenance_lookup_failed", repos=full_names, error=scrub(str(e)))
        return None
    _write_cached_provenance(repo, verdict)
    return verdict


# full_name (lowercased) -> True when the repo is private. Per process: visibility can
# change, and a restart re-reads it. Only a definite answer is kept.
_VISIBILITY_CACHE: dict[str, bool] = {}


def _remember_visibility(full_name: str, private) -> None:
    if isinstance(private, bool):
        _VISIBILITY_CACHE[full_name.lower()] = private


def _lookup_visibility(full_names: list[str]) -> tuple[list[str], list[str]]:
    """(public repos, repos whose visibility could not be determined) among these.

    GitHub's `private` flag, cached per process per repo (vikunja#609). A failed or
    non-boolean answer is undetermined and not cached.
    """
    public: list[str] = []
    unknown: list[str] = []
    gh = None
    for full_name in full_names:
        private = _VISIBILITY_CACHE.get(full_name.lower())
        if private is None:
            try:
                gh = gh or get_github()
                value = getattr(github_call(gh.get_repo, full_name), "private", None)
            except Exception as e:
                log.warning("visibility_lookup_failed", repo=full_name, error=scrub(str(e)))
                value = None
            _remember_visibility(full_name, value)
            private = value if isinstance(value, bool) else None
        if private is None:
            unknown.append(full_name)
        elif not private:
            public.append(full_name)
    return public, unknown


def _resolve_identity_mode(repo: git.Repo, requested: str, config) -> tuple[str, str]:
    """Return ``(mode, reason)`` for this commit — an explicit request, or the remotes."""
    if requested in (IDENTITY_AGENT, IDENTITY_PUBLIC):
        return requested, f"explicitly requested by caller (identity={requested})"
    if requested != IDENTITY_AUTO:
        raise InvalidArgument(f"Unknown identity '{requested}'; use auto, agent, or public")

    remote_urls = {r.name: r.url for r in repo.remotes}
    ownership = resolve_ownership(
        remote_urls, config.forge_owned_owners, _gitea_host(config.gitea_url)
    )
    if ownership.mode != IDENTITY_AGENT:
        return ownership.mode, ownership.reason

    # The remotes say forge-controlled. That is not yet an answer for a GitHub repo
    # under an account we own: our own project and our fork of someone else's are
    # indistinguishable from the remotes alone, and treating the fork as internal
    # writes the agent identity into a third-party PR (audit HIGH, 2026-08-11).
    candidates = github_forge_owned_repos(remote_urls, config.forge_owned_owners)
    if not candidates:
        return ownership.mode, ownership.reason

    provenance = _lookup_fork_provenance(repo, candidates, config.forge_owned_owners)
    if provenance == PROVENANCE_THIRD_PARTY:
        return IDENTITY_PUBLIC, f"fork of a repo we do not own: {', '.join(candidates)}"
    if provenance is None:
        # Undetermined resolves public: the cost is a missing agent-id trailer on an
        # internal repo, against leaking the agent identity into public history. The
        # audit log records the real acting agent either way, so this loses a
        # convenience, not accountability.
        return IDENTITY_PUBLIC, (
            "fork provenance could not be determined for "
            f"{', '.join(candidates)} — defaulting to the public identity"
        )
    # Ours, and not a fork: still public history if the repo is public (vikunja#609). The
    # agent identity goes only into private repos. Undetermined resolves public, for the
    # same reason as undetermined provenance above.
    public, unknown = _lookup_visibility(candidates)
    if public:
        return IDENTITY_PUBLIC, f"public repository: {', '.join(public)}"
    if unknown:
        return IDENTITY_PUBLIC, (
            f"visibility could not be determined for {', '.join(unknown)} — defaulting to "
            "the public identity"
        )
    return ownership.mode, (f"{ownership.reason}, not a fork of a repo we do not own, and private")


def _public_identity(repo: git.Repo, config) -> tuple[str, str]:
    """The public name/email to commit as, falling back to the repo's git config.

    The fallback is what makes this work with no new configuration: forge's global
    git config already carries the public identity, which is what the manual
    `git commit --amend --author=…` workaround reached for. resolve_public_identity
    refuses it if it turns out to be an agent identity after all.
    """
    name, email = config.git_public_name, config.git_public_email
    if not (name and email):
        try:
            reader = repo.config_reader()
            name = name or reader.get_value("user", "name", "")
            email = email or reader.get_value("user", "email", "")
        except Exception as e:  # a missing/unreadable git config is just an empty identity
            log.warning("public_identity_git_config_unreadable", error=str(e))
    return resolve_public_identity(str(name), str(email))


# ---------------------------------------------------------------------------
# Worktrees and lease pushes — guard logic lives here, outside the @mcp.tool bodies,
# so mutation testing can reach it (mutmut generates no mutants inside a decorated
# tool function).
# ---------------------------------------------------------------------------

WORKTREE_METHODS = frozenset({"add", "list", "remove"})
# fullmatch, not match: `$` also matches before a trailing newline.
_WORKTREE_NAME_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
_FULL_SHA_RE = re.compile(r"[0-9a-f]{40}")
# Refused by name before anything else runs, whatever the remote says its default is.
ALWAYS_PROTECTED_BRANCHES = frozenset({"main", "master"})


def validate_worktree_name(name: str | None) -> str:
    """Return `name` if it is a safe single path segment for a worktree directory."""
    if not name:
        raise MissingArgument("name is required for add and remove")
    if ".." in name or not _WORKTREE_NAME_RE.fullmatch(name):
        raise InvalidArgument(
            f"Invalid worktree name {name!r}: use 1-64 of [a-z0-9._-], starting with a "
            "letter or digit, and no '..'"
        )
    return name


def validate_ref_arg(argument: str, value: str) -> str:
    """Refuse a ref argument git would read as an option, or that cannot be a ref."""
    if value.startswith("-"):
        raise InvalidArgument(f"{argument} must not start with '-'")
    if not value or any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise InvalidArgument(f"{argument} must be a non-empty ref with no whitespace")
    return value


def validate_expected_sha(sha: str | None) -> str:
    """A lease needs the exact remote sha the caller last saw: 40 hex, nothing shorter.

    An abbreviated sha would make git resolve it locally, and a missing one makes
    `--force-with-lease` compare against the remote-tracking ref, which any `git fetch`
    silently moves — the lease would then protect nothing.
    """
    if not sha:
        raise MissingArgument("expected_sha is required: the full sha the remote branch is at")
    lowered = sha.lower()
    if not _FULL_SHA_RE.fullmatch(lowered):
        raise InvalidArgument(
            f"expected_sha must be a full 40-character hex sha, got {len(sha)} characters"
        )
    return lowered


def main_repo_name(repo: git.Repo) -> str:
    """Basename of the main checkout, also when `repo` is itself a linked worktree."""
    common = repo.git.rev_parse("--path-format=absolute", "--git-common-dir")
    return Path(common).parent.name


def worktree_destination(root: str, repo_name: str, name: str) -> str:
    """`<root>/<repo>-<name>`, canonical. Computed here, never taken from the caller."""
    return str(canonical_path(os.path.join(root, f"{repo_name}-{name}")))


def parse_worktree_porcelain(text: str) -> list[dict]:
    """Parse `git worktree list --porcelain` into one dict per worktree."""
    entries: list[dict] = []
    current: dict | None = None
    for line in text.splitlines():
        if not line.strip():
            current = None
            continue
        key, _, value = line.partition(" ")
        if key == "worktree":
            current = {"path": value, "head": None, "branch": None}
            entries.append(current)
        elif current is None:
            continue
        elif key == "HEAD":
            current["head"] = value
        elif key == "branch":
            current["branch"] = value.removeprefix("refs/heads/")
        elif key in ("bare", "detached", "locked", "prunable"):
            current[key] = value or True
    return entries


def remote_default_branch(repo: git.Repo, remote: str) -> str | None:
    """The remote's default branch: ask the remote, then fall back to `<remote>/HEAD`.

    Remote first because `git fetch` never updates the local `<remote>/HEAD` symref: after
    the remote renames its default branch, the local value names the old one, and a guard
    trusting it would let a force push through to the new default. The query is a
    read-only `ls-remote --symref`. The local symref is used only when the remote answered
    but named no symref (some servers omit it). If the remote cannot be asked at all, the
    answer is None, and callers protecting the default must refuse.
    """
    try:
        listing = repo.git.ls_remote("--symref", remote, "HEAD")
    except git.GitCommandError:
        # Fail closed (audit F-04): falling back to the local symref here would trust the
        # stale value on exactly the call where the remote could not confirm it.
        return None
    # "\n" only: a branch name may hold U+0085 or U+2028, which str.splitlines() breaks on
    # (audit R3-03).
    for line in listing.split("\n"):
        if line.startswith("ref: refs/heads/") and line.endswith("\tHEAD"):
            return line[len("ref: refs/heads/") : -len("\tHEAD")]
    local = repo.git.symbolic_ref(f"refs/remotes/{remote}/HEAD", with_exceptions=False).strip()
    prefix = f"refs/remotes/{remote}/"
    if local.startswith(prefix):
        return local[len(prefix) :]
    return None


def protected_branch_reason(branch: str, default_branch: str | None) -> str | None:
    """Why a force push to, or remote delete of, `branch` is refused; None when allowed."""
    if branch in ALWAYS_PROTECTED_BRANCHES:
        return f"'{branch}' is always protected from force pushes and remote deletes"
    if default_branch is not None and branch == default_branch:
        return f"'{branch}' is the remote's default branch"
    return None


def register(mcp) -> None:
    @mcp.tool
    def git_status(repo_path: str) -> dict:
        """Working tree status: staged, unstaged, and untracked files.

        Args:
            repo_path: Absolute path to the local git repository.
        """
        ac = AuditCtx("git_status", "local", repo_path, {"repo_path": repo_path})
        try:
            repo_path = validate_read_path(repo_path)
            repo = _open_repo(repo_path, write=False)
            staged = (
                [item.a_path for item in repo.index.diff("HEAD")] if repo.head.is_valid() else []
            )
            unstaged = [item.a_path for item in repo.index.diff(None)]
            untracked = repo.untracked_files
            result = {
                "repo": repo_path,
                "branch": repo.active_branch.name
                if not repo.head.is_detached
                else "HEAD (detached)",
                "staged": staged,
                "unstaged": unstaged,
                "untracked": list(untracked),
                "is_dirty": repo.is_dirty(untracked_files=True),
            }
            ac.finish("ok")
            return result
        except Exception as e:
            ac.finish(f"error:{type(e).__name__}", e)
            return {"error": scrub(str(e))}

    @mcp.tool
    def git_diff(repo_path: str, staged: bool = False, file_path: str | None = None) -> dict:
        """Show diff — staged or unstaged, optionally for a specific file.

        Args:
            repo_path: Absolute path to the local git repository.
            staged: If True, show staged diff (vs HEAD). Default False (unstaged).
            file_path: Optional file path to diff (relative to repo root).
        """
        ac = AuditCtx(
            "git_diff",
            "local",
            repo_path,
            {"repo_path": repo_path, "staged": staged, "file_path": file_path},
        )
        try:
            repo_path = validate_read_path(repo_path)
            repo = _open_repo(repo_path, write=False)
            # The file list only: diff_patches reads each patch from git within the cap.
            kwargs: dict = {"create_patch": False}
            if file_path:
                kwargs["paths"] = [file_path]
            if not staged:
                diffs = repo.index.diff(None, **kwargs)
            elif repo.head.is_valid():
                # HEAD -> index, not index.diff("HEAD"): GitPython runs that one reversed,
                # so a staged new file read as deleted and every patch came out inverted.
                diffs = repo.head.commit.diff(git.INDEX, **kwargs)
            else:
                # Unborn branch: everything staged is new, as in _staged_paths.
                diffs = repo.index.diff(git.NULL_TREE, **kwargs)
            # `git diff --cached` is HEAD -> index, and against an empty tree when unborn.
            patches, truncated = diff_patches(repo, diffs, ["--cached"] if staged else [])

            ac.finish("ok")
            return {
                "repo": repo_path,
                "staged": staged,
                "patches": patches,
                "truncated": truncated,
            }
        except Exception as e:
            ac.finish(f"error:{type(e).__name__}", e)
            return {"error": scrub(str(e))}

    @mcp.tool
    def git_log(repo_path: str, limit: int = 20, branch: str | None = None) -> dict:
        """Recent commit log with author, date, and message.

        Args:
            repo_path: Absolute path to the local git repository.
            limit: Max commits to return (default 20).
            branch: Branch or ref to log (default: active branch).
        """
        ac = AuditCtx("git_log", "local", repo_path, {"repo_path": repo_path, "limit": limit})
        try:
            repo_path = validate_read_path(repo_path)
            limit = min(limit, 200)
            repo = _open_repo(repo_path, write=False)
            # rev-list takes the ref before its `--`, so an option-shaped one is an option.
            ref = validate_ref_arg("branch", branch) if branch else repo.active_branch.name
            commits = []
            for c in repo.iter_commits(ref, max_count=limit):
                commits.append(
                    {
                        "sha": c.hexsha[:12],
                        "author": f"{c.author.name} <{c.author.email}>",
                        "date": c.authored_datetime.isoformat(),
                        "message": c.message.strip(),
                    }
                )
            ac.finish("ok")
            return {"repo": repo_path, "branch": ref, "commits": commits}
        except Exception as e:
            ac.finish(f"error:{type(e).__name__}", e)
            return {"error": scrub(str(e))}

    @mcp.tool
    def git_show(repo_path: str, ref: str) -> dict:
        """Inspect a specific commit or object.

        Args:
            repo_path: Absolute path to the local git repository.
            ref: Commit SHA, tag, or branch name to inspect.
        """
        ac = AuditCtx("git_show", "local", repo_path, {"repo_path": repo_path, "ref": ref})
        try:
            repo_path = validate_read_path(repo_path)
            repo = _open_repo(repo_path, write=False)
            commit = repo.commit(ref)
            # Build the whole result before finish("ok"): commit.stats runs git and can
            # raise, and a second finish() from the except path would be ignored.
            result = {
                "sha": commit.hexsha,
                "author": f"{commit.author.name} <{commit.author.email}>",
                "date": commit.authored_datetime.isoformat(),
                "message": commit.message.strip(),
                "stats": {
                    "files_changed": len(commit.stats.files),
                    "insertions": commit.stats.total["insertions"],
                    "deletions": commit.stats.total["deletions"],
                },
            }
            ac.finish("ok")
            return result
        except Exception as e:
            ac.finish(f"error:{type(e).__name__}", e)
            return {"error": scrub(str(e))}

    @mcp.tool
    def git_branch(
        repo_path: str,
        action: str = "list",
        branch_name: str | None = None,
        force: bool = False,
    ) -> dict:
        """List, create, or delete branches.

        'create' does not check the new branch out — it is `git branch`, not
        `git checkout -b`. The result carries `active_branch` so the caller can see
        which branch a following commit would land on; pair with git_checkout to
        switch.

        `force` applies to 'delete' only. Without it, deletion uses `git branch -d`
        semantics, which require the branch to be an ancestor of HEAD. **A
        squash-merged branch never is** — squash rewrites the work into one new
        commit and leaves the original tip unreachable — so an unforced delete fails
        for essentially every branch merged the way this fleet merges. Pass
        force=True once you know the work landed; the tool will not guess on your
        behalf, and the deleted tip stays recoverable from the reflog.

        This deletes the *local* branch only. The remote ref is a separate tool,
        git_branch_delete_remote.

        Args:
            repo_path: Absolute path to the local git repository.
            action: 'list', 'create', or 'delete'.
            branch_name: Branch name for create/delete actions.
            force: Delete even if not merged into HEAD ('delete' only, ignored
                otherwise). Required for squash-merged branches.
        """
        params = {
            "repo_path": repo_path,
            "action": action,
            "branch_name": branch_name,
            "force": force,
        }
        ac = AuditCtx("git_branch", "local", repo_path, params)
        try:
            if action == "list":
                repo_path = validate_read_path(repo_path)
            else:
                repo_path = validate_write_path(repo_path)
            repo = _open_repo(repo_path, write=action != "list")
            if action == "list":
                branches = [b.name for b in repo.branches]
                ac.finish("ok")
                return {"branches": branches, "active": repo.active_branch.name}
            elif action == "create":
                if not branch_name:
                    raise MissingArgument("branch_name required for create")
                head = repo.create_head(branch_name)
                ac.effect(name=branch_name, target_sha=head.commit.hexsha, action="create")
                ac.finish("ok")
                # `create` deliberately does NOT check out — `git branch` and
                # `git checkout -b` are different operations, and switching would
                # break callers that already pair this with git_checkout. Report
                # the branch the repo is actually on so the caller can see that a
                # following git_commit would land there, not on the new branch.
                return {
                    "created": branch_name,
                    "active_branch": repo.active_branch.name
                    if not repo.head.is_detached
                    else "HEAD (detached)",
                }
            elif action == "delete":
                if not branch_name:
                    raise MissingArgument("branch_name required for delete")
                # Captured before the delete: once the head is gone the sha is only
                # reachable from the reflog, and it is the one thing that makes a
                # forced delete recoverable.
                try:
                    deleted_sha = repo.heads[branch_name].commit.hexsha
                except (IndexError, KeyError):
                    deleted_sha = None
                repo.delete_head(branch_name, force=force)
                ac.effect(name=branch_name, target_sha=deleted_sha, action="delete")
                ac.finish("ok")
                return {
                    "deleted": branch_name,
                    "deleted_sha": deleted_sha,
                    "forced": force,
                }
            else:
                raise InvalidArgument(f"Unknown action '{action}'; use list, create, or delete")
        except Exception as e:
            ac.finish(f"error:{type(e).__name__}", e)
            return {"error": scrub(str(e))}

    @mcp.tool
    def git_branch_delete_remote(
        repo_path: str,
        branch_name: str,
        remote: str = "origin",
    ) -> dict:
        """Delete a branch on the remote (push a delete refspec).

        A separate tool rather than a `remote=` flag on git_branch, deliberately.
        Every scoped-mcp enforcement layer keys on the tool *name* and never on
        arguments — HITL matches tool_name by fnmatch, the proxy allow/denylist is
        exact-string set membership, and argument_filters is a single regex over a
        field list with no conjunction. As a parameter this would be ungateable:
        restricting it would mean denying git_branch outright and losing `list` and
        `create` with it. Do not fold it back in.

        Deleting a ref that is already absent is a no-op *at the git level* — git
        exits 0 and prints `[deleted]` for a branch that never existed. That would
        make a typo'd branch name indistinguishable from a real deletion, so this
        checks the remote first and reports `already_absent` instead of claiming a
        delete it did not perform. The result then carries neither `deleted` nor
        `error`: nothing was destroyed and nothing went wrong.

        Refused without any push: `main`, `master`, and the remote's default branch.

        Args:
            repo_path: Absolute path to the local git repository.
            branch_name: Branch to delete on the remote. Not the local branch —
                use git_branch(action='delete') for that.
            remote: Remote name (default: origin).
        """
        params = {"repo_path": repo_path, "branch_name": branch_name, "remote": remote}
        ac = AuditCtx("git_branch_delete_remote", "local", repo_path, params)
        try:
            repo_path = validate_write_path(repo_path)
            validate_remote_name(remote)
            validate_branch_name(branch_name)
            # The same refusal git_push_force_with_lease makes: by name before anything
            # touches the network, then against what the remote says its default is.
            if reason := protected_branch_reason(branch_name, None):
                raise ProtectedBranch(reason)
            repo = _open_repo(repo_path, write=True)
            if remote not in [r.name for r in repo.remotes]:
                raise NoSuchRemote(f"No such remote '{remote}' in {repo_path}")

            # Authoritative existence check against the remote itself. repo.remotes
            # [remote].refs is the local cache of remote-tracking refs and goes stale
            # the moment anyone else pushes; ls-remote is a live query.
            with ac.child("git.ls_remote", **{"githost.remote": remote}):
                listing = repo.git.ls_remote("--heads", remote, f"refs/heads/{branch_name}")
            if not listing.strip():
                ac.effect(remote=remote, ref=branch_name, action="already_absent")
                ac.finish("ok:already_absent")
                return {
                    "already_absent": True,
                    "branch": branch_name,
                    "remote": remote,
                    "note": (
                        f"'{branch_name}' is not present on {remote}; nothing was deleted. "
                        f"Check the branch name if you expected it to be there."
                    ),
                }
            deleted_sha = listing.split()[0]

            # Before the push, after the existence check: an absent branch is reported
            # as absent whatever its name.
            default = remote_default_branch(repo, remote)
            if default is None:
                raise ProtectedBranch(
                    f"could not determine {remote}'s default branch, so cannot rule out "
                    f"that '{branch_name}' is it; refusing"
                )
            if reason := protected_branch_reason(branch_name, default):
                raise ProtectedBranch(reason)

            try:
                with ac.child("git.push", **{"githost.remote": remote}):
                    push_info = repo.remotes[remote].push(refspec=f":refs/heads/{branch_name}")
            except git.GitCommandError as e:
                # A *rejected* delete lands here rather than in evaluate_push, and
                # that is a GitPython parsing limitation, not a choice. Git's
                # porcelain line for a denied deletion is
                # `!\t:refs/heads/<name>\t[remote rejected] (deletion prohibited)`.
                # Control character `!` means ERROR, so PushInfo._from_line does not
                # take its `flags & DELETED` branch (remote.py:230) and instead calls
                # Reference.from_path(repo, "") on the empty source side, which raises
                # ValueError. _get_push_info swallows that, is left with no parsed
                # lines, and re-raises the process error (`if not output: raise`).
                # So there is no PushInfo to evaluate — the rejection is only ever
                # visible as this exception. Answering the build plan's open question:
                # flag reporting is reliable for a *successful* delete and absent for
                # a rejected one.
                reason = scrub(str(e))
                log.warning(
                    "remote_branch_delete_rejected",
                    remote=remote,
                    branch=branch_name,
                    error=reason,
                )
                ac.finish("error:PushRejected", reason)
                # No "deleted" key on failure — a result carrying both would be
                # vikunja #265 in a new shape.
                return {
                    "error": f"delete of {remote}/{branch_name} failed: {reason}",
                    "remote": remote,
                    "branch": branch_name,
                }

            outcome = evaluate_push(push_info)
            if outcome.failed:
                # PushInfo.summary is the remote's raw text and can carry a
                # credential-bearing remote URL straight to the caller (SC-14);
                # evaluate_push has already scrubbed it.
                reason = outcome.summary or "delete rejected by remote"
                log.warning(
                    "remote_branch_delete_failed",
                    remote=remote,
                    branch=branch_name,
                    flags=outcome.flags,
                    summary=reason,
                )
                ac.finish("error:PushRejected", reason)
                return {
                    "error": f"delete of {remote}/{branch_name} failed: {reason}",
                    "remote": remote,
                    "branch": branch_name,
                    "flags": outcome.flags,
                    "summary": reason,
                }

            ac.effect(remote=remote, ref=branch_name, old_sha=deleted_sha, action="delete")
            ac.finish("ok")
            # deleted_sha is what the remote ref pointed at immediately before the
            # delete — the only handle left for recovering the branch, since the
            # remote keeps no reflog the caller can reach.
            return {
                "deleted": branch_name,
                "deleted_sha": deleted_sha,
                "remote": remote,
                "flags": outcome.flags,
            }
        except ProtectedBranch as e:
            ac.finish("denied:protected_branch", e)
            return {"error": scrub(str(e))}
        except Exception as e:
            ac.finish(f"error:{type(e).__name__}", e)
            return {"error": scrub(str(e))}

    @mcp.tool
    def git_checkout(repo_path: str, ref: str) -> dict:
        """Switch branch or detach to a commit/tag.

        Args:
            repo_path: Absolute path to the local git repository.
            ref: Branch name, tag, or commit SHA to check out.
        """
        ac = AuditCtx("git_checkout", "local", repo_path, {"repo_path": repo_path, "ref": ref})
        try:
            repo_path = validate_write_path(repo_path)
            validate_ref_arg("ref", ref)
            repo = _open_repo(repo_path, write=True)
            old_head = _head_sha(repo)
            with ac.child("git.checkout"):
                # `--` makes git read `ref` as a revision only. Without it, a ref that
                # names no revision but matches a file restores that file, discarding its
                # changes. A remote branch's short name still checks out (git's DWIM).
                repo.git.checkout(ref, "--")
            ac.effect(ref=ref, old_head=old_head, new_head=_head_sha(repo))
            ac.finish("ok")
            return {"checked_out": ref, "detached": repo.head.is_detached}
        except Exception as e:
            ac.finish(f"error:{type(e).__name__}", e)
            return {"error": scrub(str(e))}

    @mcp.tool
    def git_remote(
        repo_path: str,
        action: str = "list",
        name: str | None = None,
        url: str | None = None,
    ) -> dict:
        """List, add, or remove git remotes.

        Adding a remote is what makes the fork-and-contribute workflow possible
        without leaving this server: pair with github_fork, which returns the
        clone URL to pass here.

        Remote URLs must not embed credentials. A credential-bearing URL is
        refused outright rather than redacted — it would otherwise persist in
        .git/config and be used by every later fetch and push. Returned URLs have
        any pre-existing userinfo redacted, so a remote added out-of-band cannot
        leak a token through this tool.

        Args:
            repo_path: Absolute path to the local git repository.
            action: 'list', 'add', or 'remove'.
            name: Remote name (required for add/remove).
            url: Remote URL (required for add). http(s)/ssh/git or scp-style user@host:path.
        """
        params = {
            "repo_path": repo_path,
            "action": action,
            "name": name,
            # The URL reaches the audit log, so redact before it is recorded — an
            # add that is about to be refused for embedded credentials must not
            # write those credentials to the audit trail on its way out.
            "url": redact_url_credentials(url) if url else None,
        }
        ac = AuditCtx("git_remote", "local", repo_path, params)
        try:
            if action == "list":
                repo_path = validate_read_path(repo_path)
            else:
                repo_path = validate_write_path(repo_path)
            repo = _open_repo(repo_path, write=action != "list")

            if action == "list":
                remotes = [
                    {"name": r.name, "url": redact_url_credentials(r.url)} for r in repo.remotes
                ]
                ac.finish("ok")
                return {"repo": repo_path, "remotes": remotes}

            if action == "add":
                validate_remote_name(name)
                validate_remote_url(url)
                if name in [r.name for r in repo.remotes]:
                    raise ValueError(f"Remote '{name}' already exists")
                remote = repo.create_remote(name, url)
                ac.effect(name=name, action="add", host=url_host(url))
                ac.finish("ok")
                return {"added": remote.name, "url": redact_url_credentials(url)}

            if action == "remove":
                validate_remote_name(name)
                if name not in [r.name for r in repo.remotes]:
                    raise NoSuchRemote(f"No such remote: '{name}'")
                repo.delete_remote(name)
                ac.effect(name=name, action="remove")
                ac.finish("ok")
                return {"removed": name}

            raise InvalidArgument(f"Unknown action '{action}'; use list, add, or remove")
        except RemoteUrlRejected as e:
            ac.finish("denied:remote_url", e)
            return {"error": scrub(str(e))}
        except Exception as e:
            ac.finish(f"error:{type(e).__name__}", e)
            return {"error": scrub(str(e))}

    @mcp.tool
    def git_add(repo_path: str, paths: list[str]) -> dict:
        """Stage files or paths.

        Returns `staged`: every path staged after the call (what the next commit will
        include), not only the paths named here; a directory argument lists its files.

        Args:
            repo_path: Absolute path to the local git repository.
            paths: List of file or directory paths to stage (relative to repo root).
        """
        ac = AuditCtx("git_add", "local", repo_path, {"repo_path": repo_path, "paths": paths})
        try:
            repo_path = validate_write_path(repo_path)
            validate_write_globs(repo_path, paths)
            repo = _open_repo(repo_path, write=True)
            # Use git binary to stage files; repo.index.add(["."])  would recurse
            # into .git/ internals. The git binary skips .git/ by design. (GHOST-1)
            # Literal pathspecs: validate_write_globs checked these strings as paths, so git
            # must stage exactly those paths, not what a glob or `:(magic)` in one matches.
            with ac.child("git.add"), repo.git.custom_environment(GIT_LITERAL_PATHSPECS="1"):
                repo.git.add("--", *paths)
            # The whole staged set after the call, read from the index: on an unborn branch
            # this used to echo the caller's arguments, so `src/` counted as one path
            # however many files it staged (CodeRabbit CR-10, p4).
            staged = _staged_paths(repo)
            # A count, never the names: file names stay out of the effect record. It counts
            # everything staged, including paths staged before this call.
            ac.effect(paths_staged=len(staged))
            ac.finish("ok")
            return {"staged": staged}
        except WriteGlobDenied as e:
            ac.finish("denied:write_glob", e)
            return {"error": scrub(str(e))}
        except Exception as e:
            ac.finish(f"error:{type(e).__name__}", e)
            return {"error": scrub(str(e))}

    @mcp.tool
    def git_commit(repo_path: str, message: str, identity: str = "auto") -> dict:
        """Create a commit, choosing the commit identity from the repo's remotes.

        On a repo forge controls, the commit carries the acting agent's identity
        and an `agent-id:` trailer. On a repo with any third-party remote it
        carries the public identity and no trailer — that naming is of no use to
        an external maintainer and discloses forge's internal agent scheme into
        permanent public git history.

        This changes only what the commit object says. The audit entry records the
        real acting agent either way.

        Detection is by remote, not by a flag the caller has to remember: forgetting
        is how the existing contamination in TadMSTR/claudecodeui@e17739f7 happened.
        `identity` overrides it when needed.

        Args:
            repo_path: Absolute path to the local git repository.
            message: Commit message.
            identity: 'auto' (default, decide from remotes), 'agent', or 'public'.
        """
        ac = AuditCtx(
            "git_commit", "local", repo_path, {"repo_path": repo_path, "identity": identity}
        )
        try:
            repo_path = validate_write_path(repo_path)
            repo = _open_repo(repo_path, write=True)
            # Enforced against the staged set, not the paths a prior git_add call named —
            # git_commit commits whatever is staged regardless of what staged it, so
            # git_add-only enforcement would be bypassable via any other staging path.
            validate_write_globs(repo_path, _staged_paths(repo))
            config = get_config()
            mode, reason = _resolve_identity_mode(repo, identity, config)

            if mode == IDENTITY_PUBLIC:
                # No agent-id trailer: it means nothing to an external maintainer
                # and names forge's internal agents.
                full_message = message
                actor = git.Actor(*_public_identity(repo, config))
            else:
                agent_tag = (
                    f"\n\nagent-id: {config.agent_id}" if config.agent_id != "unknown" else ""
                )
                full_message = message + agent_tag
                actor = (
                    git.Actor(config.git_agent_name, config.git_agent_email)
                    if config.git_agent_name
                    else None
                )
            log.info("commit_identity_resolved", repo=repo_path, mode=mode, reason=reason)

            signing_key = config.git_signing_key
            with ac.child("git.commit"):
                if signing_key:
                    # gitpython uses -S with GPG key ID (not the key value). The git binary
                    # reads MERGE_HEAD and clears the merge state itself. The identity goes
                    # in the environment: after the subcommand, `-c` is `git commit
                    # --reedit-message`, so `commit -c user.name=…` always failed.
                    ident_env = (
                        {
                            "GIT_AUTHOR_NAME": actor.name,
                            "GIT_AUTHOR_EMAIL": actor.email,
                            "GIT_COMMITTER_NAME": actor.name,
                            "GIT_COMMITTER_EMAIL": actor.email,
                        }
                        if actor
                        else {}
                    )
                    with repo.git.custom_environment(**ident_env):
                        repo.git.commit("-S", f"--gpg-sign={signing_key}", "-m", full_message)
                    commit = repo.head.commit
                else:
                    kwargs = {"author": actor, "committer": actor} if actor else {}
                    # index.commit ignores MERGE_HEAD: without this a resolved merge became a
                    # one-parent commit and the merge state stayed behind (vikunja#1300).
                    merge_heads = merge_head_shas(repo)
                    if merge_heads:
                        kwargs["parent_commits"] = [
                            repo.head.commit,
                            *(repo.commit(sha) for sha in merge_heads),
                        ]
                    commit = repo.index.commit(full_message, **kwargs)
                    if merge_heads:
                        clear_merge_state(repo)

            ac.effect(**commit_effect_fields(commit))
            ac.finish("ok")
            return {
                "sha": commit.hexsha[:12],
                "message": message,
                "identity": mode,
                "identity_reason": reason,
                "author": f"{commit.author.name} <{commit.author.email}>",
            }
        except WriteGlobDenied as e:
            ac.finish("denied:write_glob", e)
            return {"error": scrub(str(e))}
        except IdentityUndetermined as e:
            ac.finish("denied:identity_undetermined", e)
            return {"error": scrub(str(e))}
        except Exception as e:
            ac.finish(f"error:{type(e).__name__}", e)
            return {"error": scrub(str(e))}

    @mcp.tool
    def git_push(
        repo_path: str,
        remote: str = "origin",
        branch: str | None = None,
    ) -> dict:
        """Push branch to remote.

        Returns `pushed_sha`, the full sha of the ref that was pushed. A push can
        succeed while carrying a branch that does not contain your latest commit —
        compare `pushed_sha` against local HEAD to confirm your work landed.

        `pushed_sha` is null when the push succeeded but the remote's fetch refspec does
        not map the branch to a remote-tracking ref, so nothing local records what was
        sent. That is not a failed push: confirm with `git ls-remote <remote> <branch>`
        instead.

        Args:
            repo_path: Absolute path to the local git repository.
            remote: Remote name (default: origin).
            branch: Branch to push (default: current branch).
        """
        params = {"repo_path": repo_path, "remote": remote, "branch": branch}
        ac = AuditCtx("git_push", "local", repo_path, params)
        try:
            repo_path = validate_write_path(repo_path)
            repo = _open_repo(repo_path, write=True)
            branch_name = branch or repo.active_branch.name
            # This verb is ungated, so it pushes one existing local branch to the
            # same-named remote branch and nothing else: never a refspec, a tag or
            # another ref namespace that would reach a gated or publishing effect.
            validate_remote_name(remote)
            validate_branch_name(branch_name)
            try:
                head = repo.heads[branch_name]
            except (IndexError, KeyError):
                raise InvalidArgument(
                    f"'{branch_name}' is not a local branch: git_push pushes local branches only"
                ) from None
            # Captured before the push only to flag a branch that moved during it;
            # sent_sha() reports what git actually pushed, or None when nothing maps it.
            pushed_sha = head.commit.hexsha
            refspec = f"refs/heads/{branch_name}:refs/heads/{branch_name}"
            with ac.child("git.push", **{"githost.remote": remote}):
                push_info = repo.remotes[remote].push(refspec)

            outcome = evaluate_push(push_info)
            decoded = outcome.flags

            if outcome.failed:
                # PushInfo.summary is the remote's raw text and can carry a
                # credential-bearing remote URL straight to the caller (SC-14).
                reason = outcome.summary or "push rejected by remote"
                log.warning(
                    "push_failed", remote=remote, branch=branch_name, flags=decoded, summary=reason
                )
                ac.finish("error:PushRejected", reason)
                # No "pushed" key on failure — a result carrying both would be the
                # same bug in a new shape.
                return {
                    "error": f"push to {remote}/{branch_name} failed: {reason}",
                    "remote": remote,
                    "branch": branch_name,
                    "flags": decoded,
                    "summary": reason,
                }

            pushed_sha = sent_sha(repo, remote, branch_name, pushed_sha)

            # Set upstream when it is missing: without it, the caller's natural
            # verification (`git rev-list @{u}..HEAD`) errors instead of confirming.
            upstream_set = False
            try:
                head = repo.heads[branch_name]
                if head.tracking_branch() is None:
                    head.set_tracking_branch(repo.remotes[remote].refs[branch_name])
                upstream_set = head.tracking_branch() is not None
            except Exception as e:  # never fail a good push over upstream bookkeeping
                log.warning("push_upstream_not_set", branch=branch_name, error=scrub(str(e)))

            ac.effect(
                remote=remote,
                ref=branch_name,
                new_sha=pushed_sha,
                lease=False,
                flags=decoded,
                **push_effect_fields(repo, push_info, pushed_sha, ref=branch_name),
            )
            ac.finish("ok")
            # pushed_sha is the full sha of the ref that was pushed. A push can
            # genuinely succeed while carrying a branch that does not contain the
            # caller's latest commit (vikunja #289, id 300) — comparing this against
            # local HEAD is the only way to tell. Full sha, to match `git ls-remote`;
            # None when no fetch refspec maps the branch (see the docstring).
            return {
                "pushed": branch_name,
                "pushed_sha": pushed_sha,
                "remote": remote,
                "flags": decoded,
                "upstream_set": upstream_set,
            }
        except Exception as e:
            ac.finish(f"error:{type(e).__name__}", e)
            return {"error": scrub(str(e))}

    @mcp.tool
    def git_pull(repo_path: str, remote: str = "origin") -> dict:
        """Pull from remote.

        Args:
            repo_path: Absolute path to the local git repository.
            remote: Remote name (default: origin).
        """
        ac = AuditCtx("git_pull", "local", repo_path, {"repo_path": repo_path, "remote": remote})
        try:
            repo_path = validate_write_path(repo_path)
            validate_remote_name(remote)
            repo = _open_repo(repo_path, write=True)
            old_head = _head_sha(repo)
            with ac.child("git.pull", **{"githost.remote": remote}):
                outcome = evaluate_fetch(repo.remotes[remote].pull())

            if outcome.failed:
                # FetchInfo.note is the remote's text and can carry a
                # credential-bearing URL straight to the caller (SC-14) — it is
                # scrubbed by evaluate_fetch.
                reason = outcome.summary or "pull rejected by remote"
                log.warning("pull_failed", remote=remote, flags=outcome.flags, note=reason)
                ac.finish("error:FetchRejected", reason)
                # No success-shaped key alongside the error.
                return {
                    "error": f"pull from {remote} failed: {reason}",
                    "remote": remote,
                    "flags": outcome.flags,
                    "note": reason,
                }

            ac.effect(ref=_head_ref(repo), old_head=old_head, new_head=_head_sha(repo))
            ac.finish("ok")
            result = {"remote": remote, "flags": outcome.flags}
            if outcome.summary:
                result["note"] = outcome.summary
            return result
        except Exception as e:
            ac.finish(f"error:{type(e).__name__}", e)
            return {"error": scrub(str(e))}

    @mcp.tool
    def git_tag(
        repo_path: str,
        tag_name: str,
        message: str | None = None,
        push: bool = False,
        remote: str = "origin",
    ) -> dict:
        """Create an annotated tag and optionally push it.

        Args:
            repo_path: Absolute path to the local git repository.
            tag_name: Tag name (e.g. 'v1.2.3').
            message: Tag annotation message (defaults to tag name).
            push: If True, push the tag to the remote.
            remote: Remote to push to (default: origin).
        """
        params = {"repo_path": repo_path, "tag_name": tag_name, "push": push, "remote": remote}
        ac = AuditCtx("git_tag", "local", repo_path, params)
        try:
            repo_path = validate_write_path(repo_path)
            validate_tag_name(tag_name)
            if push:
                validate_remote_name(remote)
            repo = _open_repo(repo_path, write=True)
            tag_msg = message or tag_name
            tag = repo.create_tag(tag_name, message=tag_msg)
            result = {"tag": tag_name, "sha": tag.commit.hexsha[:12]}
            if push:
                with ac.child("git.push", **{"githost.remote": remote}):
                    outcome = evaluate_push(
                        repo.remotes[remote].push(f"refs/tags/{tag_name}:refs/tags/{tag_name}")
                    )
                if outcome.failed:
                    reason = outcome.summary or "tag push rejected by remote"
                    log.warning(
                        "tag_push_failed",
                        remote=remote,
                        tag=tag_name,
                        flags=outcome.flags,
                        summary=reason,
                    )
                    ac.finish("error:PushRejected", reason)
                    # No "pushed" key on failure. The local tag exists by now, so
                    # the caller is left holding state the remote does not have —
                    # say so rather than making it infer that.
                    return {
                        "error": (
                            f"tag {tag_name} push to {remote} failed: {reason}. "
                            "The local tag was created and needs cleanup."
                        ),
                        "tag": tag_name,
                        "sha": tag.commit.hexsha[:12],
                        "remote": remote,
                        "flags": outcome.flags,
                        "summary": reason,
                        "local_tag_created": True,
                    }
                result["pushed"] = True
                result["flags"] = outcome.flags
            ac.effect(
                name=tag_name,
                target_sha=tag.commit.hexsha,
                action="create_and_push" if push else "create",
            )
            ac.finish("ok")
            return result
        except Exception as e:
            ac.finish(f"error:{type(e).__name__}", e)
            return {"error": scrub(str(e))}

    @mcp.tool
    def git_worktree(
        repo_path: str,
        method: str,
        name: str | None = None,
        branch: str | None = None,
        base: str | None = None,
    ) -> dict:
        """Create, list or remove scratch worktrees in the one sanctioned location.

        Use this for any work that must not disturb a repo's main checkout — some
        checkouts on forge are production trees and must stay on their default
        branch. Never create worktrees by hand under /tmp, ~/scratch or ~/worktrees:
        githost-mcp refuses writes there.

        The destination is computed, not chosen: `<worktree_root>/<repo>-<name>`.
        `add` returns it as `path` — run every later git_* call against that path.

        Methods:
          - add: create branch `branch` from `base` in a new worktree. `base` defaults
            to the remote default branch, freshly fetched from origin.
          - list: every worktree of the repo, with `under_worktree_root` marked.
          - remove: remove the worktree `name`. A worktree with uncommitted or
            untracked changes is refused, never forced. The branch is kept.

        Args:
            repo_path: Absolute path to the repository (its main checkout or any worktree).
            method: add | list | remove.
            name: Short name, [a-z0-9._-], 1-64 chars (add, remove).
            branch: New branch to create (add).
            base: Ref to branch from (add; default: origin's default branch).
        """
        if method not in WORKTREE_METHODS:
            return reject_enum(
                "git_worktree", "local", repo_path, "method", method, WORKTREE_METHODS
            )
        params = {
            "repo_path": repo_path,
            "method": method,
            "name": name,
            "branch": branch,
            "base": base,
        }
        ac = AuditCtx("git_worktree", "local", repo_path, params)
        try:
            config = get_config()
            root = str(canonical_path(config.worktree_root))
            if method == "list":
                repo_path = validate_read_path(repo_path)
                repo = _open_repo(repo_path, write=False)
                entries = parse_worktree_porcelain(repo.git.worktree("list", "--porcelain"))
                for entry in entries:
                    entry["under_worktree_root"] = Path(entry["path"]).is_relative_to(root)
                ac.finish("ok")
                return {"repo": repo_path, "worktree_root": root, "worktrees": entries}

            repo_path = validate_write_path(repo_path)
            validate_worktree_name(name)
            repo = _open_repo(repo_path, write=True)
            # Validated like any other write target: worktree_root is a location, not a
            # grant, so an agent whose write roots do not cover it is refused here.
            dest = validate_write_path(worktree_destination(root, main_repo_name(repo), name))

            if method == "add":
                if not branch:
                    raise MissingArgument("branch is required for add")
                validate_branch_name(branch)
                if os.path.lexists(dest):
                    raise InvalidArgument(
                        f"{dest} already exists. Pick another name, or remove the old worktree."
                    )
                if base is None:
                    default = remote_default_branch(repo, "origin")
                    if default is None:
                        raise MissingArgument(
                            "base is required: origin's default branch could not be determined"
                        )
                    # It came from the remote: a name starting with '-' would reach
                    # `git fetch` as an option.
                    validate_branch_name(default)
                    with ac.child("git.fetch", **{"githost.remote": "origin"}):
                        repo.git.fetch("origin", default)
                    base_ref = f"origin/{default}"
                else:
                    base_ref = validate_ref_arg("base", base)
                os.makedirs(root, exist_ok=True)
                with ac.child("git.worktree", **{"githost.op": "add"}):
                    repo.git.worktree("add", "-b", branch, "--", dest, base_ref)
                head_sha = _open_repo(dest, write=True).head.commit.hexsha
                ac.effect(path=dest, ref=branch, head_sha=head_sha, action="add")
                ac.finish("ok")
                return {
                    "path": dest,
                    "branch": branch,
                    "base": base_ref,
                    "head_sha": head_sha,
                    "note": "Use `path` as repo_path for every git_* call in this worktree.",
                }

            # remove — only a worktree this repo actually registered at that path.
            registered = {
                e["path"]
                for e in parse_worktree_porcelain(repo.git.worktree("list", "--porcelain"))
            }
            if dest not in registered:
                raise InvalidArgument(
                    f"No worktree named '{name}' for this repo (looked for {dest})"
                )
            # No --force: git refuses a worktree with modified or untracked files, and
            # its own message says so. A scratch tree is not ours to discard silently.
            with ac.child("git.worktree", **{"githost.op": "remove"}):
                repo.git.worktree("remove", dest)
                repo.git.worktree("prune")
            ac.effect(path=dest, action="remove")
            ac.finish("ok")
            return {"removed": dest, "note": "The worktree's branch was kept."}
        except Exception as e:
            ac.finish(f"error:{type(e).__name__}", e)
            return {"error": scrub(str(e))}

    @mcp.tool
    def git_push_force_with_lease(
        repo_path: str,
        branch: str,
        expected_sha: str,
        remote: str = "origin",
    ) -> dict:
        """Update a rebased branch on the remote, only if it is still where you last saw it.

        DESTRUCTIVE: replaces the remote branch's history. HITL gated. A separate tool
        rather than a flag on git_push because gating keys on the tool name.

        Always `--force-with-lease=<branch>:<expected_sha>`, never a bare `--force`: if
        anyone pushed to the branch after you read `expected_sha`, the push is refused
        and nothing is overwritten. Get the sha from `git_log`/`github_pr_get` before
        rebasing, not after a fetch.

        Refused without any push: `main`, `master`, and the remote's default branch.

        Args:
            repo_path: Absolute path to the local git repository.
            branch: Local branch to push to the same name on the remote.
            expected_sha: Full 40-char sha the remote branch must still point at.
            remote: Remote name (default: origin).
        """
        params = {
            "repo_path": repo_path,
            "branch": branch,
            "expected_sha": expected_sha,
            "remote": remote,
        }
        ac = AuditCtx("git_push_force_with_lease", "local", repo_path, params)
        try:
            repo_path = validate_write_path(repo_path)
            validate_remote_name(remote)
            validate_branch_name(branch)
            sha = validate_expected_sha(expected_sha)
            # By name first, before anything touches the network.
            if reason := protected_branch_reason(branch, None):
                raise ProtectedBranch(reason)
            repo = _open_repo(repo_path, write=True)
            if remote not in [r.name for r in repo.remotes]:
                raise NoSuchRemote(f"No such remote '{remote}' in {repo_path}")
            try:
                pushed_sha = repo.heads[branch].commit.hexsha
            except (IndexError, KeyError):
                raise InvalidArgument(f"No local branch '{branch}' to push") from None
            default = remote_default_branch(repo, remote)
            if default is None:
                raise ProtectedBranch(
                    f"could not determine {remote}'s default branch, so cannot rule out "
                    f"that '{branch}' is it; refusing"
                )
            if reason := protected_branch_reason(branch, default):
                raise ProtectedBranch(reason)

            try:
                with ac.child("git.push", **{"githost.remote": remote}):
                    push_info = repo.remotes[remote].push(
                        refspec=f"refs/heads/{branch}:refs/heads/{branch}",
                        force_with_lease=f"refs/heads/{branch}:{sha}",
                    )
            except git.GitCommandError as e:
                reason = scrub(str(e))
                ac.finish("error:PushRejected", reason)
                return {"error": f"push to {remote}/{branch} failed: {reason}"}

            outcome = evaluate_push(push_info)
            if outcome.failed:
                reason = outcome.summary or "push rejected by remote"
                log.warning("lease_push_failed", remote=remote, branch=branch, flags=outcome.flags)
                ac.finish("error:PushRejected", reason)
                error = f"push to {remote}/{branch} failed: {reason}"
                if "stale info" in reason:
                    error += (
                        f". The remote branch is no longer at {sha}: someone pushed after "
                        "you read it. Fetch, review their commits, and rebase again."
                    )
                return {
                    "error": error,
                    "remote": remote,
                    "branch": branch,
                    "flags": outcome.flags,
                    "summary": reason,
                }

            # Report what the push actually sent: the remote-tracking ref it updated, as
            # git_push does. The sha read before the push misreports if the local branch
            # moved in between. (A bare sha as the refspec source would pin it, but
            # GitPython cannot parse the push result for one.) With no refspec mapping the
            # branch, nothing records what was sent: None, named in effect_incomplete.
            captured = pushed_sha
            pushed_sha = sent_sha(repo, remote, branch, captured)
            # git answers "[up to date]" and exit 0 for a push that moves nothing without
            # checking the lease at all: a stale `expected_sha` passed (CodeRabbit CR-12,
            # p4; probed on git 2.47.3). Nothing moved, so there is nothing to replace, and
            # claiming `replaced_sha: <expected>` would be false. Up to date means the
            # remote equals the local branch, so the captured sha stands in for an
            # unmapped tracking ref.
            remote_at = pushed_sha or captured
            if lease_unchecked(push_info, branch) and remote_at != sha:
                reason = (
                    f"{remote}/{branch} is already at {remote_at}, not at expected_sha {sha}; "
                    "nothing was pushed and the lease was never checked. Fetch, and pass the "
                    "sha the remote branch is really at."
                )
                ac.finish("error:LeaseMismatch", reason)
                return {"error": reason, "remote": remote, "branch": branch, "flags": outcome.flags}
            # The lease guarantees the remote was at `sha` when the push landed.
            ac.effect(
                remote=remote,
                ref=branch,
                old_sha=sha,
                new_sha=pushed_sha,
                forced=push_effect_fields(repo, push_info, pushed_sha, ref=branch)["forced"],
                lease=True,
                flags=outcome.flags,
            )
            ac.finish("ok")
            return {
                "pushed": branch,
                "pushed_sha": pushed_sha,
                "replaced_sha": sha,
                "remote": remote,
                "flags": outcome.flags,
            }
        except ProtectedBranch as e:
            ac.finish("denied:protected_branch", e)
            return {"error": scrub(str(e))}
        except Exception as e:
            ac.finish(f"error:{type(e).__name__}", e)
            return {"error": scrub(str(e))}

    @mcp.tool
    def git_clone(
        provider: str,
        owner: str,
        repo: str,
        depth: int | None = None,
        branch: str | None = None,
    ) -> dict:
        """Clone a repo forge owns into its standard checkout location.

        Only repos whose owner forge controls: GitHub owners in forge_owned_owners,
        organizations on our Gitea. A fork is deliberately allowed: to work on an
        upstream, github_fork it and clone the fork. Cloning the upstream itself is an
        operator step.

        An agent whose grant denies some paths (write_globs_deny) cannot pass `branch`,
        and a clone whose tree contains a denied path is removed and refused.

        There is no url and no destination argument. The SSH URL is built from
        provider/owner/repo, and the path is computed:
          - github: ~/repos/personal/<repo>
          - gitea:  ~/repos/gitea/<owner>-<repo> (or <repo> if it starts with <owner>-)
        An existing destination is refused, never merged into. The result's `path`
        is where it landed; use it as repo_path from then on.

        Submodules are not cloned. A failed clone removes the directory it created.

        Args:
            provider: github | gitea.
            owner: Repo owner (GitHub user/org, or Gitea org).
            repo: Repo name, without '.git'.
            depth: Shallow-clone depth (positive integer). Default: full history.
            branch: Branch to check out. Default: the remote's default branch.
        """
        full_name = f"{owner}/{repo}"
        if provider not in CLONE_PROVIDERS:
            return reject_enum(
                "git_clone", "local", full_name, "provider", provider, CLONE_PROVIDERS
            )
        if bad := first_bad_segment((("owner", owner), ("repo", repo))):
            reason_class, argument, value, message = bad
            return audit_rejection(
                "git_clone",
                provider,
                full_name,
                reason_class,
                message,
                argument=argument,
                value=value,
            )
        config = get_config()
        gitea_host = _gitea_host(config.gitea_url)
        # Before anything touches the network or the filesystem.
        try:
            ensure_owned(provider, owner, config.forge_owned_owners, gitea_host)
        except NotOwned as e:
            return audit_rejection(
                "git_clone",
                provider,
                full_name,
                "not_owned",
                str(e),
                argument="owner",
                value=owner,
            )

        params = {"provider": provider, "repo": full_name, "depth": depth, "branch": branch}
        ac = AuditCtx("git_clone", provider, full_name, params)
        try:
            validate_depth(depth)
            if branch is not None:
                validate_branch_name(branch)
            dest = validate_write_path(clone_destination(provider, owner, repo))
            ensure_whole_tree_writer(dest, config.write_globs, config.allowlist_source)
            ensure_no_branch_for_denied_paths(branch, config.write_globs_deny)
            if provider == "gitea":
                ensure_gitea_org(owner, gitea_org_exists_sync(owner))
            raw = raw_clone_destination(provider, owner, repo)
            if os.path.lexists(raw) or os.path.lexists(dest):
                raise AlreadyExists(
                    occupied_message(dest, checkout_origin(raw), provider, owner, repo, gitea_host)
                )
            url = clone_url(provider, owner, repo, gitea_host)
            validate_remote_url(url)

            parent = os.path.dirname(dest)
            os.makedirs(parent, exist_ok=True)
            # Cloned into a fresh mkdtemp sibling, then renamed into place with
            # RENAME_NOREPLACE (vikunja#1228). mkdtemp creates the directory atomically
            # with a name nothing else knows, so there is no empty `dest` for a same-uid
            # process to swap for a symlink while git runs; and the rename refuses a `dest`
            # that appeared in the meantime. A failed clone removes only the temp directory.
            tmp = tempfile.mkdtemp(prefix=f".{os.path.basename(dest)}.clone-", dir=parent)
            # Everything up to reading the result back counts as the clone: if any of it
            # fails, the temp tree is removed, so a retry is not refused as "already exists".
            try:
                with ac.child("git.clone"):
                    run_clone(url, tmp, clone_args(depth, branch))
                cloned = _open_repo(tmp, write=True)
                # A clone writes every path of the tree, so a deny-scoped grant
                # (developer's manifests/**) is checked against all of them (audit F-03).
                listing = cloned.git.ls_files("-s", "-z")
                check = tree_check_paths(listing)
                try:
                    validate_write_globs(dest, list(check))
                except WriteGlobDenied as denied:
                    raise WriteGlobDenied(
                        dest,
                        sorted({check[p] for p in denied.denied_paths}),
                        config.allowlist_source,
                    ) from None
                if above := symlinks_above_denied(listing, config.write_globs_deny, tmp):
                    raise WriteGlobDenied(dest, above, config.allowlist_source)
                empty = not cloned.head.is_valid()
                # `branch` may name a tag, which git checks out detached.
                on_branch = not empty and not cloned.head.is_detached
                branch_name = cloned.active_branch.name if on_branch else None
                head_sha = None if empty else cloned.head.commit.hexsha
                cloned.close()
                # mkdtemp makes it 0700; a checkout is an ordinary directory.
                os.chmod(tmp, 0o755)
                rename_noreplace(tmp, dest)
            except BaseException:
                shutil.rmtree(tmp, ignore_errors=True)
                raise

            # The remote host only, never the URL.
            fields: dict = {"path": dest, "host": url_host(url)}
            if empty:
                fields["empty"] = True
            else:
                fields |= {"ref": branch_name or "HEAD", "head_sha": head_sha}
            ac.effect(**fields)
            ac.finish("ok")
            return {
                "path": dest,
                "provider": provider,
                "repo": full_name,
                "url": url,
                "branch": branch_name,
                "head_sha": head_sha,
                "empty": empty,
                "depth": depth,
                "note": "Use `path` as repo_path for every git_* call on this repo.",
            }
        except WriteGlobDenied as e:
            # The same result string git_add/git_commit write (CR-01).
            ac.finish("denied:write_glob", e)
            return {"error": scrub(str(e))}
        except NotOwned as e:
            # The same result string as the GitHub ownership refusal (round 2, R2-02).
            ac.finish("denied:not_owned", e)
            return {"error": scrub(str(e))}
        except Exception as e:
            ac.finish(f"error:{type(e).__name__}", e)
            return {"error": scrub(str(e))}
