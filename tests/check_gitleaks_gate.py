#!/usr/bin/env python3
"""Prove the secret-scanning gate can actually fail before believing it passes.

B14 asks for a secret scanner in CI. It does not ask whether the scanner is wired up
correctly, and "no leaks found" is what a working gate reports on a clean tree and what
a misconfigured one reports on any tree at all. Those two are indistinguishable from the
green tick alone, which is how gates ship inert.

So this runs the gate TWO-SIDED:

  planted  a synthetic credential is committed into a throwaway copy — gitleaks must
           exit with LEAK_EXIT specifically, NOT merely non-zero: gitleaks uses 1 for
           an operational error, so "non-zero" would accept a scan that broke before
           reading anything. This is the side that can actually fail. It runs once per
           place a config or option change could stop the scan looking (PLANTS below).
  clean    the real working tree — gitleaks must exit zero, so a gate that simply
           fails on everything is not mistaken for a working one.

THE COPY IS NOT INCIDENTAL. The planted secret is committed to git history, and history
is not undone by deleting the file — measured: after `git rm` + commit, gitleaks still
exits 1, which is the whole reason the scheduled scan uses fetch-depth: 0. Planting into
the real repo would therefore poison its history permanently. `tempfile.TemporaryDirectory`
also survives a `finally`-skipping SIGTERM better than an in-place mutate-and-restore,
which leaves the repo dirty if the runner is cancelled mid-step.

Run locally with:  python tests/check_gitleaks_gate.py
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
WORKFLOW = REPO / ".github" / "workflows" / "secret-scan.yml"

# A synthetic GitHub PAT, assembled at runtime so that THIS FILE never contains a
# PAT-shaped string. The body below is not a credential and the `ghp_` prefix is only
# ever joined to it in memory, which is what keeps the clean-side scan honest: if the
# literal lived here, the real tree would scan dirty and the probe would be testing
# itself. (This file is under tests/, but .gitleaks.toml exempts only four exact fixture
# values there, not the directory.)
#
# THE BODY MUST HAVE REAL ENTROPY. This was originally 36 repeated 'A's, which read as
# obviously-not-a-credential and was wrong for a reason worth recording:
#
#   gitleaks 8.28.0 (the version loki-mcp, where this probe comes from, pinned then;
#   secret-scan.yml here pins 8.30.1) applies an ENTROPY FLOOR to the
#   github-pat rule. Measured 2026-09-20: 'ghp_' + 'A'*36 scores 0.67 and is NOT
#   reported, while the string below scores 5.22 and is. The forge host's own
#   /usr/bin/gitleaks — which reports `version is set by build process` — has no such
#   floor and DID report the all-A's value, so the probe passed locally and the gate
#   shipped inert. CI caught it on the first run, which is the entire point of running
#   the planted side at all.
#
# So: do not "simplify" this to a repeated character, and do not substitute a vendor's
# published example key either — gitleaks allowlists several of those by default and
# the probe would then pass for the wrong reason.
PLANTED = "ghp_" + "x9Kq2mVb7TzR4nJ8pLw3sYd6HgF5cQa1BeN0"

# One of the four fixture values .gitleaks.toml exempts, assembled the same way. It is
# exempt only under tests/, so planted anywhere else it must still go red. Without these
# cases, dropping the allowlist's `paths` (or loosening `^tests/` to `^tests`) would exempt
# the value everywhere and the probe would stay green.
LISTED_FIXTURE = "ghp_" + "0123456789abcdef" * 2 + "0123"

# Directories that are large, regenerable, and not part of what the gate protects.
SKIP = shutil.ignore_patterns(
    ".git",
    ".venv",
    ".venv-*",
    "__pycache__",
    "*.egg-info",
    ".pytest_cache",
    ".ruff_cache",
    "htmlcov",
    "dist",
    "build",
    "mutants",
)


# A DISTINCT EXIT CODE FOR "FOUND SOMETHING", so it cannot be confused with "the
# scanner broke". gitleaks exits 1 for an operational error and, by default, ALSO 1
# for a finding — so an "any non-zero means it fired" check passes when the scan
# errored before reading anything, which is the exact false-green this probe exists
# to prevent. --exit-code moves findings off 1 and leaves 1 meaning error alone.
#
# MEASURED against 8.28.0 on 2026-09-20 (loki-mcp); planted -> 42 and clean -> 0
# re-measured against 8.30.1 for homelab-ops-mcp and pm2-mcp on 2026-10-25, and for
# githost-mcp (ported from pm2-mcp) on 2026-12-16:
#   planted secret        -> 42
#   clean tree            -> 0
#   --source nonexistent  -> 1
#   malformed --config    -> 1
LEAK_EXIT = 42

# --log-opts is READ FROM secret-scan.yml's "Scan full history" step, not copied here. A
# copy proves the probe's own options: with -m dropped from the workflow alone, a copied
# value stayed green while CI went back to skipping merge resolutions.
_LOG_OPTS_RE = re.compile(r'--log-opts="([^"]*)"')


def workflow_log_opts() -> str:
    """The --log-opts value the workflow's scan step passes. Raises unless there is exactly
    one, and unless it has -m (the merge-resolution case below depends on it)."""
    found = [
        m.group(1)
        for line in WORKFLOW.read_text().splitlines()
        if not line.lstrip().startswith("#")
        for m in _LOG_OPTS_RE.finditer(line)
    ]
    if len(found) != 1:
        raise RuntimeError(f'expected one --log-opts="..." in {WORKFLOW.name}, found {len(found)}')
    if "-m" not in found[0].split():
        raise RuntimeError(f"{WORKFLOW.name} --log-opts lacks -m: {found[0]!r}")
    return found[0]


LOG_OPTS = workflow_log_opts()


def run_gitleaks(source: Path) -> int:
    """Exit code: 0 clean, LEAK_EXIT findings, anything else a scanner error."""
    return subprocess.run(
        [
            "gitleaks",
            "detect",
            "--source",
            str(source),
            "--redact",
            "--no-banner",
            "--exit-code",
            str(LEAK_EXIT),
            f"--log-opts={LOG_OPTS}",
        ],
        capture_output=True,
        text=True,
    ).returncode


def _git(work: Path) -> list[str]:
    return ["git", "-C", str(work), "-c", "user.email=gate@test", "-c", "user.name=gate"]


def _commit_then_remove(work: Path, rel: str, value: str = PLANTED) -> None:
    """Commit the planted file, then delete it, so the secret exists only in history."""
    git = _git(work)
    target = work / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(f'GITHUB_TOKEN = "{value}"\n')
    subprocess.run([*git, "add", "-A"], check=True, capture_output=True)
    subprocess.run([*git, "commit", "-qm", "planted"], check=True, capture_output=True)
    # A detection then proves the scan reads history, which is what the scheduled
    # full-history job relies on. Left in the tree, a working-tree-only scan would pass too.
    subprocess.run([*git, "rm", "-q", rel], check=True, capture_output=True)
    subprocess.run([*git, "commit", "-qm", "removed"], check=True, capture_output=True)


def _plant_in_merge_resolution(work: Path) -> None:
    """Put the secret only in a hand-resolved merge conflict, then remove it.

    Neither parent ever holds the planted line, so only a merge diff (-m) shows it.
    """
    git = _git(work)
    rel = "merge_target.py"

    def commit(text: str, msg: str) -> None:
        (work / rel).write_text(text)
        subprocess.run([*git, "add", rel], check=True, capture_output=True)
        subprocess.run([*git, "commit", "-qm", msg], check=True, capture_output=True)

    commit('TOKEN = "base"\n', "base")
    subprocess.run([*git, "checkout", "-qb", "side"], check=True, capture_output=True)
    commit('TOKEN = "side"\n', "side")
    subprocess.run([*git, "checkout", "-q", "main"], check=True, capture_output=True)
    commit('TOKEN = "main"\n', "main")
    # Exits non-zero on the conflict, which is the point.
    merge = subprocess.run([*git, "merge", "-q", "side"], capture_output=True, text=True)
    if merge.returncode == 0:
        raise RuntimeError("the merge did not conflict; the case is invalid")
    commit(f'GITHUB_TOKEN = "{PLANTED}"\n', "resolve")
    commit('TOKEN = "resolved"\n', "removed")


# Each case must go red. They cover what a config or option change could quietly stop
# the scan reading, not only "is the scanner on".
PLANTS = [
    ("repo root, in history only", lambda w: _commit_then_remove(w, "planted_secret.py")),
    # .gitleaks.toml exempts four exact fixture values under tests/, not the directory.
    (
        "tests/, a value that is not a listed fixture",
        lambda w: _commit_then_remove(w, "tests/planted_secret.py"),
    ),
    # The tests/ path is anchored to the repo root: a nested tests/ is not exempt either.
    ("a nested x/tests/", lambda w: _commit_then_remove(w, "x/tests/planted_secret.py")),
    # A listed fixture value is exempt only under tests/: not at the root, not in a sibling.
    (
        "a listed fixture value at the repo root",
        lambda w: _commit_then_remove(w, "planted_fixture.py", LISTED_FIXTURE),
    ),
    (
        "a listed fixture value under tests2/",
        lambda w: _commit_then_remove(w, "tests2/planted_fixture.py", LISTED_FIXTURE),
    ),
    # Without -m in LOG_OPTS, git log prints no diff for a merge commit.
    ("only in a merge conflict resolution", _plant_in_merge_resolution),
]


def check_planted_fails() -> bool:
    for label, plant in PLANTS:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "repo"
            shutil.copytree(REPO, work, ignore=SKIP)
            # The copy carries the real .gitleaks.toml, so each case is judged by the
            # config CI uses.
            git = _git(work)
            subprocess.run(
                ["git", "init", "-q", "-b", "main", str(work)], check=True, capture_output=True
            )
            subprocess.run([*git, "add", "-A"], check=True, capture_output=True)
            subprocess.run([*git, "commit", "-qm", "copy"], check=True, capture_output=True)
            plant(work)
            if PLANTED in "".join(
                f.read_text(errors="replace") for f in work.rglob("*.py") if ".git" not in f.parts
            ):
                print(
                    f"FAIL  [{label}] the planted value is still in the working tree; "
                    "the probe is invalid"
                )
                return False

            code = run_gitleaks(work)
            if code == 0:
                print(
                    f"FAIL  [{label}] planted secret was NOT detected — the gate cannot "
                    "fail there, so its green result on the real tree means nothing."
                )
                return False
            if code != LEAK_EXIT:
                print(
                    f"FAIL  [{label}] gitleaks exited {code}, not {LEAK_EXIT}. That is a "
                    "scanner ERROR, not a detection — the planted secret may never have "
                    "been read. Accepting any non-zero here would report a broken scan "
                    "as a working gate."
                )
                return False
            print(f"ok    [{label}] planted secret detected (gitleaks exit {code})")
    return True


def check_clean_passes() -> bool:
    code = run_gitleaks(REPO)
    if code == LEAK_EXIT:
        print(
            f"FAIL  the real tree scans dirty (gitleaks exit {code}) — there is a "
            "genuine finding to fix."
        )
        return False
    if code != 0:
        print(
            f"FAIL  gitleaks exited {code} on the real tree. That is a scanner error, "
            "not a clean result — do not read it as one."
        )
        return False
    print("ok    real tree scans clean")
    return True


def main() -> int:
    if shutil.which("gitleaks") is None:
        print(
            "FAIL  gitleaks is not on PATH. This probe must not be skipped: a skip "
            "here is indistinguishable from a pass, and the gate it guards is the "
            "one that keeps credentials out of a PUBLIC repo."
        )
        return 1

    # Print the version. The failure this probe was written against was a VERSION SKEW
    # between the host binary and the pinned one, and a result with no version beside it
    # cannot be compared to CI's.
    version = subprocess.run(["gitleaks", "version"], capture_output=True, text=True).stdout.strip()
    print(f"gitleaks version: {version or 'unknown'}")

    # Planted first, and RETURN before the clean check rather than collecting both
    # results. The list form evaluated BOTH, so a run where the planted secret went
    # undetected still printed `ok  real tree scans clean` underneath the failure —
    # reassurance from a gate that had just reported it cannot fail.
    if not check_planted_fails():
        return 1
    if not check_clean_passes():
        return 1
    print(
        "gitleaks gate verified two-sided: it fails on a planted secret and passes "
        "on the real tree."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
