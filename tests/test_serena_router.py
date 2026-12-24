from __future__ import annotations

import ast
import asyncio
import subprocess
import sys
from pathlib import Path

import pytest

from hooks.serena_router.binding import ROOT_ARG

# The MCP SDK loads inside the tests: every worker of a shard collects this file, one worker runs every file that loads it.
pytestmark = pytest.mark.xdist_group("mcp-sdk")

FAKE = Path(__file__).parent / "fixtures" / "fake_serena.py"
OPT_IN = {"read_file", "search_for_pattern"}


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> dict[str, Path]:
    primary = tmp_path / "primary"
    primary.mkdir()
    _git(primary, "init", "-q", "-b", "dev")
    _git(primary, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "init")
    for name in ("a", "b"):
        _git(primary, "worktree", "add", "-q", "-b", name, str(tmp_path / f"wt-{name}"))
    return {"primary": primary, "a": tmp_path / "wt-a", "b": tmp_path / "wt-b"}


@pytest.fixture
async def router():
    from hooks.serena_router.pool import BackendConfig, Pool, probe_tools

    config = BackendConfig(command=(sys.executable, str(FAKE)), start_timeout=30)
    pool = Pool(config)
    tools = await probe_tools(config)
    yield pool, tools
    await pool.close()


def connect(router):
    from mcp.shared.memory import create_connected_server_and_client_session

    from hooks.serena_router.server import build_server

    pool, tools = router
    return create_connected_server_and_client_session(build_server(pool, tools))


def _text(result) -> str:
    return "\n".join(c.text for c in result.content if getattr(c, "type", "") == "text")


def test_backend_starts_when_the_sdk_was_imported_under_captured_stderr():
    script = (
        "import asyncio, io, sys\n"
        "sys.stderr = io.StringIO()\n"
        "from hooks.serena_router.pool import BackendConfig, probe_tools\n"
        "sys.stderr = sys.__stderr__\n"
        f"config = BackendConfig(command=(sys.executable, {str(FAKE)!r}), start_timeout=30)\n"
        "assert asyncio.run(probe_tools(config))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script], cwd=Path(__file__).parents[1], capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr


async def test_each_session_edits_only_its_own_worktree(router, repo):
    async with connect(router) as a, connect(router) as b:
        await a.call_tool("activate_project", {"project": str(repo["a"])})
        await b.call_tool("activate_project", {"project": str(repo["b"])})
        await a.call_tool("replace_content", {"relative_path": "f.txt", "repl": "from-a"})
        await b.call_tool("replace_content", {"relative_path": "f.txt", "repl": "from-b"})
        assert (repo["a"] / "f.txt").read_text() == "from-a"
        assert (repo["b"] / "f.txt").read_text() == "from-b"
        assert not (repo["primary"] / "f.txt").exists()


@pytest.mark.feature("serena-router-routes-each-call-by-its-carried-root")
async def test_one_session_routes_each_call_by_the_root_it_carries(router, repo):
    async with connect(router) as session:
        await session.call_tool("activate_project", {"project": str(repo["a"])})
        await session.call_tool("activate_project", {"project": str(repo["b"])})
        edit = await session.call_tool(
            "replace_content", {"relative_path": "f.txt", "repl": "from-a", ROOT_ARG: str(repo["a"])}
        )
        carried_read = await session.call_tool("find_symbol", {ROOT_ARG: str(repo["a"])})
        session_read = await session.call_tool("find_symbol", {})
    assert not edit.isError
    assert _text(edit) == f"OK\n(applied in {repo['a']})"
    assert (repo["a"] / "f.txt").read_text() == "from-a"
    assert not (repo["b"] / "f.txt").exists()
    assert _text(carried_read) == f"root={repo['a']}"
    assert _text(session_read) == f"root={repo['b']}"


@pytest.mark.feature("serena-router-routes-each-call-by-its-carried-root")
async def test_a_carried_primary_root_refuses_edits_on_a_worktree_session(router, repo):
    async with connect(router) as session:
        await session.call_tool("activate_project", {"project": str(repo["a"])})
        edit = await session.call_tool(
            "replace_content", {"relative_path": "f.txt", "repl": "refused", ROOT_ARG: str(repo["primary"])}
        )
    assert edit.isError
    assert _text(edit) == (
        f"Refused: replace_content edits files and this session is bound to the primary checkout "
        f"{repo['primary']}. Activate the absolute path of your worktree first."
    )
    assert not (repo["primary"] / "f.txt").exists()
    assert not (repo["a"] / "f.txt").exists()


@pytest.mark.feature("serena-router-routes-each-call-by-its-carried-root")
async def test_a_carried_root_that_is_no_checkout_is_refused_with_the_activation_hint(router, repo, tmp_path):
    from hooks.serena_router.server import UNBOUND

    outside = tmp_path / "outside"
    outside.mkdir()
    async with connect(router) as session:
        await session.call_tool("activate_project", {"project": str(repo["a"])})
        await session.call_tool("activate_project", {"project": str(repo["b"])})
        _git(repo["primary"], "worktree", "remove", "--force", str(repo["b"]))
        stray = await session.call_tool("find_symbol", {ROOT_ARG: str(outside)})
        removed = await session.call_tool("find_symbol", {ROOT_ARG: str(repo["b"])})
        carried = await session.call_tool("find_symbol", {ROOT_ARG: str(repo["a"])})
    assert stray.isError
    assert _text(stray) == f"{outside} is not inside a git checkout. {UNBOUND}"
    assert removed.isError
    assert _text(removed) == f"{repo['b']} does not exist. {UNBOUND}"
    assert _text(carried) == f"root={repo['a']}"


async def test_child_read_inherits_parent_worktree_without_activation(router, repo):
    parent_meta = {"sessionId": "parent", "threadId": "parent"}
    child_meta = {"sessionId": "parent", "threadId": "child"}
    async with connect(router) as parent, connect(router) as child, connect(router) as unrelated:
        await parent.call_tool("activate_project", {"project": str(repo["a"])}, meta=parent_meta)
        result = await child.call_tool("find_symbol", {"name_path_pattern": "Binding"}, meta=child_meta)
        assert not result.isError
        assert _text(result) == f"root={repo['a']}"
        isolated = await unrelated.call_tool("find_symbol", {}, meta={"sessionId": "other", "threadId": "other-child"})
        assert isolated.isError
        assert "No project" in _text(isolated)
        await parent.call_tool("activate_project", {"project": str(repo["b"])}, meta=parent_meta)
        moved = await child.call_tool("find_symbol", {}, meta=child_meta)
        assert _text(moved) == f"root={repo['b']}"
        await child.call_tool("activate_project", {"project": str(repo["a"])}, meta=child_meta)
        explicit = await child.call_tool("find_symbol", {}, meta=child_meta)
        assert _text(explicit) == f"root={repo['a']}"
        parent_read = await parent.call_tool("find_symbol", {}, meta=parent_meta)
        assert _text(parent_read) == f"root={repo['b']}"


async def test_child_inherits_primary_read_restriction_and_removed_worktree(router, repo):
    from hooks.serena_router.server import UNBOUND

    parent_meta = {"sessionId": "parent", "threadId": "parent"}
    child_meta = {"sessionId": "parent", "threadId": "child"}
    async with connect(router) as parent, connect(router) as child:
        await parent.call_tool("activate_project", {"project": str(repo["primary"])}, meta=parent_meta)
        read = await child.call_tool("find_symbol", {}, meta=child_meta)
        assert _text(read) == f"root={repo['primary']}"
        edit = await child.call_tool("replace_content", {"relative_path": "f.txt", "repl": "refused"}, meta=child_meta)
        assert edit.isError
        assert "primary checkout" in _text(edit)
        await parent.call_tool("activate_project", {"project": str(repo["a"])}, meta=parent_meta)
        _git(repo["primary"], "worktree", "remove", "--force", str(repo["a"]))
        removed = await child.call_tool("find_symbol", {}, meta=child_meta)
        assert removed.isError
        assert UNBOUND in _text(removed)
        parent_read = await parent.call_tool("find_symbol", {}, meta=parent_meta)
        assert parent_read.isError
        assert UNBOUND in _text(parent_read)


async def test_child_cannot_supply_another_child_as_the_root(router, repo):
    async with connect(router) as first, connect(router) as second:
        await first.call_tool(
            "activate_project", {"project": str(repo["a"])}, meta={"sessionId": "parent", "threadId": "first"}
        )
        result = await second.call_tool("find_symbol", {}, meta={"sessionId": "parent", "threadId": "second"})
        assert result.isError
        assert "No project" in _text(result)


@pytest.mark.parametrize(
    "meta",
    [
        None,
        {},
        {"sessionId": "parent"},
        {"threadId": "child"},
        {"sessionId": "", "threadId": "child"},
        {"sessionId": 7, "threadId": "child"},
        {"sessionId": ["parent"], "threadId": "child"},
        {"sessionId": "parent", "threadId": ""},
        {"sessionId": "parent", "threadId": 7},
    ],
)
async def test_child_requires_complete_string_identity(router, repo, meta):
    async with connect(router) as parent, connect(router) as child:
        await parent.call_tool(
            "activate_project", {"project": str(repo["a"])}, meta={"sessionId": "parent", "threadId": "parent"}
        )
        result = await child.call_tool("find_symbol", {}, meta=meta)
        assert result.isError
        assert "No project" in _text(result)


async def test_edit_refused_while_unbound(router, repo):
    from hooks.serena_router.server import UNBOUND

    async with connect(router) as session:
        result = await session.call_tool("replace_content", {"relative_path": "f.txt", "repl": "x"})
        assert result.isError
        assert UNBOUND in _text(result)


async def test_edit_refused_on_primary_checkout(router, repo):
    async with connect(router) as session:
        activated = await session.call_tool("activate_project", {"project": str(repo["primary"])})
        assert "primary checkout" in _text(activated)
        result = await session.call_tool("replace_content", {"relative_path": "f.txt", "repl": "x"})
        assert result.isError
        assert not (repo["primary"] / "f.txt").exists()


async def test_reads_allowed_on_primary_checkout(router, repo):
    async with connect(router) as session:
        await session.call_tool("activate_project", {"project": str(repo["primary"])})
        result = await session.call_tool("find_symbol", {"name_path_pattern": "x"})
        assert not result.isError
        assert f"root={repo['primary'].resolve()}" in _text(result)


async def test_relative_activation_refused(router, repo):
    async with connect(router) as session:
        result = await session.call_tool("activate_project", {"project": "wt-a"})
        assert result.isError
        assert "absolute path" in _text(result)


async def test_unannotated_tool_counts_as_edit(router):
    from hooks.serena_router.server import edit_tools

    _, tools = router
    edits = edit_tools(tools)
    assert "mystery" in edits
    assert "replace_content" in edits
    assert "find_symbol" not in edits


async def _appears(path: Path) -> None:
    while not path.exists():
        await asyncio.sleep(0.005)


async def test_slow_backend_does_not_block_another(router, repo, tmp_path):
    started, release = tmp_path / "started", tmp_path / "release"
    async with connect(router) as a, connect(router) as b:
        await a.call_tool("activate_project", {"project": str(repo["a"])})
        await b.call_tool("activate_project", {"project": str(repo["b"])})
        slow = asyncio.create_task(a.call_tool("slow", {"started": str(started), "release": str(release)}))
        try:
            await asyncio.wait_for(_appears(started), timeout=5)
            await asyncio.wait_for(b.call_tool("find_symbol", {}), timeout=5)
            assert not slow.done()
        finally:
            release.touch()
        await slow


async def test_release_stops_backend_and_next_call_restarts_it(router, repo):
    pool, _ = router
    async with connect(router) as session:
        await session.call_tool("activate_project", {"project": str(repo["a"])})
        root = repo["a"].resolve()
        assert await pool.release(root)
        assert pool.snapshot() == []
        result = await session.call_tool("find_symbol", {})
        assert not result.isError
        assert [r["root"] for r in pool.snapshot()] == [str(root)]


async def test_removed_worktree_unbinds_the_session(router, repo):
    from hooks.serena_router.server import UNBOUND

    async with connect(router) as session:
        await session.call_tool("activate_project", {"project": str(repo["a"])})
        _git(repo["primary"], "worktree", "remove", "--force", str(repo["a"]))
        result = await session.call_tool("find_symbol", {})
        assert result.isError
        assert UNBOUND in _text(result)


async def test_untracked_serena_dir_is_excluded(router, repo):
    async with connect(router) as session:
        await session.call_tool("activate_project", {"project": str(repo["a"])})
        exclude = repo["primary"] / ".git" / "info" / "exclude"
        assert ".serena/" in exclude.read_text().splitlines()


async def test_worktree_inherits_the_primary_checkout_serena_config(router, repo):
    config = repo["primary"] / ".serena" / "project.yml"
    config.parent.mkdir()
    config.write_text('language_servers: ["python"]\n')
    async with connect(router) as session:
        await session.call_tool("activate_project", {"project": str(repo["a"])})
    assert (repo["a"] / ".serena" / "project.yml").read_text() == 'language_servers: ["python"]\n'


def test_app_bounds_idle_sessions():
    from hooks.serena_router.app import SESSION_IDLE_SECONDS, build_app
    from hooks.serena_router.pool import BackendConfig, Pool

    app = build_app(Pool(BackendConfig(command=(sys.executable, str(FAKE)))), [])
    assert app.state.session_manager.session_idle_timeout == SESSION_IDLE_SECONDS


async def _listed_over_http(router, path: str, monkeypatch) -> set[str]:
    import json

    import httpx

    from hooks.serena_router import app as router_app

    async def wait(_delay):
        await asyncio.Event().wait()

    monkeypatch.setattr(router_app, "scheduled_wait", wait)
    app = router_app.build_app(*router)
    headers = {"Accept": "application/json, text/event-stream"}
    init = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}},
    }
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://router") as client,
    ):
        started = await client.post(path, json=init, headers=headers)
        headers["mcp-session-id"] = started.headers["mcp-session-id"]
        await client.post(path, json={"jsonrpc": "2.0", "method": "notifications/initialized"}, headers=headers)
        listed = await client.post(path, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, headers=headers)
    data = [line.removeprefix("data:") for line in listed.text.splitlines() if line.startswith("data:")]
    return {tool["name"] for tool in json.loads(data[-1])["result"]["tools"]}


def _reply(response) -> dict:
    import json

    data = [line.removeprefix("data:") for line in response.text.splitlines() if line.startswith("data:")]
    return json.loads(data[-1] if data else response.text)


@pytest.fixture
async def http(router, monkeypatch):
    """A client of the router's one HTTP app, and an opener of sessions on it."""
    import httpx

    from hooks.serena_router import app as router_app

    async def wait(_delay):
        await asyncio.Event().wait()

    monkeypatch.setattr(router_app, "scheduled_wait", wait)
    app = router_app.build_app(*router)
    accept = {"Accept": "application/json, text/event-stream"}
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://router", headers=accept) as client,
    ):

        async def opened():
            client_info = {"name": "t", "version": "0"}
            params = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": client_info}
            init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": params}
            session = {"mcp-session-id": (await client.post("/mcp", json=init)).headers["mcp-session-id"]}
            await client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}, headers=session)

            async def call(name, **arguments):
                params = {"name": name, "arguments": arguments}
                body = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": params}
                return _reply(await client.post("/mcp", json=body, headers=session))["result"]

            return call

        yield client, opened


@pytest.mark.feature("serena-router-session-worktree")
async def test_two_sessions_of_one_router_edit_only_their_own_worktrees(http, repo):
    _, opened = http
    first, second, unbound = await opened(), await opened(), await opened()
    await first("activate_project", project=str(repo["a"]))
    await second("activate_project", project=str(repo["b"]))
    await first("replace_content", relative_path="f.txt", repl="from-a")
    await second("replace_content", relative_path="f.txt", repl="from-b")
    assert (repo["a"] / "f.txt").read_text() == "from-a"
    assert (repo["b"] / "f.txt").read_text() == "from-b"
    refused = await unbound("replace_content", relative_path="f.txt", repl="from-nobody")
    assert refused["isError"] is True
    assert "No project is active" in refused["content"][0]["text"]


@pytest.mark.feature("serena-router-session-worktree")
async def test_the_router_refuses_the_protocol_revision_that_has_no_sessions(http):
    client, _ = http
    body = {"jsonrpc": "2.0", "id": 1, "method": "server/discover", "params": {}}
    response = await client.post("/mcp", json=body, headers={"mcp-protocol-version": "2026-07-28"})
    assert response.status_code == 400
    assert "2025-11-25" in _reply(response)["error"]["message"]


async def test_default_listing_hides_the_opt_in_tools(router):
    async with connect(router) as session:
        names = {tool.name for tool in (await session.list_tools()).tools}
    assert "find_symbol" in names
    assert not names & OPT_IN


async def test_mcp_endpoint_hides_the_opt_in_tools_without_a_query(router, monkeypatch):
    names = await _listed_over_http(router, "/mcp", monkeypatch)
    assert "find_symbol" in names
    assert not names & OPT_IN


async def test_mcp_endpoint_lists_the_opt_in_tools_its_query_names(router, monkeypatch):
    assert await _listed_over_http(router, "/mcp?tools=read_file,search_for_pattern", monkeypatch) >= OPT_IN | {
        "find_symbol"
    }
    assert OPT_IN - await _listed_over_http(router, "/mcp?tools=read_file", monkeypatch) == {"search_for_pattern"}


def test_listed_ignores_names_outside_the_opt_in_set():
    from mcp.types import Tool

    from hooks.serena_router.server import listed

    tools = [Tool(name=name, inputSchema={"type": "object"}) for name in ("find_symbol", "read_file", "mystery")]
    assert [t.name for t in listed(tools, [])] == ["find_symbol", "mystery"]
    assert [t.name for t in listed(tools, ["mystery,", "read_file"])] == ["find_symbol", "read_file", "mystery"]


def test_fake_backend_imports_only_the_standard_library():
    tree = ast.parse(FAKE.read_text())
    modules = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    modules |= {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
    assert {m.split(".")[0] for m in modules} <= sys.stdlib_module_names


async def test_eviction_runs_only_after_a_scheduler_signal(monkeypatch):
    from unittest.mock import AsyncMock

    from hooks.serena_router import app

    calls = []
    pool = type("Pool", (), {"evict_idle": AsyncMock(side_effect=lambda: calls.append("evict"))})()

    async def wait(delay):
        calls.append(delay)
        if len(calls) > 1:
            raise asyncio.CancelledError

    monkeypatch.setattr(app, "scheduled_wait", wait)
    with pytest.raises(asyncio.CancelledError):
        await app._evict_forever(pool)
    assert calls == [app.EVICT_EVERY_SECONDS, "evict", app.EVICT_EVERY_SECONDS]
    pool.evict_idle.assert_awaited_once_with()


async def test_app_shutdown_awaits_eviction_cleanup_before_closing_the_pool(monkeypatch):
    from hooks.serena_router import app as router_app
    from hooks.serena_router.pool import BackendConfig, Pool

    started, finished = asyncio.Event(), asyncio.Event()

    async def evict(_pool):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            finished.set()

    async def close():
        assert finished.is_set()

    pool = Pool(BackendConfig(command=(sys.executable, str(FAKE))))
    monkeypatch.setattr(router_app, "_evict_forever", evict)
    monkeypatch.setattr(pool, "close", close)
    app = router_app.build_app(pool, [])
    async with app.router.lifespan_context(app):
        await asyncio.wait_for(started.wait(), timeout=1)
    assert finished.is_set()


async def test_app_shutdown_closes_the_pool_when_eviction_failed(monkeypatch):
    from unittest.mock import AsyncMock

    from hooks.serena_router import app as router_app
    from hooks.serena_router.pool import BackendConfig, Pool

    started = asyncio.Event()

    async def evict(_pool):
        started.set()
        raise RuntimeError("eviction failed")

    pool = Pool(BackendConfig(command=(sys.executable, str(FAKE))))
    close = AsyncMock()
    monkeypatch.setattr(router_app, "_evict_forever", evict)
    monkeypatch.setattr(pool, "close", close)
    app = router_app.build_app(pool, [])
    with pytest.raises(ExceptionGroup) as caught:
        async with app.router.lifespan_context(app):
            await asyncio.wait_for(started.wait(), timeout=1)
    close.assert_awaited_once_with()
    assert caught.value.exceptions[0].args == ("eviction failed",)
