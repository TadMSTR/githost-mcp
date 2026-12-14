"""Local git tools: caller strings never reach git as options, protected remote deletes,
the root check on the directories git actually uses, write-root refusals for every write
tool, git_diff patches and the pushed sha (githost-hardening-2026-12 part 1).

Every test drives a tool function, not the helper behind it: the defects this file pins
were helpers that existed and were tested while the tool skipped them.
"""

import contextlib
import json
import os
from pathlib import Path

import git
import pytest
import yaml

from githost_mcp.audit import init_logging
from githost_mcp.config import reset_config


def _git_env(monkeypatch):
    # CI runners have no global git identity.
    for var, value in (
        ("GIT_AUTHOR_NAME", "T"),
        ("GIT_AUTHOR_EMAIL", "t@t"),
        ("GIT_COMMITTER_NAME", "T"),
        ("GIT_COMMITTER_EMAIL", "t@t"),
    ):
        monkeypatch.setenv(var, value)


def _register():
    registered = {}

    class MockMCP:
        def tool(self, fn):
            registered[fn.__name__] = fn
            return fn

    from githost_mcp.tools.git_local import register

    register(MockMCP())
    return registered


def _audit(tmp_path, tool):
    lines = (tmp_path / "audit.jsonl").read_text().splitlines()
    return [e for e in map(json.loads, lines) if e.get("tool") == tool]


def _commit(repo: git.Repo, name: str, content: str) -> str:
    (Path(repo.working_tree_dir) / name).write_text(content)
    repo.index.add([name])
    return repo.index.commit(f"Add {name}").hexsha


@pytest.fixture()
def root(tmp_path, monkeypatch):
    root = tmp_path / "root"
    root.mkdir()
    monkeypatch.setenv("AUDIT_LOG_FILE", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("LOG_FILE", str(tmp_path / "app.log"))
    monkeypatch.setenv("AUDIT_SIGNING_KEY", "testsecret1234567890abcdef12345678")
    monkeypatch.setenv("ALLOWED_REPO_ROOTS", str(root))
    monkeypatch.setenv("GITHOST_WORKTREE_ROOT", str(root / "_worktrees"))
    monkeypatch.setenv("AGENT_ID", "test")
    _git_env(monkeypatch)
    reset_config()
    init_logging()
    return root


@pytest.fixture()
def remote(tmp_path, root):
    """A bare `origin` (default `main`, plus `feat`) and a clone of it inside the root."""
    origin = git.Repo.init(tmp_path / "origin.git", bare=True, initial_branch="main")
    seed = git.Repo.clone_from(origin.git_dir, tmp_path / "seed")
    _commit(seed, "file.txt", "hello\n")
    seed.git.push("origin", "HEAD:refs/heads/main")
    seed.git.checkout("-b", "feat")
    _commit(seed, "feat.txt", "feature\n")
    seed.git.push("origin", "feat")
    seed.git.tag("v1", "main")
    seed.git.push("origin", "v1")
    clone = git.Repo.clone_from(origin.git_dir, root / "proj")
    return {"origin": origin, "clone": clone, "path": str(root / "proj")}


@pytest.fixture()
def fns(root):
    return _register()


# ---------------------------------------------------------------------------
# Phase 1: argv
# ---------------------------------------------------------------------------


def test_git_checkout_option_shaped_ref_returns_no_line_of_the_file(fns, remote, tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("SECRET-LINE-ONE\nSECRET-LINE-TWO\n")

    result = fns["git_checkout"](remote["path"], ref=f"--pathspec-from-file={secret}")

    assert "error" in result, result
    assert "SECRET-LINE" not in json.dumps(result)
    assert "SECRET-LINE" not in (tmp_path / "audit.jsonl").read_text()
    [entry] = _audit(tmp_path, "git_checkout")
    assert entry["result"] == "error:InvalidArgument"


def test_git_checkout_force_flag_as_ref_keeps_uncommitted_work(fns, remote):
    path = remote["path"]
    with open(os.path.join(path, "file.txt"), "w") as f:
        f.write("uncommitted\n")

    result = fns["git_checkout"](path, ref="-f")

    assert "error" in result, result
    with open(os.path.join(path, "file.txt")) as f:
        assert f.read() == "uncommitted\n"


def test_git_checkout_ref_naming_a_file_does_not_restore_it(fns, remote):
    """Without `--`, git falls back to a pathspec and discards the file's changes."""
    path = remote["path"]
    with open(os.path.join(path, "file.txt"), "w") as f:
        f.write("uncommitted\n")

    result = fns["git_checkout"](path, ref="file.txt")

    assert "error" in result, result
    with open(os.path.join(path, "file.txt")) as f:
        assert f.read() == "uncommitted\n"


def test_git_checkout_still_checks_out_branch_tag_sha_and_remote_short_name(fns, remote):
    path = remote["path"]
    clone = remote["clone"]
    sha = clone.commit("origin/main").hexsha

    # `feat` exists only as origin/feat: git's DWIM creates the tracking branch.
    assert "feat" not in [h.name for h in clone.heads]
    assert fns["git_checkout"](path, ref="feat") == {"checked_out": "feat", "detached": False}
    assert clone.active_branch.name == "feat"

    assert fns["git_checkout"](path, ref="v1")["detached"] is True
    assert clone.head.commit.hexsha == sha

    assert fns["git_checkout"](path, ref=sha)["detached"] is True
    assert fns["git_checkout"](path, ref="main") == {"checked_out": "main", "detached": False}


def test_git_log_refuses_option_shaped_branch(fns, remote, tmp_path):
    out = tmp_path / "written-by-git"
    result = fns["git_log"](remote["path"], branch=f"--output={out}")
    assert "error" in result, result
    assert "must not start with '-'" in result["error"]
    assert not out.exists()


def test_git_worktree_add_refuses_option_shaped_base(fns, remote, root):
    result = fns["git_worktree"](
        remote["path"], method="add", name="x", branch="wt-branch", base="--no-checkout"
    )
    assert "error" in result, result
    assert "base must not start with '-'" in result["error"]
    assert not (root / "_worktrees" / "proj-x").exists()
    assert "wt-branch" not in [h.name for h in remote["clone"].heads]


def test_git_worktree_add_with_base_still_works(fns, remote, root):
    result = fns["git_worktree"](
        remote["path"], method="add", name="y", branch="wt-y", base="origin/feat"
    )
    assert "error" not in result, result
    assert (
        git.Repo(result["path"]).head.commit.hexsha == remote["clone"].commit("origin/feat").hexsha
    )


def _reason_classes(monkeypatch):
    calls = []
    monkeypatch.setattr("githost_mcp.audit.emit_tool_event_sync", lambda *a: calls.append(a))
    return calls


def _add_option_named_remote(remote, name):
    """A remote whose name git would read as an option, configured out of band.

    `git remote add` refuses such names, but .git/config is writable by anything running
    as the same uid, so the tool's own check is what stands between it and git's argv.
    """
    with remote["clone"].config_writer() as cw:
        cw.set_value(f'remote "{name}"', "url", remote["origin"].git_dir)
        cw.set_value(f'remote "{name}"', "fetch", f"+refs/heads/*:refs/remotes/{name}/*")
    assert name in [r.name for r in remote["clone"].remotes]


def test_git_push_refuses_option_shaped_remote_even_when_it_exists(fns, remote, monkeypatch):
    _add_option_named_remote(remote, "--mirror")
    calls = _reason_classes(monkeypatch)

    result = fns["git_push"](remote["path"], remote="--mirror", branch="main")

    assert "error" in result, result
    assert "remote name must not start with '-'" in result["error"]
    assert calls[-1][3] == "error:RemoteNameInvalid"
    assert calls[-1][5] == "remote_name_invalid"


def test_git_pull_refuses_option_shaped_remote_even_when_it_exists(fns, remote, monkeypatch):
    _add_option_named_remote(remote, "--upload-pack=touch")
    calls = _reason_classes(monkeypatch)

    result = fns["git_pull"](remote["path"], remote="--upload-pack=touch")

    assert "error" in result, result
    assert calls[-1][5] == "remote_name_invalid"


@pytest.fixture()
def writer(tmp_path, root, monkeypatch):
    """The writer grant shape: allow docs/**, deny **/AGENT_WORKSPACE.md."""
    policy = tmp_path / "workspace-policy.yml"
    policy.write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "roots": [{"path": str(root)}],
                "default_read": "all",
                "agents": {
                    "writer": {
                        "write_roots": [str(root)],
                        "write_globs": ["docs/**"],
                        "write_globs_deny": ["**/AGENT_WORKSPACE.md"],
                    }
                },
                "explicit_agents": {},
            }
        )
    )
    monkeypatch.delenv("ALLOWED_REPO_ROOTS", raising=False)
    monkeypatch.setenv("AGENT_ID", "writer")
    monkeypatch.setenv("WORKSPACE_POLICY_PATH", str(policy))
    reset_config()
    return _register()


@pytest.mark.parametrize(
    "spec", ["docs/AGENT_WORKSPACE.m[d]", "docs/AGENT_WORKSPACE.m?", "docs/*.md"]
)
def test_git_add_glob_shaped_path_does_not_stage_a_denied_file(writer, remote, spec):
    path = remote["path"]
    os.makedirs(os.path.join(path, "docs"))
    with open(os.path.join(path, "docs", "AGENT_WORKSPACE.md"), "w") as f:
        f.write("policy\n")

    result = writer["git_add"](path, [spec])

    staged = [p for p, _ in remote["clone"].index.entries]
    assert "docs/AGENT_WORKSPACE.md" not in staged, result
    assert "error" in result, result


def test_git_add_literal_path_inside_the_allow_glob_still_stages(writer, remote):
    path = remote["path"]
    os.makedirs(os.path.join(path, "docs"))
    with open(os.path.join(path, "docs", "guide.md"), "w") as f:
        f.write("guide\n")
    result = writer["git_add"](path, ["docs/guide.md"])
    assert result == {"staged": ["docs/guide.md"]}


# ---------------------------------------------------------------------------
# Phase 2: protected remote deletes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("branch", ["main", "master"])
def test_git_branch_delete_remote_refuses_always_protected_names(fns, remote, tmp_path, branch):
    remote["clone"].git.push("origin", f"origin/main:refs/heads/{branch}")
    before = {r.name: r.commit.hexsha for r in remote["origin"].heads}

    result = fns["git_branch_delete_remote"](remote["path"], branch)

    assert "error" in result, result
    assert "always protected" in result["error"]
    assert {r.name: r.commit.hexsha for r in remote["origin"].heads} == before
    assert _audit(tmp_path, "git_branch_delete_remote")[-1]["result"] == "denied:protected_branch"


@pytest.mark.parametrize("branch", ["main", "master"])
def test_git_branch_delete_remote_refuses_protected_names_before_the_network(
    fns, remote, tmp_path, branch
):
    """By name first: an unreachable remote still answers with the protected-branch refusal."""
    clone = remote["clone"]
    clone.delete_remote("origin")
    clone.create_remote("origin", "https://127.0.0.1:1/o/r.git")

    result = fns["git_branch_delete_remote"](remote["path"], branch)

    assert "always protected" in result.get("error", ""), result
    assert _audit(tmp_path, "git_branch_delete_remote")[-1]["result"] == "denied:protected_branch"


def test_git_branch_delete_remote_refuses_a_non_standard_remote_default(fns, remote, tmp_path):
    origin = remote["origin"]
    origin.git.branch("trunk", "main")
    origin.git.symbolic_ref("HEAD", "refs/heads/trunk")

    result = fns["git_branch_delete_remote"](remote["path"], "trunk")

    assert "error" in result, result
    assert "remote's default branch" in result["error"]
    assert "trunk" in [h.name for h in origin.heads]
    assert _audit(tmp_path, "git_branch_delete_remote")[-1]["result"] == "denied:protected_branch"


def test_git_branch_delete_remote_still_deletes_a_feature_branch(fns, remote):
    result = fns["git_branch_delete_remote"](remote["path"], "feat")
    assert result.get("deleted") == "feat", result
    assert "feat" not in [h.name for h in remote["origin"].heads]


def test_git_branch_delete_remote_refuses_when_the_default_is_unknown(fns, remote, monkeypatch):
    monkeypatch.setattr(
        "githost_mcp.tools.git_local.remote_default_branch", lambda repo, remote: None
    )
    result = fns["git_branch_delete_remote"](remote["path"], "feat")
    assert "error" in result, result
    assert "could not determine" in result["error"]
    assert "feat" in [h.name for h in remote["origin"].heads]


# ---------------------------------------------------------------------------
# Phase 2: the directories git uses must be inside the roots too
# ---------------------------------------------------------------------------


@pytest.fixture()
def outside(tmp_path):
    """A repository outside every allowed root."""
    repo = git.Repo.init(tmp_path / "outside", initial_branch="main")
    _commit(repo, "private.txt", "outside the roots\n")
    return repo


def test_gitfile_pointing_outside_the_roots_is_refused_for_a_read_tool(fns, root, outside):
    planted = root / "planted"
    planted.mkdir()
    (planted / ".git").write_text(f"gitdir: {outside.git_dir}\n")

    result = fns["git_log"](str(planted))

    assert "error" in result, result
    assert "git dir is outside the allowed read roots" in result["error"]


def test_gitfile_pointing_outside_the_roots_is_refused_for_a_write_tool(fns, root, outside):
    planted = root / "planted"
    planted.mkdir()
    (planted / ".git").write_text(f"gitdir: {outside.git_dir}\n")
    head = outside.head.commit.hexsha

    result = fns["git_checkout"](str(planted), ref="main")

    assert "error" in result, result
    assert "outside the allowed write roots" in result["error"]
    assert not (planted / "private.txt").exists()
    assert outside.head.commit.hexsha == head


def test_core_worktree_outside_the_roots_is_refused(fns, root, tmp_path):
    victim = tmp_path / "victim"
    victim.mkdir()
    shaped = git.Repo.init(root / "shaped.git", bare=True, initial_branch="main")
    with shaped.config_writer() as cw:
        cw.set_value("core", "bare", "false")
        cw.set_value("core", "worktree", str(victim))
    repo = git.Repo(str(root / "shaped.git"))
    assert repo.working_tree_dir == str(victim)

    result = fns["git_status"](str(root / "shaped.git"))

    assert "error" in result, result
    assert "work tree is outside the allowed read roots" in result["error"]


def test_linked_worktree_inside_the_roots_still_opens(fns, remote, root):
    wt = root / "linked"
    remote["clone"].git.worktree("add", "-b", "linked-branch", str(wt), "origin/main")

    status = fns["git_status"](str(wt))
    checkout = fns["git_checkout"](str(wt), ref="linked-branch")

    assert "error" not in status, status
    assert status["branch"] == "linked-branch"
    assert "error" not in checkout, checkout


def _plant_core_worktree(clone, victim, *, worktree_config=False):
    if worktree_config:
        with clone.config_writer() as cw:
            cw.set_value("core", "repositoryformatversion", "1")
            cw.set_value("extensions", "worktreeConfig", "true")
        Path(clone.git_dir, "config.worktree").write_text(f"[core]\n\tworktree = {victim}\n")
    else:
        with clone.config_writer() as cw:
            cw.set_value("core", "worktree", str(victim))


@pytest.fixture()
def victim(tmp_path):
    """A directory outside the roots, holding a file a redirected git would read."""
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "file.txt").write_text("OUTSIDE-SECRET\n")
    return victim


@pytest.mark.parametrize("worktree_config", [False, True], ids=["config", "config.worktree"])
def test_core_worktree_in_a_normal_checkout_is_refused_for_a_read_tool(
    fns, remote, victim, worktree_config
):
    """GitPython ignores core.worktree on a normal checkout; git honours it (audit F-01)."""
    _plant_core_worktree(remote["clone"], victim, worktree_config=worktree_config)

    result = fns["git_diff"](remote["path"])

    assert "error" in result, result
    assert "work tree is outside the allowed read roots" in result["error"]
    assert "OUTSIDE-SECRET" not in json.dumps(result)
    # The refusal names the caller's path, not the outside one (audit F-07).
    assert str(victim) not in result["error"]
    assert remote["path"] in result["error"]


def test_core_worktree_in_a_normal_checkout_is_refused_for_a_write_tool(fns, remote, victim):
    _plant_core_worktree(remote["clone"], victim)

    result = fns["git_checkout"](remote["path"], ref="feat")

    assert "work tree is outside the allowed write roots" in result.get("error", ""), result
    assert not (victim / "feat.txt").exists()
    assert (victim / "file.txt").read_text() == "OUTSIDE-SECRET\n"


def _alternates(repo, *lines):
    info = Path(repo.git_dir, "objects", "info")
    info.mkdir(parents=True, exist_ok=True)
    (info / "alternates").write_text("".join(f"{line}\n" for line in lines))


def test_alternates_outside_the_roots_are_refused(fns, root, outside):
    """git reads every object store an alternates file lists (audit F-02)."""
    repo = git.Repo.init(root / "borrower", initial_branch="main")
    _alternates(repo, os.path.join(outside.git_dir, "objects"))

    result = fns["git_show"](str(root / "borrower"), ref=outside.head.commit.hexsha)

    assert "alternate object store is outside the allowed read roots" in result.get("error", "")
    assert "private.txt" not in json.dumps(result)


def test_relative_alternates_outside_the_roots_are_refused(fns, root, outside):
    repo = git.Repo.init(root / "borrower", initial_branch="main")
    objects = Path(repo.git_dir, "objects")
    _alternates(repo, os.path.relpath(os.path.join(outside.git_dir, "objects"), objects))

    result = fns["git_show"](str(root / "borrower"), ref=outside.head.commit.hexsha)

    assert "alternate object store is outside" in result.get("error", ""), result


def test_alternates_of_an_alternate_are_followed(fns, root, outside):
    middle = git.Repo.init(root / "middle", initial_branch="main")
    _alternates(middle, os.path.join(outside.git_dir, "objects"))
    repo = git.Repo.init(root / "borrower", initial_branch="main")
    _alternates(repo, os.path.join(middle.git_dir, "objects"))

    result = fns["git_show"](str(root / "borrower"), ref=outside.head.commit.hexsha)

    assert "alternate object store is outside" in result.get("error", ""), result


def test_quoted_alternates_entry_is_refused(fns, root, outside):
    repo = git.Repo.init(root / "borrower", initial_branch="main")
    _alternates(repo, f'"{outside.git_dir}/objects"')

    result = fns["git_show"](str(root / "borrower"), ref=outside.head.commit.hexsha)

    assert "alternates entry is quoted" in result.get("error", ""), result


def _git_show_within(fns, path, ref, seconds=10):
    """Run git_show on a thread so a hang fails the test instead of the run.

    On a hang the stuck thread's stack goes straight to the real stderr, so it reaches a
    CI log even if the job is killed before pytest prints its report.
    """
    import sys
    import threading
    import traceback

    box = {}

    def run():
        try:
            box["r"] = fns["git_show"](path, ref=ref)
        except BaseException as e:  # surface it in the assertion, not as a lost thread
            box["r"] = {"error": f"raised {type(e).__name__}: {e}"}

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(seconds)
    if t.is_alive():
        stack = "".join(traceback.format_stack(sys._current_frames()[t.ident]))
        print(f"\ngit_show hung; stuck thread:\n{stack}", file=sys.__stderr__, flush=True)
    assert not t.is_alive(), "git_show hung on the alternates file"
    return box["r"]


@pytest.mark.parametrize("kind", ["fifo", "device-link", "oversized"])
def test_hostile_alternates_file_is_refused_without_hanging_or_reading_it_all(
    fns, root, remote, kind
):
    """The alternates file sits where the caller can write: a FIFO, a link to a device or
    an oversized file is refused before any git runs, never opened blocking or read whole."""
    repo = git.Repo.init(root / "borrower", initial_branch="main")
    info = Path(repo.git_dir, "objects", "info")
    info.mkdir(parents=True, exist_ok=True)
    target = info / "alternates"
    if kind == "fifo":
        os.mkfifo(target)
    elif kind == "device-link":
        # /dev/null, not /dev/zero: a regression must fail this test, not exhaust the runner.
        target.symlink_to("/dev/null")
    else:
        target.write_text("# padding\n" * 10_000)

    try:
        result = _git_show_within(fns, str(root / "borrower"), remote["clone"].head.commit.hexsha)
    finally:
        if kind == "fifo":
            # Release anything still blocked opening the FIFO for read.
            with contextlib.suppress(OSError):
                os.close(os.open(target, os.O_WRONLY | os.O_NONBLOCK))

    assert "alternates file" in result.get("error", ""), result


def test_an_outside_store_is_refused_before_its_own_alternates_are_opened(fns, root, outside):
    """The walk checks each store before descending, so nothing under an outside
    directory is opened: here the outside store's alternates file is a FIFO, which an
    open would report as "not a regular file"."""
    os.mkfifo(Path(outside.git_dir, "objects", "info", "alternates"))
    repo = git.Repo.init(root / "borrower", initial_branch="main")
    _alternates(repo, os.path.join(outside.git_dir, "objects"))

    result = fns["git_log"](str(root / "borrower"))

    assert "alternate object store is outside the allowed read roots" in result.get("error", "")


def test_alternates_inside_the_roots_still_read(fns, root, remote):
    repo = git.Repo.init(root / "borrower", initial_branch="main")
    _alternates(repo, os.path.join(remote["clone"].git_dir, "objects"))
    sha = remote["clone"].head.commit.hexsha

    result = fns["git_show"](str(root / "borrower"), ref=sha)

    assert "error" not in result, result


# Every character str.splitlines() breaks a line on, besides \n and \r\n.
_SPLITLINES_ONLY = ["\r", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"]


@pytest.mark.parametrize("sep", _SPLITLINES_ONLY, ids=lambda s: f"U+{ord(s):04X}")
def test_alternates_entry_with_a_separator_git_does_not_split_on_is_refused(
    fns, root, outside, sep
):
    """git splits alternates on \\n only. Split anywhere else, the entry below reads as two
    harmless in-root fragments while git opens the whole name: an in-root link to the
    outside store."""
    repo = git.Repo.init(root / "borrower", initial_branch="main")
    link = root / f"s{sep}t"
    link.symlink_to(os.path.join(outside.git_dir, "objects"))
    _alternates(repo, str(link))

    result = fns["git_show"](str(root / "borrower"), ref=outside.head.commit.hexsha)

    assert "control or line-break character" in result.get("error", ""), result
    assert "private.txt" not in json.dumps(result)


def test_alternates_file_linked_to_a_regular_file_is_refused(fns, root, remote):
    """Only O_NOFOLLOW refuses this one: the target is a regular file listing an in-root
    store, which would otherwise read cleanly."""
    elsewhere = root / "elsewhere"
    elsewhere.write_text(os.path.join(remote["clone"].git_dir, "objects") + "\n")
    repo = git.Repo.init(root / "borrower", initial_branch="main")
    info = Path(repo.git_dir, "objects", "info")
    info.mkdir(parents=True, exist_ok=True)
    (info / "alternates").symlink_to(elsewhere)

    result = fns["git_show"](str(root / "borrower"), ref=remote["clone"].head.commit.hexsha)

    assert "cannot open an alternates file: OSError" in result.get("error", ""), result


def test_objects_info_linked_outside_is_refused_without_reading_through_it(
    fns, root, remote, tmp_path
):
    """`objects/info` is opened beneath the store without following a link, so a link
    there is refused rather than read through (audit R2-04)."""
    far = tmp_path / "far-info"
    far.mkdir()
    (far / "alternates").write_text(os.path.join(remote["clone"].git_dir, "objects") + "\n")
    repo = git.Repo.init(root / "borrower", initial_branch="main")
    info = Path(repo.git_dir, "objects", "info")
    if info.exists():
        info.rmdir()
    info.symlink_to(far)

    result = fns["git_show"](str(root / "borrower"), ref=remote["clone"].head.commit.hexsha)

    assert "cannot open an alternates file" in result.get("error", ""), result


def test_object_dir_linked_outside_is_refused_before_anything_under_it_is_read(fns, root, tmp_path):
    """The first store is checked before the walk opens it (audit R2-04). A FIFO under the
    outside store would report "not a regular file" if it were opened."""
    far = tmp_path / "far-objects"
    (far / "info").mkdir(parents=True)
    os.mkfifo(far / "info" / "alternates")
    repo = git.Repo.init(root / "borrower", initial_branch="main")
    objects = Path(repo.git_dir, "objects")
    import shutil

    shutil.rmtree(objects)
    objects.symlink_to(far)

    result = fns["git_log"](str(root / "borrower"))

    assert "object dir is outside the allowed read roots" in result.get("error", ""), result


def test_more_alternate_stores_than_the_cap_are_refused(fns, root):
    from githost_mcp.tools.git_local import MAX_ALTERNATES

    repo = git.Repo.init(root / "borrower", initial_branch="main")
    _alternates(repo, *(f"store-{i}" for i in range(MAX_ALTERNATES + 1)))

    result = fns["git_log"](str(root / "borrower"))

    assert f"more than {MAX_ALTERNATES} alternate object stores" in result.get("error", "")


def test_alternates_file_that_is_not_utf8_is_refused(fns, root):
    repo = git.Repo.init(root / "borrower", initial_branch="main")
    info = Path(repo.git_dir, "objects", "info")
    info.mkdir(parents=True, exist_ok=True)
    (info / "alternates").write_bytes(b"\xff\xfe\n")

    result = fns["git_log"](str(root / "borrower"))

    assert "an alternates file is not UTF-8" in result.get("error", ""), result


def test_repo_is_refused_when_git_cannot_report_its_directories(fns, remote, monkeypatch):
    from githost_mcp.tools import git_local

    def failing(repo):
        raise git.GitCommandError(["git", "rev-parse"], 128)

    monkeypatch.setattr(git_local, "_git_dirs", failing)

    result = fns["git_status"](remote["path"])

    assert "git could not report its directories" in result.get("error", ""), result


def test_alternates_of_gits_own_object_dir_are_walked_when_it_differs(
    fns, root, remote, outside, monkeypatch
):
    """git's object dir (GIT_OBJECT_DIRECTORY here) is not GitPython's; its alternates are
    walked as well."""
    other = git.Repo.init(root / "other", initial_branch="main", bare=True)
    _alternates(other, os.path.join(outside.git_dir, "objects"))
    monkeypatch.setenv("GIT_OBJECT_DIRECTORY", os.path.join(other.git_dir, "objects"))

    result = fns["git_log"](remote["path"])

    assert "alternate object store is outside the allowed read roots" in result.get("error", "")


def test_common_dir_outside_the_roots_is_refused(fns, root, outside, tmp_path):
    """A linked worktree's git dir inside the roots, its commondir outside (audit F-05)."""
    outside.git.worktree("add", "-b", "wt", str(tmp_path / "wt-out"))
    admin = root / "admin"
    import shutil

    shutil.copytree(Path(outside.git_dir, "worktrees", "wt-out"), admin)
    (admin / "commondir").write_text(f"{outside.git_dir}\n")
    planted = root / "planted"
    planted.mkdir()
    (planted / ".git").write_text(f"gitdir: {admin}\n")
    (admin / "gitdir").write_text(f"{planted / '.git'}\n")

    result = fns["git_status"](str(planted))

    assert "common dir is outside the allowed read roots" in result.get("error", ""), result


@pytest.fixture()
def split_roots(tmp_path, monkeypatch):
    """Read root `tmp_path/read` (holding the repos) and a separate write root."""
    read_root = tmp_path / "read"
    write_root = tmp_path / "write"
    read_root.mkdir()
    write_root.mkdir()
    policy = tmp_path / "workspace-policy.yml"
    policy.write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "roots": [{"path": str(read_root)}, {"path": str(write_root)}],
                "default_read": "all",
                "agents": {"split": {"write_roots": [str(write_root)]}},
                "explicit_agents": {},
            }
        )
    )
    monkeypatch.setenv("AUDIT_LOG_FILE", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("LOG_FILE", str(tmp_path / "app.log"))
    monkeypatch.setenv("AUDIT_SIGNING_KEY", "testsecret1234567890abcdef12345678")
    monkeypatch.delenv("ALLOWED_REPO_ROOTS", raising=False)
    monkeypatch.setenv("AGENT_ID", "split")
    monkeypatch.setenv("WORKSPACE_POLICY_PATH", str(policy))
    monkeypatch.setenv("GITHOST_WORKTREE_ROOT", str(write_root / "_worktrees"))
    _git_env(monkeypatch)
    reset_config()
    init_logging()
    return {"read": read_root, "write": write_root, "fns": _register()}


def test_gitfile_into_a_read_only_root_reads_but_does_not_write(split_roots, tmp_path):
    readable = git.Repo.init(split_roots["read"] / "readable", initial_branch="main")
    _commit(readable, "a.txt", "a\n")
    planted = split_roots["write"] / "planted"
    planted.mkdir()
    (planted / ".git").write_text(f"gitdir: {readable.git_dir}\n")
    fns = split_roots["fns"]

    assert "error" not in fns["git_log"](str(planted))
    result = fns["git_branch"](str(planted), action="create", branch_name="x")
    assert "outside the allowed write roots" in result.get("error", ""), result
    assert "x" not in [h.name for h in readable.heads]


# ---------------------------------------------------------------------------
# Phase 2: every write tool refuses a repo under a read-only root
# ---------------------------------------------------------------------------

_SHA = "0" * 40

WRITE_CALLS = [
    ("git_branch", {"action": "create", "branch_name": "x"}),
    ("git_branch", {"action": "delete", "branch_name": "feat"}),
    ("git_branch_delete_remote", {"branch_name": "feat"}),
    ("git_checkout", {"ref": "main"}),
    ("git_remote", {"action": "add", "name": "fork", "url": "https://github.com/o/r.git"}),
    ("git_remote", {"action": "remove", "name": "origin"}),
    ("git_add", {"paths": ["file.txt"]}),
    ("git_commit", {"message": "m"}),
    ("git_push", {"branch": "main"}),
    ("git_pull", {}),
    ("git_tag", {"tag_name": "v9"}),
    ("git_worktree", {"method": "add", "name": "w", "branch": "wb", "base": "main"}),
    ("git_worktree", {"method": "remove", "name": "w"}),
    ("git_push_force_with_lease", {"branch": "feat", "expected_sha": _SHA}),
]


@pytest.mark.parametrize(
    ("tool", "kwargs"), WRITE_CALLS, ids=[f"{t}-{i}" for i, (t, _) in enumerate(WRITE_CALLS)]
)
def test_write_tool_refuses_a_repo_under_a_read_only_root(split_roots, tmp_path, tool, kwargs):
    origin = git.Repo.init(tmp_path / "origin.git", bare=True, initial_branch="main")
    repo = git.Repo.clone_from(origin.git_dir, split_roots["read"] / "proj")
    _commit(repo, "file.txt", "hello\n")
    repo.git.push("origin", "HEAD:refs/heads/main")
    repo.git.push("origin", "HEAD:refs/heads/feat")
    repo.git.branch("feat")
    before = (
        repo.head.commit.hexsha,
        sorted(h.name for h in repo.heads),
        sorted(h.name for h in origin.heads),
    )

    result = split_roots["fns"][tool](str(split_roots["read"] / "proj"), **kwargs)

    assert "error" in result, result
    assert "allowed_write_roots" in result["error"], result
    assert before == (
        repo.head.commit.hexsha,
        sorted(h.name for h in repo.heads),
        sorted(h.name for h in origin.heads),
    )
    assert _audit(tmp_path, tool)[-1]["result"] == "error:PathNotAllowed"


@pytest.mark.parametrize(
    ("tool", "kwargs"), WRITE_CALLS, ids=[f"{t}-{i}" for i, (t, _) in enumerate(WRITE_CALLS)]
)
def test_write_tool_refuses_a_gitfile_into_a_read_only_root(split_roots, tmp_path, tool, kwargs):
    """repo_path is in the write root, so only the repo-dir check can refuse: it pins
    every write tool opening with write=True (audit F-05)."""
    origin = git.Repo.init(tmp_path / "origin.git", bare=True, initial_branch="main")
    repo = git.Repo.clone_from(origin.git_dir, split_roots["read"] / "proj")
    _commit(repo, "file.txt", "hello\n")
    repo.git.push("origin", "HEAD:refs/heads/main")
    repo.git.push("origin", "HEAD:refs/heads/feat")
    repo.git.branch("feat")
    planted = split_roots["write"] / "planted"
    planted.mkdir()
    (planted / ".git").write_text(f"gitdir: {repo.git_dir}\n")
    before = (
        repo.head.commit.hexsha,
        sorted(h.name for h in repo.heads),
        sorted(h.name for h in origin.heads),
        sorted(t.name for t in repo.tags),
        sorted(r.name for r in repo.remotes),
    )

    result = split_roots["fns"][tool](str(planted), **kwargs)

    assert "git dir is outside the allowed write roots" in result.get("error", ""), result
    assert before == (
        repo.head.commit.hexsha,
        sorted(h.name for h in repo.heads),
        sorted(h.name for h in origin.heads),
        sorted(t.name for t in repo.tags),
        sorted(r.name for r in repo.remotes),
    )
    assert _audit(tmp_path, tool)[-1]["result"] == "error:PathNotAllowed"


# ---------------------------------------------------------------------------
# Phase 3: git_diff
# ---------------------------------------------------------------------------


def test_git_diff_returns_the_patch_for_a_modified_file(fns, remote):
    path = remote["path"]
    with open(os.path.join(path, "file.txt"), "w") as f:
        f.write("changed\n")

    result = fns["git_diff"](path)

    [patch] = result["patches"]
    assert patch["file"] == "file.txt"
    assert patch["change_type"] == "M"
    assert "-hello" in patch["diff"] and "+changed" in patch["diff"]
    assert result["truncated"] is False


def test_git_diff_staged_reads_head_to_index_forwards(fns, remote):
    path = remote["path"]
    clone = remote["clone"]
    with open(os.path.join(path, "file.txt"), "w") as f:
        f.write("changed\n")
    with open(os.path.join(path, "new.txt"), "w") as f:
        f.write("brand new\n")
    clone.index.add(["file.txt", "new.txt"])

    result = fns["git_diff"](path, staged=True)

    by_file = {p["file"]: p for p in result["patches"]}
    assert by_file["new.txt"]["change_type"] == "A"
    assert "+brand new" in by_file["new.txt"]["diff"]
    assert by_file["file.txt"]["change_type"] == "M"
    assert "-hello" in by_file["file.txt"]["diff"] and "+changed" in by_file["file.txt"]["diff"]


def test_git_diff_staged_on_an_unborn_branch_lists_the_staged_file(fns, root):
    repo = git.Repo.init(root / "fresh", initial_branch="main")
    (root / "fresh" / "first.txt").write_text("first\n")
    repo.index.add(["first.txt"])

    result = fns["git_diff"](str(root / "fresh"), staged=True)

    [patch] = result["patches"]
    assert patch["file"] == "first.txt"
    assert patch["change_type"] == "A"
    assert "+first" in patch["diff"]


def test_git_diff_file_path_narrows_the_result(fns, remote):
    path = remote["path"]
    for name in ("file.txt", "feat.txt"):
        with open(os.path.join(path, name), "w") as f:
            f.write("x\n")
    result = fns["git_diff"](path, file_path="file.txt")
    assert [p["file"] for p in result["patches"]] == ["file.txt"]


def test_git_diff_caps_patch_text_and_says_so(fns, remote, monkeypatch):
    monkeypatch.setattr("githost_mcp.tools.git_local.MAX_DIFF_CHARS", 30)
    path = remote["path"]
    with open(os.path.join(path, "file.txt"), "w") as f:
        f.write("a long replacement line that is well past the cap\n")
    with open(os.path.join(path, "second.txt"), "w") as f:
        f.write("x\n")
    remote["clone"].index.add(["second.txt"])
    remote["clone"].index.commit("second")
    with open(os.path.join(path, "second.txt"), "w") as f:
        f.write("y\n")

    result = fns["git_diff"](path)

    assert result["truncated"] is True
    assert sum(len(p["diff"]) for p in result["patches"]) == 30
    assert sorted(p["file"] for p in result["patches"]) == ["file.txt", "second.txt"]


def _fake_per_file_diff(monkeypatch, script):
    """Every per-file `git diff` runs `sh -c script` instead; GitPython's file list is real."""
    import subprocess
    import types

    def diff(self, *args, as_process=False, **kwargs):
        if "--no-textconv" not in args:  # GitPython's own file listing
            return self._call_process("diff", *args, as_process=as_process, **kwargs)
        proc = subprocess.Popen(
            ["sh", "-c", script], stdout=subprocess.PIPE, stderr=subprocess.PIPE
        )
        return types.SimpleNamespace(proc=proc)

    monkeypatch.setattr(git.cmd.Git, "diff", diff, raising=False)


def _git_diff_within(fns, path, seconds):
    import threading

    box = {}
    t = threading.Thread(target=lambda: box.setdefault("r", fns["git_diff"](path)), daemon=True)
    t.start()
    t.join(seconds)
    assert not t.is_alive(), "git_diff hung after the patch was read"
    return box["r"]


def test_git_diff_does_not_wait_on_a_process_holding_stderr(fns, remote, monkeypatch):
    """git exits but a child it started keeps stderr open: the patch is read and the call
    returns, never waiting for stderr to close."""
    _fake_per_file_diff(monkeypatch, "printf 'patch'; (exec >/dev/null; sleep 4) & exit 0")
    path = remote["path"]
    with open(os.path.join(path, "file.txt"), "w") as f:
        f.write("changed\n")

    result = _git_diff_within(fns, path, seconds=3)

    assert [p["diff"] for p in result["patches"]] == ["patch"], result


def test_git_diff_kills_a_git_that_does_not_exit_after_its_patch(fns, remote, monkeypatch):
    from githost_mcp.tools import git_local

    monkeypatch.setattr(git_local, "DIFF_TIMEOUT_S", 0.5)
    _fake_per_file_diff(monkeypatch, "printf 'patch'; exec 1>&-; sleep 30")
    path = remote["path"]
    with open(os.path.join(path, "file.txt"), "w") as f:
        f.write("changed\n")

    result = _git_diff_within(fns, path, seconds=5)

    assert "error" in result, result


def test_git_diff_kills_a_git_whose_patch_never_ends(fns, remote, monkeypatch):
    """The deadline covers the read too, not only the exit after it (audit R3-01)."""
    from githost_mcp.tools import git_local

    monkeypatch.setattr(git_local, "DIFF_TIMEOUT_S", 0.5)
    _fake_per_file_diff(monkeypatch, "printf 'patch'; sleep 30")
    path = remote["path"]
    with open(os.path.join(path, "file.txt"), "w") as f:
        f.write("changed\n")

    result = _git_diff_within(fns, path, seconds=5)

    assert "error" in result, result


def test_git_diff_reads_past_a_full_stderr_pipe(fns, remote, monkeypatch):
    """git that writes more than a pipe buffer to stderr before its patch still returns
    the patch (audit R3-01)."""
    _fake_per_file_diff(monkeypatch, "head -c 1000000 /dev/zero >&2; printf 'patch'")
    path = remote["path"]
    with open(os.path.join(path, "file.txt"), "w") as f:
        f.write("changed\n")

    result = _git_diff_within(fns, path, seconds=5)

    assert [p["diff"] for p in result["patches"]] == ["patch"], result


def test_git_diff_returns_with_a_gitattributes_that_floods_stderr(fns, remote):
    """Real git: each invalid `.gitattributes` line prints a warning before the patch, so
    repository content alone fills the stderr pipe (audit R3-01)."""
    path = remote["path"]
    with open(os.path.join(path, ".gitattributes"), "w") as f:
        f.writelines(f"!x{i} diff\n" for i in range(4000))
    with open(os.path.join(path, "file.txt"), "w") as f:
        f.write("changed\n")

    result = _git_diff_within(fns, path, seconds=20)

    assert "error" not in result, result
    [patch] = [p for p in result["patches"] if p["file"] == "file.txt"]
    assert "+changed" in patch["diff"]


def test_git_diff_caps_the_number_of_files_and_says_so(fns, remote, monkeypatch):
    monkeypatch.setattr("githost_mcp.tools.git_local.MAX_DIFF_FILES", 2)
    path = remote["path"]
    for name in ("a.txt", "b.txt", "c.txt"):
        with open(os.path.join(path, name), "w") as f:
            f.write("x\n")
    remote["clone"].index.add(["a.txt", "b.txt", "c.txt"])

    result = fns["git_diff"](path, staged=True)

    assert len(result["patches"]) == 2
    assert result["truncated"] is True


def test_git_diff_reads_no_patch_once_the_budget_is_spent(fns, remote, monkeypatch):
    """The cap bounds what git produces, not only what is returned (audit F-04)."""
    from githost_mcp.tools import git_local

    monkeypatch.setattr(git_local, "MAX_DIFF_CHARS", 30)
    reads = []
    real = git_local._bounded_patch

    def counting(repo, args, limit):
        raw, cut = real(repo, args, limit)
        reads.append(len(raw))
        return raw, cut

    monkeypatch.setattr(git_local, "_bounded_patch", counting)
    path = remote["path"]
    for name in ("a.txt", "b.txt", "c.txt"):
        with open(os.path.join(path, name), "w") as f:
            f.write("a line long enough to spend the whole budget at once\n" * 50)
    remote["clone"].index.add(["a.txt", "b.txt", "c.txt"])

    result = fns["git_diff"](path, staged=True)

    assert reads == [30]
    assert [len(p["diff"]) for p in result["patches"]] == [30, 0, 0]
    assert result["truncated"] is True


def test_git_diff_reports_a_failed_per_file_read_as_an_error(fns, remote, tmp_path, monkeypatch):
    """A per-file `git diff` that fails is an error, never an empty patch (audit R2-02).
    An unknown option makes git fail the same way whoever runs the suite."""
    from githost_mcp.tools import git_local

    monkeypatch.setattr(git_local, "_DIFF_ARGS", [*git_local._DIFF_ARGS, "--no-such-option"])
    path = remote["path"]
    with open(os.path.join(path, "file.txt"), "w") as f:
        f.write("changed\n")

    result = fns["git_diff"](path)

    assert "error" in result, result
    [entry] = _audit(tmp_path, "git_diff")
    assert entry["result"] == "error:GitCommandError"


def test_git_diff_does_not_run_a_textconv_command(fns, remote, tmp_path):
    path = remote["path"]
    marker = tmp_path / "textconv-ran"
    with remote["clone"].config_writer() as cw:
        cw.set_value('diff "evil"', "textconv", f"touch {marker}; cat")
    with open(os.path.join(path, ".gitattributes"), "w") as f:
        f.write("*.txt diff=evil\n")
    with open(os.path.join(path, "file.txt"), "w") as f:
        f.write("changed\n")

    result = fns["git_diff"](path)

    assert "error" not in result, result
    assert not marker.exists()


@pytest.mark.parametrize(
    "section, option, attributes",
    [("diff", "external", None), ('diff "evil"', "command", "*.txt diff=evil\n")],
)
def test_git_diff_does_not_run_an_external_diff_command(
    fns, remote, tmp_path, section, option, attributes
):
    """`--no-ext-diff` is pinned: a config-named diff command never runs (audit R3-02)."""
    path = remote["path"]
    marker = tmp_path / "ext-diff-ran"
    script = tmp_path / "ext-diff.sh"
    script.write_text(f"#!/bin/sh\ntouch {marker}\n")
    script.chmod(0o755)
    with remote["clone"].config_writer() as cw:
        cw.set_value(section, option, str(script))
    if attributes:
        with open(os.path.join(path, ".gitattributes"), "w") as f:
            f.write(attributes)
    with open(os.path.join(path, "file.txt"), "w") as f:
        f.write("changed\n")

    result = fns["git_diff"](path)

    assert "error" not in result, result
    assert not marker.exists()


def test_git_diff_reports_a_rename_with_both_sides(fns, remote):
    clone = remote["clone"]
    clone.git.mv("file.txt", "renamed.txt")

    result = fns["git_diff"](remote["path"], staged=True)

    [patch] = result["patches"]
    assert patch["file"] == "renamed.txt" and patch["change_type"] == "R"
    assert "rename to renamed.txt" in patch["diff"]


# ---------------------------------------------------------------------------
# Phase 3: the sha a push sent (vikunja#1450 CR-17)
# ---------------------------------------------------------------------------


def test_git_push_does_not_report_a_tracking_ref_the_refspec_does_not_map(fns, remote, tmp_path):
    clone = remote["clone"]
    path = remote["path"]
    stale = clone.commit("origin/main").hexsha
    with clone.config_writer() as cw:
        cw.set_value('remote "origin"', "fetch", "+refs/heads/feat:refs/remotes/origin/feat")
    new = _commit(clone, "more.txt", "more\n")
    assert clone.commit("origin/main").hexsha == stale

    result = fns["git_push"](path, branch="main")

    assert remote["origin"].heads["main"].commit.hexsha == new
    assert result["pushed_sha"] is None, result
    [entry] = _audit(tmp_path, "git_push")
    assert entry["effect"]["new_sha"] is None
    assert "new_sha" in entry["effect_incomplete"]


def test_git_push_negative_refspec_excludes_the_branch(fns, remote):
    clone = remote["clone"]
    with clone.config_writer() as cw:
        cw.add_value('remote "origin"', "fetch", "^refs/heads/main")
    _commit(clone, "more.txt", "more\n")
    assert fns["git_push"](remote["path"], branch="main")["pushed_sha"] is None


def test_git_push_reports_the_mapped_tracking_ref(fns, remote, tmp_path):
    clone = remote["clone"]
    with clone.config_writer() as cw:
        cw.set_value('remote "origin"', "fetch", "+refs/heads/*:refs/remotes/upstream-ish/*")
    new = _commit(clone, "more.txt", "more\n")

    result = fns["git_push"](remote["path"], branch="main")

    assert result["pushed_sha"] == new
    assert clone.commit("refs/remotes/upstream-ish/main").hexsha == new
    assert "effect_incomplete" not in _audit(tmp_path, "git_push")[-1]


@pytest.mark.parametrize(
    ("specs", "expected"),
    [
        (["+refs/heads/*:refs/remotes/origin/*"], "refs/remotes/origin/main"),
        (["refs/heads/main:refs/remotes/origin/main"], "refs/remotes/origin/main"),
        (["+refs/heads/feat:refs/remotes/origin/feat"], None),
        (["+refs/heads/*:refs/remotes/origin/*", "^refs/heads/ma*"], None),
        (["+refs/heads/m*n:refs/remotes/o/x-*"], "refs/remotes/o/x-ai"),
        (["refs/heads/main"], None),
        ([], None),
    ],
)
def test_tracking_ref_follows_the_fetch_refspecs(remote, specs, expected):
    from githost_mcp.tools.git_local import tracking_ref

    clone = remote["clone"]
    with clone.config_writer() as cw:
        cw.remove_option('remote "origin"', "fetch")
        for spec in specs:
            cw.add_value('remote "origin"', "fetch", spec)
    assert tracking_ref(clone, "origin", "main") == expected


def test_tracking_ref_of_an_unknown_remote_is_none(remote):
    from githost_mcp.tools.git_local import tracking_ref

    assert tracking_ref(remote["clone"], "nope", "main") is None
