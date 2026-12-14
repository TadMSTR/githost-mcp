"""Environment variable loading and configuration."""

from __future__ import annotations

import os
from dataclasses import dataclass, field

import structlog
import yaml

log = structlog.get_logger(__name__)


# Log defaults under the running user's XDG state directory (vikunja#1274). A leading
# `~` is expanded at load, in a set value too, so the .env.example line works as
# written; an absolute path is unchanged.
_DEFAULT_LOG_FILE = "~/.local/state/githost-mcp/logs/githost-mcp.log"
_DEFAULT_AUDIT_LOG_FILE = "~/.local/state/githost-mcp/audit/githost.jsonl"


@dataclass
class Config:
    agent_id: str = "unknown"
    log_level: str = "INFO"
    log_file: str = os.path.expanduser(_DEFAULT_LOG_FILE)
    audit_log_file: str = os.path.expanduser(_DEFAULT_AUDIT_LOG_FILE)
    # These govern the audit JSONL. They used to be consumed by the *application*
    # log's handler instead, so the audit log itself never rotated at all.
    audit_log_max_bytes: int = 10_485_760
    audit_log_backup_count: int = 5
    # The application log's own knobs, defaulted to the audit values so no
    # deployed env file has to change.
    log_max_bytes: int = 10_485_760
    log_backup_count: int = 5
    audit_signing_key: str = ""
    # Deprecated alias of allowed_write_roots, kept so any caller not yet
    # migrated to the read/write split keeps working. release.py's docstring
    # names it, but the code there only ever calls validate_write_path(), so
    # aliasing to the write list (not read+write) preserves its behaviour.
    allowed_repo_roots: list[str] = field(default_factory=list)
    allowed_read_roots: list[str] = field(default_factory=list)
    allowed_write_roots: list[str] = field(default_factory=list)
    write_globs: list[str] = field(default_factory=list)
    write_globs_deny: list[str] = field(default_factory=list)
    allowlist_source: str = "none"
    # Where git_worktree puts scratch worktrees. Not a grant: every worktree path is
    # still checked against allowed_write_roots, so an agent whose roots do not cover
    # this directory simply cannot create one here.
    worktree_root: str = ""
    git_signing_key: str = ""
    git_agent_name: str = ""
    git_agent_email: str = ""
    # Public (non-agent) commit identity, used when a repo has a third-party
    # remote. Empty means "fall back to the repo's own git config".
    git_public_name: str = ""
    git_public_email: str = ""
    # Accounts/orgs forge controls. A repo whose remotes all sit under one of these
    # — or on the configured GITEA_URL host — gets the agent identity and the
    # agent-id trailer; anything else gets the public identity.
    forge_owned_owners: list[str] = field(default_factory=lambda: ["TadMSTR"])
    # OTEL
    otel_endpoint: str = ""
    otel_protocol: str = "grpc"
    otel_service_name: str = "githost-mcp"
    # Names (never values) of environment variables for the Loki, Prometheus and NATS
    # backends that 0.19.0 removed. observability.init_sync() warns once when any is set,
    # so a stale variable is visible instead of silently ignored.
    removed_backend_env: list[str] = field(default_factory=list)
    # GitHub
    github_token: str = ""
    github_owner: str = ""
    # Gitea
    gitea_url: str = ""
    gitea_token: str = ""
    gitea_owner: str = ""
    # GitLab
    gitlab_url: str = "https://gitlab.com"
    gitlab_token: str = ""
    # Registry
    pypi_token: str = ""
    pypi_test_token: str = ""
    npm_token: str = ""
    # Woodpecker
    woodpecker_url: str = ""
    woodpecker_token: str = ""
    # Transport
    transport: str = "stdio"
    http_host: str = "127.0.0.1"
    http_port: int | None = None
    allow_nonloopback: bool = False
    auth_token: str = ""


def _parse_csv(raw: str) -> list[str]:
    return [r.strip() for r in raw.split(",") if r.strip()] if raw else []


# Kept under its original name: the roots parser is what this was, and the call
# site reads better than a bare _parse_csv there.
_parse_allowed_roots = _parse_csv


_DEFAULT_POLICY_PATH = "/etc/forge/workspace-policy.yml"

# Expanded at load, never hardcoded to a home directory: when agents move to their
# own uids (agent-isolation-2026-10 p4), `~` has to follow the process.
#
# An env var rather than a workspace-policy key, deliberately. The policy decides
# where an agent may WRITE; this only decides where, among those places, githost-mcp
# PUTS a worktree. Every destination is still validated against the write roots, so
# the policy stays the only authority over writes and this needs no manifest change.
_DEFAULT_WORKTREE_ROOT = "~/repos/personal/_worktrees"

# The Loki push, Prometheus endpoint and NATS publisher were removed in 0.19.0: none of
# them had a consumer (githost-scoped-2026-11 p2, vikunja#1426, vikunja#530). The
# OTel exporter is the one live telemetry path. PM2 keeps a process's launch env across
# restarts, so METRICS_PORT stays set on the running apps; it is now inert.
REMOVED_BACKEND_ENV = (
    "LOKI_URL",
    "LOKI_LABELS",
    "METRICS_PORT",
    "NATS_URL",
    "NATS_SUBJECT_PREFIX",
)


def _default_manifest_path(agent_id: str) -> str:
    """Default AGENT_MANIFEST_PATH — only when a real agent identity is known."""
    if not agent_id or agent_id == "unknown":
        return ""
    return os.path.expanduser(f"~/.claude/manifests/{agent_id}-agent.yml")


def _load_manifest_roots(manifest_path: str) -> tuple[list[str], list[str]]:
    """Parse git_backed workspace_access entries from an agent manifest.

    Returns ``(read_roots, write_roots)``. ``access: readwrite`` grants both;
    ``access: readonly`` grants read only. Previously a readonly entry was
    dropped entirely — the manifest loader admitted only readwrite entries, so
    ``access: readonly`` granted nothing at all, not even read. That was the
    root cause of the recurring per-agent read-grant drift (#203/#332/#308,
    workspace-policy plan 2026-08). This is a behaviour change to what an
    existing ``access: readonly`` manifest key means — see CHANGELOG.

    Any other ``access:`` value, including a missing one, grants nothing.

    Returns ``([], [])`` on any parse failure so callers fail closed the same
    way an unset ALLOWED_REPO_ROOTS does, instead of raising.
    """
    try:
        with open(manifest_path) as f:
            data = yaml.safe_load(f)
    except (OSError, yaml.YAMLError) as e:
        log.warning("manifest_allowlist_load_failed", path=manifest_path, error=str(e))
        return [], []

    if not isinstance(data, dict):
        return [], []

    entries = data.get("workspace_access") or []
    if not isinstance(entries, list):
        return [], []

    read_roots: list[str] = []
    write_roots: list[str] = []
    for entry in entries:
        if not (isinstance(entry, dict) and entry.get("git_backed") is True and entry.get("path")):
            continue
        access = entry.get("access")
        path = os.path.expanduser(str(entry["path"]))
        if access == "readwrite":
            read_roots.append(path)
            write_roots.append(path)
        elif access == "readonly":
            read_roots.append(path)
        else:
            # Skipping here narrows the allowlist. Log it so a mysteriously
            # missing root is diagnosable rather than silent.
            log.warning(
                "manifest_allowlist_entry_skipped",
                path=manifest_path,
                entry_path=str(entry["path"]),
                access=access,
                reason="access is neither readwrite nor readonly",
            )
    return read_roots, write_roots


def _load_policy(
    agent_id: str, policy_path: str
) -> tuple[list[str], list[str], list[str], list[str]] | None:
    """Parse this agent's grant from /etc/forge/workspace-policy.yml.

    Returns ``(read_roots, write_roots, write_globs, write_globs_deny)``, or
    ``None`` if the file is missing, unreadable, or not a YAML mapping — the
    caller falls through to the manifest in that case, same as a missing
    manifest file today.

    Once the file loads successfully it is authoritative for this agent, even
    if that agent has no entry and the result is all-empty: `agents:` not
    listing an agent, and `explicit_agents:` being itemized rather than
    inherited, are both deliberate denials, not gaps to patch by falling back
    to the manifest. A caller must not treat an empty-but-successfully-parsed
    result as "no match" — see _resolve_allowed_roots.

    Only called after the caller's own ``os.path.exists(policy_path)`` just
    confirmed the file present, so every failure branch here means "exists but
    unreadable/corrupt" (a transient NFS hiccup, a non-atomic write caught
    mid-write, permissions) — never "absent". That silently falls through to
    the broader, un-globbed manifest allowlist exactly like a genuinely-absent
    file would, which is worth paging on, not just noting: hence log.error with
    a distinct event name rather than the log.warning used elsewhere in this
    module for expected/benign fallback paths. (githost-workspace-policy-2026-08
    audit, LOW.)
    """
    try:
        with open(policy_path) as f:
            data = yaml.safe_load(f)
    except (OSError, yaml.YAMLError) as e:
        log.error("policy_load_failed_present", path=policy_path, error=str(e))
        return None

    if not isinstance(data, dict):
        log.error("policy_load_failed_present", path=policy_path, error="not a mapping")
        return None

    roots_raw = data.get("roots") or []
    root_paths = (
        [
            os.path.expanduser(str(r["path"]))
            for r in roots_raw
            if isinstance(r, dict) and r.get("path")
        ]
        if isinstance(roots_raw, list)
        else []
    )

    agents = data.get("agents")
    agents = agents if isinstance(agents, dict) else {}
    agent_entry = agents.get(agent_id)
    agent_entry = agent_entry if isinstance(agent_entry, dict) else None

    explicit_agents = data.get("explicit_agents")
    explicit_agents = explicit_agents if isinstance(explicit_agents, dict) else {}
    explicit_entry = explicit_agents.get(agent_id)
    explicit_entry = explicit_entry if isinstance(explicit_entry, dict) else None

    read_roots: list[str] = []
    write_roots: list[str] = []
    write_globs: list[str] = []
    write_globs_deny: list[str] = []

    if agent_entry is not None:
        # Listed in `agents:` — gets read to every root when default_read: all,
        # regardless of that agent's own write_roots (e.g. research/security
        # are listed with write_roots: [] and still get read).
        if data.get("default_read") == "all":
            read_roots = list(root_paths)
        write_roots = _as_str_list(agent_entry, agent_id, "write_roots", policy_path)
        write_globs = _as_str_list(agent_entry, agent_id, "write_globs", policy_path)
        write_globs_deny = _as_str_list(agent_entry, agent_id, "write_globs_deny", policy_path)
    elif explicit_entry is not None:
        # Narrow, itemized grant for an agent outside the platform default —
        # does not inherit default_read, must name its own roots.
        read_roots = _as_str_list(explicit_entry, agent_id, "read_roots", policy_path)
        write_roots = _as_str_list(explicit_entry, agent_id, "write_roots", policy_path)
        write_globs = _as_str_list(explicit_entry, agent_id, "write_globs", policy_path)
        write_globs_deny = _as_str_list(explicit_entry, agent_id, "write_globs_deny", policy_path)

    return read_roots, write_roots, write_globs, write_globs_deny


def _as_str_list(entry: dict, agent_id: str, key: str, policy_path: str) -> list[str]:
    """`entry[key]` as a list of strings; a missing (or null) key is [].

    Any other shape refuses to load. Read as [], a scalar `write_globs: docs/**` would
    mean "no glob restriction" and widen the grant to every write root (fail open); a
    scalar root list would silently grant nothing, which is a typo worth hearing about.
    """
    raw = entry.get(key)
    if raw is None:
        return []
    if not isinstance(raw, list) or not all(isinstance(v, str) for v in raw):
        raise ValueError(
            f"workspace policy {policy_path}: {key} for agent '{agent_id}' must be a list of "
            f"strings, got {type(raw).__name__}; refusing to load the grant"
        )
    return [os.path.expanduser(v) for v in raw]


def _resolve_allowed_roots(
    agent_id: str, env_raw: str, policy_path: str, manifest_path: str
) -> tuple[list[str], list[str], list[str], list[str], str]:
    """Resolve read/write roots. First match wins: env > policy > manifest > empty.

    Returns ``(read_roots, write_roots, write_globs, write_globs_deny, source)``.
    """
    explicit = _parse_allowed_roots(env_raw)
    if explicit:
        # The break-glass env override is coarser than the policy/manifest
        # split by design — it grants the same roots for read and write.
        return explicit, explicit, [], [], "env"

    if policy_path and os.path.exists(policy_path):
        policy_result = _load_policy(agent_id, policy_path)
        if policy_result is not None:
            read_roots, write_roots, write_globs, write_globs_deny = policy_result
            return read_roots, write_roots, write_globs, write_globs_deny, f"policy:{policy_path}"

    if manifest_path and os.path.exists(manifest_path):
        read_roots, write_roots = _load_manifest_roots(manifest_path)
        if read_roots or write_roots:
            return read_roots, write_roots, [], [], f"manifest:{manifest_path}"

    return [], [], [], [], "none"


def root_as_written(root: str) -> str:
    """A root as configured: `~` expanded and normalised, never resolved (vikunja#996).

    Resolving a root at check time let whoever could replace the root directory with a
    symlink move the grant to wherever the link pointed. The root is matched as written;
    only the requested path is resolved.
    """
    return os.path.normpath(os.path.abspath(os.path.expanduser(root)))


def refuse_symlinked_roots(roots: list[str]) -> list[str]:
    """`roots` as written, minus any that is itself a symlink (logged, by name).

    A root that is a symlink would be matched as written while the requested path is
    resolved, so it grants nothing it seems to; refusing it at load says so.
    security._validate_path refuses one swapped in after load the same way.
    """
    kept = []
    for root in roots:
        written = root_as_written(root)
        if os.path.islink(written):
            log.warning("allowlist_root_refused_symlink", root=written)
            continue
        kept.append(written)
    return kept


def _env_int(name: str, raw: str) -> int:
    """Parse an integer env var, naming the variable and the bad value on failure.

    get_config() runs at import time (server.py), so a malformed port variable used
    to kill the process with a bare `invalid literal for int()` traceback that did
    not say which variable was at fault.
    """
    try:
        return int(raw)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be an integer, got {raw!r}") from None


def load_config() -> Config:
    http_port_raw = os.getenv("HTTP_PORT", "")
    _agent_id = os.getenv("AGENT_ID", "unknown")
    _git_agent_name = (
        (os.getenv("GIT_AGENT_NAME") or (f"{_agent_id}-agent" if _agent_id != "unknown" else ""))
        .replace("\n", "")
        .replace("\r", "")
        .replace("\0", "")
    )
    _git_agent_email = (
        (os.getenv("GIT_AGENT_EMAIL") or (f"{_agent_id}@forge" if _agent_id != "unknown" else ""))
        .replace("\n", "")
        .replace("\r", "")
        .replace("\0", "")
    )

    # Defaults to the account this project is published under, so an existing
    # deployment keeps the agent identity on its own repos with no config change.
    # Forge's own Gitea host is derived from GITEA_URL at resolution time rather
    # than named here — this file ships in a public repo.
    _forge_owned_owners = _parse_csv(os.getenv("FORGE_OWNED_OWNERS", "")) or ["TadMSTR"]

    _manifest_path_raw = os.getenv("AGENT_MANIFEST_PATH", "") or _default_manifest_path(_agent_id)
    _manifest_path = os.path.expanduser(_manifest_path_raw) if _manifest_path_raw else ""
    _policy_path_raw = os.getenv("WORKSPACE_POLICY_PATH", "") or _DEFAULT_POLICY_PATH
    _policy_path = os.path.expanduser(_policy_path_raw)
    _read_roots, _write_roots, _write_globs, _write_globs_deny, _allowlist_source = (
        _resolve_allowed_roots(
            _agent_id, os.getenv("ALLOWED_REPO_ROOTS", ""), _policy_path, _manifest_path
        )
    )
    _read_roots = refuse_symlinked_roots(_read_roots)
    _write_roots = refuse_symlinked_roots(_write_roots)

    # The application log defaults to the audit log's sizing so that splitting the
    # two settings apart needs no change to any deployed env file.
    _audit_max_bytes_raw = os.getenv("AUDIT_LOG_MAX_BYTES", "10485760")
    _audit_backup_raw = os.getenv("AUDIT_LOG_BACKUP_COUNT", "5")

    return Config(
        agent_id=_agent_id,
        log_level=os.getenv("LOG_LEVEL", "INFO"),
        log_file=os.path.expanduser(os.getenv("LOG_FILE", _DEFAULT_LOG_FILE)),
        audit_log_file=os.path.expanduser(os.getenv("AUDIT_LOG_FILE", _DEFAULT_AUDIT_LOG_FILE)),
        audit_log_max_bytes=_env_int("AUDIT_LOG_MAX_BYTES", _audit_max_bytes_raw),
        audit_log_backup_count=_env_int("AUDIT_LOG_BACKUP_COUNT", _audit_backup_raw),
        log_max_bytes=_env_int("LOG_MAX_BYTES", os.getenv("LOG_MAX_BYTES", _audit_max_bytes_raw)),
        log_backup_count=_env_int(
            "LOG_BACKUP_COUNT", os.getenv("LOG_BACKUP_COUNT", _audit_backup_raw)
        ),
        audit_signing_key=os.getenv("AUDIT_SIGNING_KEY", ""),
        allowed_repo_roots=_write_roots,
        allowed_read_roots=_read_roots,
        allowed_write_roots=_write_roots,
        write_globs=_write_globs,
        write_globs_deny=_write_globs_deny,
        allowlist_source=_allowlist_source,
        worktree_root=os.path.expanduser(
            os.getenv("GITHOST_WORKTREE_ROOT", "") or _DEFAULT_WORKTREE_ROOT
        ),
        git_signing_key=os.getenv("GIT_SIGNING_KEY", ""),
        git_agent_name=_git_agent_name,
        git_agent_email=_git_agent_email,
        git_public_name=os.getenv("GIT_PUBLIC_NAME", ""),
        git_public_email=os.getenv("GIT_PUBLIC_EMAIL", ""),
        forge_owned_owners=_forge_owned_owners,
        otel_endpoint=os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", ""),
        otel_protocol=os.getenv("OTEL_EXPORTER_OTLP_PROTOCOL", "grpc"),
        otel_service_name=os.getenv("OTEL_SERVICE_NAME", "githost-mcp"),
        removed_backend_env=[name for name in REMOVED_BACKEND_ENV if os.getenv(name) is not None],
        github_token=os.getenv("GITHUB_TOKEN", ""),
        github_owner=os.getenv("GITHUB_OWNER", ""),
        gitea_url=os.getenv("GITEA_URL", ""),
        gitea_token=os.getenv("GITEA_TOKEN", ""),
        gitea_owner=os.getenv("GITEA_OWNER", ""),
        gitlab_url=os.getenv("GITLAB_URL", "https://gitlab.com"),
        gitlab_token=os.getenv("GITLAB_TOKEN", ""),
        pypi_token=os.getenv("PYPI_TOKEN", ""),
        pypi_test_token=os.getenv("PYPI_TEST_TOKEN", ""),
        npm_token=os.getenv("NPM_TOKEN", ""),
        woodpecker_url=os.getenv("WOODPECKER_URL", ""),
        woodpecker_token=os.getenv("WOODPECKER_TOKEN", ""),
        transport=os.getenv("TRANSPORT", "stdio"),
        http_host=os.getenv("HTTP_HOST", "127.0.0.1"),
        http_port=_env_int("HTTP_PORT", http_port_raw) if http_port_raw else None,
        allow_nonloopback=os.getenv("GITHOST_MCP_ALLOW_NONLOOPBACK", "") == "1",
        auth_token=os.getenv("GITHOST_MCP_AUTH_TOKEN", ""),
    )


_config: Config | None = None
_loading: bool = False


def get_config() -> Config:
    global _config, _loading
    if _config is None:
        if _loading:
            # Re-entered while load_config() is still running — a log call made
            # during loading (e.g. a manifest-parse warning) flows through
            # structlog's credential-filter processor, which itself calls
            # get_config(). Return an empty placeholder so the filter finds no
            # tokens to scrub, instead of recursing into load_config() again.
            return Config()
        _loading = True
        try:
            _config = load_config()
        finally:
            _loading = False
        log.info(
            "allowlist_resolved",
            source=_config.allowlist_source,
            read_root_count=len(_config.allowed_read_roots),
            write_root_count=len(_config.allowed_write_roots),
            worktree_root=_config.worktree_root,
        )
    return _config


def reset_config() -> None:
    """Reset cached config — used in tests."""
    global _config, _loading
    _config = None
    _loading = False
