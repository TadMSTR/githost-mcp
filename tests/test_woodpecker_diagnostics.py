"""Woodpecker CI diagnostics (githost-scoped-2026-11 p1, Phase 2).

Fixtures follow the Woodpecker 3.x schema in doc-cache `woodpecker` rest-api-84/87/88/91/51
and the live pipeline 1235 detail recorded in Phase 0 — never what this code sends today.
The old list test asserted the params the code produced and so locked the `limit` bug in.
"""

import base64
import json
import time

import httpx
import pytest
import respx

from githost_mcp.audit import init_logging
from githost_mcp.config import reset_config

BASE = "https://ci.example.com/api"
LOOKUP_URL = f"{BASE}/repos/lookup/owner/repo"
REPO_ID = 42
REPO_URL = f"{BASE}/repos/{REPO_ID}"


@pytest.fixture(autouse=True)
def setup_env(tmp_path, monkeypatch):
    monkeypatch.setenv("WOODPECKER_URL", "https://ci.example.com")
    monkeypatch.setenv("WOODPECKER_TOKEN", "wp_fake_token_1234567890abcdef")
    monkeypatch.setenv("AUDIT_LOG_FILE", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("LOG_FILE", str(tmp_path / "app.log"))
    monkeypatch.setenv("AUDIT_SIGNING_KEY", "testsecret1234567890abcdef12345678")
    reset_config()
    init_logging()


@pytest.fixture()
def tools():
    registered = {}

    class MockMCP:
        def tool(self, fn):
            registered[fn.__name__] = fn
            return fn

    from githost_mcp.tools.woodpecker import register

    register(MockMCP())
    return registered


def _lookup():
    return respx.get(LOOKUP_URL).mock(
        return_value=httpx.Response(200, json={"id": REPO_ID, "full_name": "owner/repo"})
    )


def _step(sid, name, state, *, started=1794078592, finished=1794078600, exit_code=0, **kw):
    return {
        "id": sid,
        "pid": sid,
        "ppid": 1,
        "pipeline_id": 2653,
        "name": name,
        "type": "commands",
        "state": state,
        "exit_code": exit_code,
        "error": kw.get("error"),
        "started": started,
        "finished": finished,
        "uuid": f"01M6VPNH8MP5B3GK4B4{sid}",
        "depends_on": [],
    }


def _pipeline(steps, *, status="failure", workflow="woodpecker", extra_workflows=(), **kw):
    """Pipeline 1235's shape: global id 2653, number 1235, one `woodpecker` workflow."""
    workflows = [{"id": 2631, "name": workflow, "state": status, "children": steps}]
    workflows += list(extra_workflows)
    return {
        "id": 2653,
        "number": 1235,
        "status": status,
        "event": "push",
        "branch": "feature/deploy-guardrails",
        "ref": "refs/heads/feature/deploy-guardrails",
        "commit": "66f41cae4591c067dac338ba35c158533d6a706c",
        "message": kw.get("message", "feat: deploy guardrails"),
        "created": kw.get("created", 1794078580),
        "started": kw.get("started", 1794078590),
        "finished": kw.get("finished", 1794078803),
        "errors": kw.get(
            "errors",
            [
                {
                    "type": "bad_habit",
                    "message": "Consider adding a `when` block",
                    "is_warning": True,
                    "data": {"field": "steps.python"},
                }
            ],
        ),
        "cancel_info": kw.get("cancel_info"),
        "workflows": workflows,
    }


FAILED_1235 = [
    _step(9962, "clone", "success"),
    _step(9963, "lint-manifests", "success"),
    _step(9965, "bats", "success"),
    _step(9966, "python", "failure", exit_code=1),
]


def _log(lines):
    return [
        {"id": i, "step_id": 9966, "line": i, "time": i, "type": 0, "data": _b64(t)}
        for i, t in enumerate(lines)
    ]


def _b64(text):
    return base64.b64encode(text.encode()).decode()


def _audit_records(tmp_path):
    path = tmp_path / "audit.jsonl"
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


# --- woodpecker_list_pipelines ------------------------------------------------------------


@pytest.mark.asyncio
async def test_list_sends_perpage_not_limit(tools):
    with respx.mock:
        _lookup()
        route = respx.get(f"{REPO_URL}/pipelines").mock(return_value=httpx.Response(200, json=[]))
        await tools["woodpecker_list_pipelines"]("owner/repo", limit=2)
    params = route.calls.last.request.url.params
    assert params["perPage"] == "2"
    assert "limit" not in params


@pytest.mark.asyncio
async def test_list_returns_at_most_limit_even_if_server_ignores_perpage(tools):
    rows = [{"id": 3000 + i, "number": 100 + i, "status": "success"} for i in range(50)]
    with respx.mock:
        _lookup()
        respx.get(f"{REPO_URL}/pipelines").mock(return_value=httpx.Response(200, json=rows))
        result = await tools["woodpecker_list_pipelines"]("owner/repo", limit=2)
    assert len(result["pipelines"]) == 2


@pytest.mark.asyncio
async def test_list_forwards_every_filter_to_the_server(tools):
    with respx.mock:
        _lookup()
        route = respx.get(f"{REPO_URL}/pipelines").mock(return_value=httpx.Response(200, json=[]))
        await tools["woodpecker_list_pipelines"](
            "owner/repo",
            status="failure",
            branch="main",
            event="push, pull_request",
            ref="refs/pull/12",
            before="2026-11-07T00:00:00Z",
            after="2026-11-01T00:00:00+02:00",
        )
    params = route.calls.last.request.url.params
    assert params["status"] == "failure"
    assert params["branch"] == "main"
    assert params["event"] == "push,pull_request"
    assert params["ref"] == "refs/pull/12"
    assert params["before"] == "2026-11-07T00:00:00Z"
    assert params["after"] == "2026-11-01T00:00:00+02:00"


@pytest.mark.asyncio
async def test_list_ref_filter_is_an_exact_match(tools):
    """vikunja#1449: Woodpecker's `ref` filter is a substring match server-side."""
    rows = [
        {"id": 3001, "number": 201, "status": "success", "ref": "refs/pull/12/head"},
        {"id": 3002, "number": 202, "status": "success", "ref": "refs/pull/1/head"},
        {"id": 3003, "number": 203, "status": "failure", "ref": "refs/pull/123/head"},
        {"id": 3004, "number": 204, "status": "success", "ref": "refs/pull/1/head"},
        {"id": 3005, "number": 205, "status": "success"},  # no ref at all
    ]
    with respx.mock:
        _lookup()
        route = _paged([rows])
        result = await tools["woodpecker_list_pipelines"](
            "owner/repo", limit=5, ref="refs/pull/1/head"
        )
    assert [p["pipeline_id"] for p in result["pipelines"]] == [202, 204]
    params = route.calls.last.request.url.params
    assert params["ref"] == "refs/pull/1/head"  # still sent: it narrows the page
    assert params["perPage"] == "50"


@pytest.mark.asyncio
async def test_list_ref_filter_still_honours_limit(tools):
    rows = [{"id": 3000 + i, "number": 100 + i, "ref": "refs/pull/1/head"} for i in range(5)]
    with respx.mock:
        _lookup()
        respx.get(f"{REPO_URL}/pipelines").mock(return_value=httpx.Response(200, json=rows))
        result = await tools["woodpecker_list_pipelines"](
            "owner/repo", limit=2, ref="refs/pull/1/head"
        )
    assert [p["pipeline_id"] for p in result["pipelines"]] == [100, 101]


@pytest.mark.asyncio
async def test_list_without_ref_keeps_every_row(tools):
    rows = [
        {"id": 3001, "number": 201, "ref": "refs/pull/12/head"},
        {"id": 3002, "number": 202, "ref": "refs/heads/main"},
    ]
    with respx.mock:
        _lookup()
        route = respx.get(f"{REPO_URL}/pipelines").mock(return_value=httpx.Response(200, json=rows))
        result = await tools["woodpecker_list_pipelines"]("owner/repo", limit=7)
    assert [p["pipeline_id"] for p in result["pipelines"]] == [201, 202]
    assert route.calls.last.request.url.params["perPage"] == "7"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("arg", "value"),
    [("branch", "a..b"), ("branch", "-x"), ("branch", "a b"), ("ref", "x\n"), ("ref", "a//b")],
)
async def test_list_refuses_a_filter_validate_ref_refuses(tools, arg, value):
    """#1431 F-08: the filters follow validate_ref; such a value names no branch or ref."""
    with respx.mock:
        route = respx.get(f"{REPO_URL}/pipelines").mock(return_value=httpx.Response(200, json=[]))
        result = await tools["woodpecker_list_pipelines"]("owner/repo", **{arg: value})
    assert "error" in result
    # The refusal is validate_ref's, not a failure of some unmocked request (CR-14).
    assert "ref must" in result["error"] or "must not start with '-'" in result["error"]
    assert not route.called


@pytest.mark.asyncio
async def test_list_rows_carry_number_handle_and_commit(tools):
    row = _pipeline(FAILED_1235, message="x" * 1000)
    with respx.mock:
        _lookup()
        respx.get(f"{REPO_URL}/pipelines").mock(return_value=httpx.Response(200, json=[row]))
        result = await tools["woodpecker_list_pipelines"]("owner/repo")
    p = result["pipelines"][0]
    assert p["pipeline_id"] == 1235
    assert p["internal_id"] == 2653
    assert p["commit"] == "66f41cae4591c067dac338ba35c158533d6a706c"
    assert p["ref"] == "refs/heads/feature/deploy-guardrails"
    assert len(p["message"]) <= 301


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kwargs",
    [
        {"status": "failed"},
        {"event": "push,merge"},
        {"before": "2026-11-07"},
        {"before": "2026-11-07T00:00:00"},  # no offset: not RFC3339
        {"after": "2026-13-40T00:00:00Z"},
        {"branch": "main\nx"},
        {"branch": ""},
        {"ref": "r" * 256},
    ],
)
async def test_list_rejects_bad_filters_before_any_request(tools, kwargs):
    with respx.mock:  # no routes: any request would raise
        result = await tools["woodpecker_list_pipelines"]("owner/repo", **kwargs)
    assert "error" in result


# --- woodpecker_list_pipelines: commit filter and the bounded scan ----------------------

SHA_A = "4eb887e12c610a5080289067e77dce77c5eeb839"
SHA_B = "26da38d0c1b2a3f4e5d6c7b8a9f0e1d2c3b4a596"


def _rows(start, count, commit=SHA_B, ref="refs/heads/main"):
    return [
        {"id": 9000 + start + i, "number": start + i, "commit": commit, "ref": ref}
        for i in range(count)
    ]


def _paged(pages):
    """Serve `pages[n-1]` for ?page=n, and an empty page past the end."""

    def handler(request):
        n = int(request.url.params["page"])
        return httpx.Response(200, json=pages[n - 1] if n <= len(pages) else [])

    return respx.get(f"{REPO_URL}/pipelines").mock(side_effect=handler)


def _history(rows, cap=50):
    """Page `rows` the way Woodpecker v3.21.0 does (audit F-01).

    session.Pagination replaces a perPage above maxPageSize (50) with 50, and GetPipelines
    reads LIMIT perPage OFFSET perPage*(page-1). `cap` lets a test lower the maximum, as a
    later server could.
    """

    def handler(request):
        per = min(int(request.url.params["perPage"]), cap)
        n = int(request.url.params["page"])
        return httpx.Response(200, json=rows[per * (n - 1) : per * n])

    return respx.get(f"{REPO_URL}/pipelines").mock(side_effect=handler)


@pytest.mark.asyncio
async def test_list_commit_finds_a_match_on_a_later_page_and_never_sends_commit(tools):
    """Audit F-01's probe: the 71st newest of 120, behind a server that caps pages at 50."""
    history = _rows(100, 120)
    history[70] = {**history[70], "commit": SHA_A}
    with respx.mock:
        _lookup()
        route = _history(history)
        result = await tools["woodpecker_list_pipelines"]("owner/repo", commit=SHA_A)
    assert [p["pipeline_id"] for p in result["pipelines"]] == [170]
    assert result["scanned"] == 120
    assert result["scan_complete"] is True
    assert [c.request.url.params["page"] for c in route.calls] == ["1", "2", "3"]
    for call in route.calls:
        assert "commit" not in call.request.url.params
        assert call.request.url.params["perPage"] == "50"


@pytest.mark.asyncio
async def test_list_scan_survives_a_server_that_lowers_the_page_size(tools):
    """The end of history is never inferred from the size asked for, which the server sets."""
    history = _rows(100, 60)
    history[45] = {**history[45], "commit": SHA_A}
    with respx.mock:
        _lookup()
        route = _history(history, cap=20)
        result = await tools["woodpecker_list_pipelines"]("owner/repo", commit=SHA_A)
    assert [p["pipeline_id"] for p in result["pipelines"]] == [145]
    assert result["scanned"] == 60
    assert result["scan_complete"] is True
    assert route.call_count == 4  # three full pages of 20, then an empty one


@pytest.mark.asyncio
async def test_list_scan_of_a_history_shorter_than_one_page_is_complete(tools):
    history = _rows(100, 30)
    history[2] = {**history[2], "commit": SHA_A}
    with respx.mock:
        _lookup()
        route = _history(history)
        result = await tools["woodpecker_list_pipelines"]("owner/repo", commit=SHA_A)
    assert [p["pipeline_id"] for p in result["pipelines"]] == [102]
    assert result["scanned"] == 30
    assert result["scan_complete"] is True
    assert route.call_count == 2  # a first page of 30 could be the server's own cap


@pytest.mark.asyncio
async def test_list_commit_prefix_matches(tools):
    rows = _rows(1, 3)
    rows[1] = {**rows[1], "commit": SHA_A}
    with respx.mock:
        _lookup()
        _paged([rows])
        result = await tools["woodpecker_list_pipelines"]("owner/repo", commit=SHA_A[:7])
    assert [p["pipeline_id"] for p in result["pipelines"]] == [2]


@pytest.mark.asyncio
async def test_list_full_sha_is_an_exact_match_not_a_prefix(tools):
    """A 40-hex value is a full SHA-1 name: it must not match a SHA-256 that starts with it."""
    rows = [{"id": 1, "number": 1, "commit": SHA_A + "0" * 24}]
    with respx.mock:
        _lookup()
        _paged([rows])
        result = await tools["woodpecker_list_pipelines"]("owner/repo", commit=SHA_A)
    assert result["pipelines"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "value",
    [SHA_A[:6], SHA_A[:7].upper(), "4eb887g", "4eb887e\n", "a" * 65, "", "refs/heads/main"],
)
async def test_list_commit_refuses_a_bad_value_before_any_request(tools, value):
    with respx.mock:
        route = respx.get(f"{REPO_URL}/pipelines").mock(return_value=httpx.Response(200, json=[]))
        result = await tools["woodpecker_list_pipelines"]("owner/repo", commit=value)
    assert "commit must be" in result["error"]
    assert not route.called


@pytest.mark.asyncio
async def test_list_commit_and_ref_must_both_match(tools):
    rows = [
        {"id": 1, "number": 1, "commit": SHA_A, "ref": "refs/heads/main"},
        {"id": 2, "number": 2, "commit": SHA_A, "ref": "refs/pull/7/head"},
        {"id": 3, "number": 3, "commit": SHA_B, "ref": "refs/pull/7/head"},
    ]
    with respx.mock:
        _lookup()
        route = _paged([rows])
        result = await tools["woodpecker_list_pipelines"](
            "owner/repo", commit=SHA_A, ref="refs/pull/7/head"
        )
    assert [p["pipeline_id"] for p in result["pipelines"]] == [2]
    assert route.calls.last.request.url.params["ref"] == "refs/pull/7/head"


@pytest.mark.asyncio
async def test_list_scan_stops_at_limit_matches(tools):
    with respx.mock:
        _lookup()
        route = _history(_rows(100, 200, commit=SHA_A))
        result = await tools["woodpecker_list_pipelines"]("owner/repo", limit=3, commit=SHA_A)
    assert [p["pipeline_id"] for p in result["pipelines"]] == [100, 101, 102]
    assert route.call_count == 1
    assert result["scanned"] == 50
    # The page was full: older matches may exist, and the caller asked for at most 3.
    assert result["scan_complete"] is False


@pytest.mark.asyncio
async def test_list_scan_at_limit_on_a_short_last_page_is_complete(tools):
    history = _rows(100, 60)
    for i in (52, 55, 58):
        history[i] = {**history[i], "commit": SHA_A}
    with respx.mock:
        _lookup()
        _history(history)
        result = await tools["woodpecker_list_pipelines"]("owner/repo", limit=3, commit=SHA_A)
    assert [p["pipeline_id"] for p in result["pipelines"]] == [152, 155, 158]
    assert result["scan_complete"] is True


@pytest.mark.asyncio
async def test_list_scan_cut_at_limit_on_a_short_last_page_is_incomplete(tools):
    """Audit F-02: matches dropped at `limit` are older matches the caller never saw."""
    history = _rows(100, 60)
    for i in (52, 55, 58, 59):
        history[i] = {**history[i], "commit": SHA_A}
    with respx.mock:
        _lookup()
        _history(history)
        result = await tools["woodpecker_list_pipelines"]("owner/repo", limit=3, commit=SHA_A)
    assert [p["pipeline_id"] for p in result["pipelines"]] == [152, 155, 158]
    assert result["scan_complete"] is False


@pytest.mark.asyncio
async def test_list_scan_limit_one_with_two_pipelines_for_the_commit_is_incomplete(tools):
    """Audit F-02's example: a push and a pull_request pipeline on one commit, limit=1."""
    with respx.mock:
        _lookup()
        _history(_rows(100, 2, commit=SHA_A))
        result = await tools["woodpecker_list_pipelines"]("owner/repo", limit=1, commit=SHA_A)
    assert [p["pipeline_id"] for p in result["pipelines"]] == [100]
    assert result["scan_complete"] is False


@pytest.mark.asyncio
async def test_list_scan_stops_at_a_short_page(tools):
    with respx.mock:
        _lookup()
        route = _history(_rows(100, 62))
        result = await tools["woodpecker_list_pipelines"]("owner/repo", commit=SHA_A)
    assert result["pipelines"] == []
    assert route.call_count == 2
    assert result["scanned"] == 62
    assert result["scan_complete"] is True


@pytest.mark.asyncio
async def test_list_scan_stops_at_the_page_bound(tools):
    history = _rows(100, 400)
    history[55] = {**history[55], "commit": SHA_A}
    with respx.mock:
        _lookup()
        route = _history(history)
        result = await tools["woodpecker_list_pipelines"]("owner/repo", limit=10, commit=SHA_A)
    assert [p["pipeline_id"] for p in result["pipelines"]] == [155]
    assert route.call_count == 5
    assert result["scanned"] == 250
    assert result["scan_complete"] is False


@pytest.mark.asyncio
async def test_list_scan_stops_at_a_non_list_body_as_incomplete(tools):
    """An unreadable page proves nothing about older rows: never report it as complete."""
    page1 = _rows(100, 50)
    page1[3] = {**page1[3], "commit": SHA_A}
    with respx.mock:
        _lookup()
        route = _paged([page1, {"message": "x"}, _rows(300, 5)])
        result = await tools["woodpecker_list_pipelines"]("owner/repo", commit=SHA_A)
    assert [p["pipeline_id"] for p in result["pipelines"]] == [103]
    assert route.call_count == 2
    assert result["scanned"] == 50
    assert result["scan_complete"] is False


@pytest.mark.asyncio
async def test_list_scan_drops_a_row_repeated_by_a_page_shift(tools):
    """A pipeline created mid-scan pushes page 1's last row onto page 2."""
    page1 = _rows(100, 50)
    page1[-1] = {**page1[-1], "commit": SHA_A}
    page2 = [page1[-1], *_rows(300, 10)]
    page2[4] = {**page2[4], "commit": SHA_A}
    with respx.mock:
        _lookup()
        _paged([page1, page2])
        result = await tools["woodpecker_list_pipelines"]("owner/repo", commit=SHA_A)
    assert [p["pipeline_id"] for p in result["pipelines"]] == [149, 303]
    assert result["scanned"] == 61
    assert result["scan_complete"] is True


@pytest.mark.asyncio
async def test_list_ref_alone_now_scans_past_page_one(tools):
    """The ref filter used to read one page, so a page of near-misses hid real matches."""
    page1 = _rows(100, 50, ref="refs/pull/12/head")
    page2 = _rows(200, 50, ref="refs/pull/1/head")
    with respx.mock:
        _lookup()
        route = _paged([page1, page2])
        result = await tools["woodpecker_list_pipelines"](
            "owner/repo", limit=2, ref="refs/pull/1/head"
        )
    assert [p["pipeline_id"] for p in result["pipelines"]] == [200, 201]
    assert route.call_count == 2


@pytest.mark.asyncio
async def test_list_without_a_client_side_filter_keeps_its_shape(tools):
    with respx.mock:
        _lookup()
        route = respx.get(f"{REPO_URL}/pipelines").mock(
            return_value=httpx.Response(200, json=_rows(1, 100))
        )
        result = await tools["woodpecker_list_pipelines"]("owner/repo", limit=4, branch="main")
    assert route.call_count == 1
    assert route.calls.last.request.url.params["perPage"] == "4"
    assert set(result) == {"repo", "pipelines"}


@pytest.mark.asyncio
async def test_list_commit_is_in_the_audit_record(tools, tmp_path):
    with respx.mock:
        _lookup()
        _paged([[]])
        await tools["woodpecker_list_pipelines"]("owner/repo", commit=SHA_A[:12])
    rec = _audit_records(tmp_path)[-1]
    assert rec["tool"] == "woodpecker_list_pipelines"
    assert rec["params"]["commit"] == SHA_A[:12]
    assert rec["params"]["perPage"] == 50


# --- woodpecker_status --------------------------------------------------------------------


@pytest.mark.asyncio
async def test_status_returns_steps_errors_and_number(tools):
    with respx.mock:
        _lookup()
        respx.get(f"{REPO_URL}/pipelines/1235").mock(
            return_value=httpx.Response(200, json=_pipeline(FAILED_1235))
        )
        r = await tools["woodpecker_status"]("owner/repo", 1235)
    assert r["pipeline_id"] == 1235 and r["internal_id"] == 2653
    assert r["event"] == "push"
    assert r["commit"].startswith("66f41cae")
    python = next(s for s in r["steps"] if s["name"] == "python")
    assert python == {
        "workflow": "woodpecker",
        "name": "python",
        "type": "commands",
        "state": "failure",
        "exit_code": 1,
        "error": None,
        "started": 1794078592,
        "finished": 1794078600,
        "uuid": "01M6VPNH8MP5B3GK4B49966",
    }
    assert r["errors"] == [
        {"type": "bad_habit", "message": "Consider adding a `when` block", "is_warning": True}
    ]
    assert r["stalled_hint"] is None  # terminal pipeline


@pytest.mark.asyncio
async def test_status_stalled_hint_names_first_unfinished_step(tools):
    now = int(time.time())
    steps = [
        _step(1, "clone", "success", started=now - 100, finished=now - 95),
        _step(2, "python", "running", started=now - 90, finished=0),
        _step(3, "bats", "pending", started=0, finished=0),
    ]
    with respx.mock:
        _lookup()
        respx.get(f"{REPO_URL}/pipelines/7").mock(
            return_value=httpx.Response(200, json=_pipeline(steps, status="running"))
        )
        r = await tools["woodpecker_status"]("owner/repo", 7)
    hint = r["stalled_hint"]
    assert hint["step"] == "python" and hint["state"] == "running"
    assert 85 <= hint["seconds_in_state"] <= 120


@pytest.mark.asyncio
async def test_status_stalled_pending_step_counts_from_pipeline_start(tools):
    now = int(time.time())
    steps = [_step(1, "clone", "pending", started=0, finished=0)]
    with respx.mock:
        _lookup()
        respx.get(f"{REPO_URL}/pipelines/7").mock(
            return_value=httpx.Response(
                200, json=_pipeline(steps, status="pending", started=0, created=now - 600)
            )
        )
        r = await tools["woodpecker_status"]("owner/repo", 7)
    assert r["stalled_hint"]["since"] == now - 600


@pytest.mark.asyncio
async def test_status_cancel_info_and_step_error(tools):
    steps = [_step(1, "python", "killed", error="context canceled https://u:pw999@h.x/")]
    info = {"canceled_by_user": "ted", "canceled_by_step": "", "superseded_by": 0, "x": "y"}
    with respx.mock:
        _lookup()
        respx.get(f"{REPO_URL}/pipelines/7").mock(
            return_value=httpx.Response(
                200, json=_pipeline(steps, status="killed", cancel_info=info)
            )
        )
        r = await tools["woodpecker_status"]("owner/repo", 7)
    assert r["cancel_info"] == {
        "canceled_by_step": "",
        "canceled_by_user": "ted",
        "superseded_by": 0,
    }
    assert "pw999" not in r["steps"][0]["error"]


@pytest.mark.asyncio
async def test_status_rejects_non_positive_pipeline_id(tools):
    with respx.mock:
        r = await tools["woodpecker_status"]("owner/repo", 0)
    assert "error" in r


# --- woodpecker_get_logs ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_logs_defaults_to_failed_step_and_tail(tools, tmp_path):
    lines = [f"ok {i}" for i in range(830)] + ["  FAIL one fingerprint", "1 test(s) FAILED"]
    with respx.mock:
        _lookup()
        respx.get(f"{REPO_URL}/pipelines/1235").mock(
            return_value=httpx.Response(200, json=_pipeline(FAILED_1235))
        )
        route = respx.get(f"{REPO_URL}/logs/1235/9966").mock(
            return_value=httpx.Response(200, json=_log(lines))
        )
        r = await tools["woodpecker_get_logs"]("owner/repo", 1235)
    assert route.called
    assert r["step"] == "python" and r["selected_by"] == "first_failed"
    assert r["mode"] == "tail"
    assert r["lines"][-1] == "1 test(s) FAILED"
    assert r["total_lines"] == 832
    assert (r["returned_from"], r["returned_to"]) == (332, 832)


@pytest.mark.asyncio
async def test_get_logs_picks_running_step_when_none_failed(tools):
    steps = [_step(1, "clone", "success"), _step(2, "bats", "running", finished=0)]
    with respx.mock:
        _lookup()
        respx.get(f"{REPO_URL}/pipelines/5").mock(
            return_value=httpx.Response(200, json=_pipeline(steps, status="running"))
        )
        respx.get(f"{REPO_URL}/logs/5/2").mock(
            return_value=httpx.Response(200, json=_log(["running..."]))
        )
        r = await tools["woodpecker_get_logs"]("owner/repo", 5)
    assert r["step"] == "bats" and r["selected_by"] == "first_running"
    assert r["mode"] == "head"


@pytest.mark.asyncio
async def test_get_logs_ambiguous_step_name_lists_workflows(tools):
    other = {
        "id": 2632,
        "name": "release",
        "state": "success",
        "children": [_step(20, "python", "success")],
    }
    with respx.mock:
        _lookup()
        respx.get(f"{REPO_URL}/pipelines/1235").mock(
            return_value=httpx.Response(200, json=_pipeline(FAILED_1235, extra_workflows=[other]))
        )
        r = await tools["woodpecker_get_logs"]("owner/repo", 1235, step_name="python")
    assert "error" in r
    assert "release" in r["error"] and "woodpecker" in r["error"]


@pytest.mark.asyncio
async def test_get_logs_workflow_disambiguates(tools):
    other = {
        "id": 2632,
        "name": "release",
        "state": "success",
        "children": [_step(20, "python", "success")],
    }
    with respx.mock:
        _lookup()
        respx.get(f"{REPO_URL}/pipelines/1235").mock(
            return_value=httpx.Response(200, json=_pipeline(FAILED_1235, extra_workflows=[other]))
        )
        route = respx.get(f"{REPO_URL}/logs/1235/20").mock(
            return_value=httpx.Response(200, json=_log(["release python"]))
        )
        r = await tools["woodpecker_get_logs"](
            "owner/repo", 1235, step_name="python", workflow="release"
        )
    assert route.called
    assert r["workflow"] == "release" and r["lines"] == ["release python"]


@pytest.mark.asyncio
async def test_get_logs_unknown_workflow_lists_workflows(tools):
    with respx.mock:
        _lookup()
        respx.get(f"{REPO_URL}/pipelines/1235").mock(
            return_value=httpx.Response(200, json=_pipeline(FAILED_1235))
        )
        r = await tools["woodpecker_get_logs"]("owner/repo", 1235, workflow="nope")
    assert "error" in r and "woodpecker" in r["error"]


@pytest.mark.asyncio
async def test_get_logs_pending_step_returns_state_not_empty_lines(tools):
    steps = [_step(1, "clone", "success"), _step(2, "python", "pending", started=0, finished=0)]
    with respx.mock:  # no log route: fetching one would raise
        _lookup()
        respx.get(f"{REPO_URL}/pipelines/5").mock(
            return_value=httpx.Response(200, json=_pipeline(steps, status="running"))
        )
        r = await tools["woodpecker_get_logs"]("owner/repo", 5, step_name="python")
    assert r["state"] == "pending"
    assert r["lines"] is None
    assert "not run" in r["note"]


@pytest.mark.asyncio
async def test_get_logs_grep_returns_segments(tools):
    lines = ["ok 1", "ok 2", "not ok 3 - boom", "# expected 1", "ok 4"]
    with respx.mock:
        _lookup()
        respx.get(f"{REPO_URL}/pipelines/1235").mock(
            return_value=httpx.Response(200, json=_pipeline(FAILED_1235))
        )
        respx.get(f"{REPO_URL}/logs/1235/9966").mock(
            return_value=httpx.Response(200, json=_log(lines))
        )
        r = await tools["woodpecker_get_logs"]("owner/repo", 1235, grep="not ok", context=1)
    assert r["segments"] == [
        {"from": 1, "to": 4, "lines": ["ok 2", "not ok 3 - boom", "# expected 1"]}
    ]


@pytest.mark.asyncio
async def test_get_logs_audit_records_params_never_grep_text_or_content(tools, tmp_path):
    lines = ["SECRETLINE-content-abc", "needle-xyz"]
    with respx.mock:
        _lookup()
        respx.get(f"{REPO_URL}/pipelines/1235").mock(
            return_value=httpx.Response(200, json=_pipeline(FAILED_1235))
        )
        respx.get(f"{REPO_URL}/logs/1235/9966").mock(
            return_value=httpx.Response(200, json=_log(lines))
        )
        await tools["woodpecker_get_logs"]("owner/repo", 1235, grep="needle-xyz")
    raw = (tmp_path / "audit.jsonl").read_text()
    assert "needle-xyz" not in raw
    assert "SECRETLINE" not in raw
    rec = _audit_records(tmp_path)[-1]
    assert rec["tool"] == "woodpecker_get_logs"
    assert rec["params"]["grep"] is True
    app_log = tmp_path / "app.log"
    if app_log.exists():
        assert "SECRETLINE" not in app_log.read_text()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kwargs",
    [{"mode": "middle"}, {"context": 21}, {"grep": "x" * 201}, {"grep": "a\x00b"}, {"limit": 0}],
)
async def test_get_logs_rejects_bad_view_args_before_any_request(tools, kwargs):
    with respx.mock:
        r = await tools["woodpecker_get_logs"]("owner/repo", 1235, **kwargs)
    assert "error" in r


# --- woodpecker_restart -------------------------------------------------------------------


@pytest.mark.asyncio
async def test_restart_sends_no_override_and_returns_new_number(tools):
    new = _pipeline([], status="pending")
    new.update({"id": 2700, "number": 1250})
    with respx.mock:
        _lookup()
        route = respx.post(f"{REPO_URL}/pipelines/1235").mock(
            return_value=httpx.Response(200, json=new)
        )
        r = await tools["woodpecker_restart"]("owner/repo", 1235)
    req = route.calls.last.request
    assert dict(req.url.params) == {}
    assert req.content == b""
    assert r["pipeline_id"] == 1250 and r["internal_id"] == 2700
    assert r["restarted_from"] == 1235
    assert r["event"] == "push"


@pytest.mark.asyncio
async def test_restart_reports_server_error(tools):
    with respx.mock:
        _lookup()
        respx.post(f"{REPO_URL}/pipelines/1235").mock(
            return_value=httpx.Response(404, text="pipeline not found")
        )
        r = await tools["woodpecker_restart"]("owner/repo", 1235)
    assert "404" in r["error"]


@pytest.mark.asyncio
async def test_restart_rejects_bad_repo(tools):
    r = await tools["woodpecker_restart"]("../etc", 1)
    assert "error" in r


# --- woodpecker_pipeline_config -----------------------------------------------------------


CONFIG = "steps:\n  python:\n    image: python:3.12\n    environment:\n      TOKEN:\n" + (
    "        from_secret: gh_token\n"
)


@pytest.mark.asyncio
async def test_config_decodes_base64_and_lists_files(tools):
    body = [
        {"hash": "ee89", "name": "woodpecker", "data": _b64(CONFIG)},
        {"hash": "ff00", "name": "release", "data": _b64("steps: {}\n")},
    ]
    with respx.mock:
        _lookup()
        respx.get(f"{REPO_URL}/pipelines/1235/config").mock(
            return_value=httpx.Response(200, json=body)
        )
        r = await tools["woodpecker_pipeline_config"]("owner/repo", 1235)
        r2 = await tools["woodpecker_pipeline_config"]("owner/repo", 1235, file="release")
    assert r["files"] == ["woodpecker", "release"]
    assert r["file"] == "woodpecker"
    assert r["lines"][0] == "steps:"
    assert "from_secret: gh_token" in r["lines"][-1]
    assert r2["lines"] == ["steps: {}"]


@pytest.mark.asyncio
async def test_config_accepts_int_array_encoding(tools):
    body = [{"hash": "x", "name": "woodpecker", "data": list(b"a: 1\n")}]
    with respx.mock:
        _lookup()
        respx.get(f"{REPO_URL}/pipelines/1/config").mock(
            return_value=httpx.Response(200, json=body)
        )
        r = await tools["woodpecker_pipeline_config"]("owner/repo", 1)
    assert r["lines"] == ["a: 1"]


@pytest.mark.asyncio
async def test_config_unknown_file_lists_files(tools):
    body = [{"hash": "x", "name": "woodpecker", "data": _b64("a: 1\n")}]
    with respx.mock:
        _lookup()
        respx.get(f"{REPO_URL}/pipelines/1/config").mock(
            return_value=httpx.Response(200, json=body)
        )
        r = await tools["woodpecker_pipeline_config"]("owner/repo", 1, file="other")
    assert "error" in r and "woodpecker" in r["error"]


@pytest.mark.asyncio
async def test_config_is_scrubbed(tools):
    body = [{"hash": "x", "name": "w", "data": _b64("url: https://bob:hunter2pw@h.x/r\n")}]
    with respx.mock:
        _lookup()
        respx.get(f"{REPO_URL}/pipelines/1/config").mock(
            return_value=httpx.Response(200, json=body)
        )
        r = await tools["woodpecker_pipeline_config"]("owner/repo", 1)
    assert "hunter2pw" not in r["lines"][0]


# --- woodpecker_queue_info ----------------------------------------------------------------


def _task(repo_id, number, name, agent=""):
    return {
        "id": "t1",
        "repo_id": repo_id,
        "pipeline_id": 9000,
        "pipeline_number": number,
        "name": name,
        "agent_name": agent,
        "agent_id": 3,
        "created": int(time.time()) - 30,
        "labels": {"repo": "owner/repo", "secret-ish": "do-not-return"},
        "dependencies": [],
        "run_on": [],
    }


@pytest.mark.asyncio
async def test_queue_info_filters_by_repo_and_drops_labels(tools):
    body = {
        "paused": False,
        "pending": [_task(REPO_ID, 1250, "woodpecker"), _task(7, 3, "other")],
        "running": [_task(REPO_ID, 1249, "woodpecker", agent="agent-1")],
        "waiting_on_deps": [],
        "stats": {"worker_count": 2, "pending_count": 2, "running_count": 1},
    }
    with respx.mock:
        _lookup()
        respx.get(f"{BASE}/queue/info").mock(return_value=httpx.Response(200, json=body))
        r = await tools["woodpecker_queue_info"]("owner/repo")
    assert [p["pipeline_id"] for p in r["pending"]] == [1250]
    assert r["running"][0]["agent_name"] == "agent-1"
    assert 25 <= r["running"][0]["age_seconds"] <= 60
    assert "do-not-return" not in json.dumps(r)
    assert r["stats"]["worker_count"] == 2


@pytest.mark.asyncio
async def test_queue_info_without_repo_returns_all(tools):
    body = {"pending": [_task(1, 1, "a"), _task(2, 2, "b")], "running": []}
    with respx.mock:
        respx.get(f"{BASE}/queue/info").mock(return_value=httpx.Response(200, json=body))
        r = await tools["woodpecker_queue_info"]()
    assert len(r["pending"]) == 2


@pytest.mark.asyncio
async def test_queue_info_non_admin_is_a_clear_error(tools):
    with respx.mock:
        respx.get(f"{BASE}/queue/info").mock(return_value=httpx.Response(403))
        r = await tools["woodpecker_queue_info"]()
    assert "authorization denied" in r["error"]


# --- pre-audit fixes: body cap (IV-14) and validator anchors (IV-23, IV-70) ---------------


@pytest.mark.asyncio
async def test_get_logs_refuses_a_body_past_the_cap(tools, monkeypatch):
    from githost_mcp import logview

    monkeypatch.setattr(logview, "DOWNLOAD_MAX", 200)
    with respx.mock:
        _lookup()
        respx.get(f"{REPO_URL}/pipelines/1235").mock(
            return_value=httpx.Response(200, json=_pipeline(FAILED_1235))
        )
        respx.get(f"{REPO_URL}/logs/1235/9966").mock(
            return_value=httpx.Response(200, json=_log([f"line {i}" for i in range(100)]))
        )
        r = await tools["woodpecker_get_logs"]("owner/repo", 1235)
    assert "larger than" in r["error"]


@pytest.mark.asyncio
async def test_config_refuses_a_body_past_the_cap(tools, monkeypatch):
    from githost_mcp import logview

    monkeypatch.setattr(logview, "DOWNLOAD_MAX", 50)
    body = [{"hash": "x", "name": "w", "data": _b64("a: 1\n" * 100)}]
    with respx.mock:
        _lookup()
        respx.get(f"{REPO_URL}/pipelines/1/config").mock(
            return_value=httpx.Response(200, json=body)
        )
        r = await tools["woodpecker_pipeline_config"]("owner/repo", 1)
    assert "larger than" in r["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("repo", ["../..", "./repo", "owner/..", "owner/.", "owner/repo\n"])
async def test_every_tool_refuses_dot_segments_and_trailing_newline(tools, repo):
    with respx.mock:  # no routes: any request would raise
        for name, args in [
            ("woodpecker_status", (repo, 1)),
            ("woodpecker_get_logs", (repo, 1)),
            ("woodpecker_list_pipelines", (repo,)),
            ("woodpecker_restart", (repo, 1)),
            ("woodpecker_pipeline_config", (repo, 1)),
            ("woodpecker_queue_info", (repo,)),
        ]:
            r = await tools[name](*args)
            # The format error, not a failed request: with no routes mocked, a request that
            # got through would also come back as an error.
            assert "'owner/repo' format" in r.get("error", ""), name


@pytest.mark.asyncio
async def test_list_rejects_rfc3339_with_trailing_newline(tools):
    with respx.mock:
        r = await tools["woodpecker_list_pipelines"]("owner/repo", before="2026-11-07T00:00:00Z\n")
    assert "RFC3339" in r.get("error", "")
