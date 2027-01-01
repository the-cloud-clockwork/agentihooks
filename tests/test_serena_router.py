from __future__ import annotations

import ast
import asyncio
import json
import shutil
import subprocess
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from hooks.serena_router.binding import ROOT_ARG

if TYPE_CHECKING:
    import httpx2 as httpx
    from mcp.types import CallToolResult, Tool

    from hooks.serena_router.pool import Pool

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


class Session:
    """One MCP session on the router's HTTP app."""

    def __init__(self, client: httpx.AsyncClient, path: str) -> None:
        self.client, self.path, self.headers = client, path, dict[str, str]()

    async def post(self, method: str, params: dict[str, Any], **message: Any) -> httpx.Response:
        body = {"jsonrpc": "2.0", "method": method, "params": params, **message}
        return await self.client.post(self.path, json=body, headers=self.headers)

    async def call_tool(
        self, name: str, arguments: dict[str, Any], meta: dict[str, Any] | None = None
    ) -> CallToolResult:
        from mcp.types import CallToolResult

        params = {"name": name, "arguments": arguments, **({} if meta is None else {"_meta": meta})}
        return CallToolResult.model_validate(_reply(await self.post("tools/call", params, id=2))["result"])

    async def tool_names(self) -> set[str]:
        return {tool["name"] for tool in _reply(await self.post("tools/list", {}, id=2))["result"]["tools"]}


def _reply(response: httpx.Response) -> dict[str, Any]:
    data = [line.removeprefix("data:") for line in response.text.splitlines() if line.startswith("data:")]
    return json.loads(data[-1] if data else response.text)


async def opened(client: httpx.AsyncClient, path: str = "/mcp") -> Session:
    session = Session(client, path)
    params = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}
    started = await session.post("initialize", params, id=1)
    session.headers["mcp-session-id"] = started.headers["mcp-session-id"]
    await session.post("notifications/initialized", {})
    return session


@asynccontextmanager
async def serving(router: tuple[Pool, list[Tool]]) -> AsyncIterator[httpx.AsyncClient]:
    """A client of the router's HTTP app, without the pool eviction its lifespan runs."""
    import httpx2 as httpx

    from hooks.serena_router.app import build_app

    app = build_app(*router)
    accept = {"Accept": "application/json, text/event-stream"}
    async with (
        app.state.session_manager.run(),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://router", headers=accept) as client,
    ):
        yield client


@asynccontextmanager
async def connect(router: tuple[Pool, list[Tool]]) -> AsyncIterator[Session]:
    async with serving(router) as client:
        yield await opened(client)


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


@pytest.mark.feature("serena-router-installed-launcher")
async def test_an_old_checkout_starts_the_installed_launcher_and_answers_a_symbol(
    repo: dict[str, Path], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from hooks.serena_router.pool import BackendConfig, Pool
    from scripts import owned_exec, owned_launches

    command = owned_exec.command

    def without_site(argv: list[str], **kwargs: Any) -> tuple[tuple[str, ...], dict[str, str]]:
        wrapped, env = command(argv, **kwargs)
        return (wrapped[0], "-S", *wrapped[1:]), env

    monkeypatch.setattr(owned_exec, "command", without_site)
    root = repo["a"].resolve()
    package = root / "scripts"
    package.mkdir()
    (package / "__init__.py").write_text("")
    assert not (package / "owned_exec.py").exists()
    home = tmp_path / "owned"
    monkeypatch.setattr(owned_launches, "state_home", lambda value=None: home if value is None else value)
    pool = Pool(BackendConfig(command=(sys.executable, str(FAKE)), start_timeout=30))
    try:
        backend = await pool.get(root)
        result = await backend.call("find_symbol", {"name_path_pattern": "parked"})
        assert not result.is_error
        assert _text(result) == f"root={root}"
        assert await pool.get(root) is backend
        records = owned_launches.read_records(home)
        assert len(records) == 1
        record = records[0]
        assert record["kind"] == "serena-server"
        assert record["identity"] is not None
        assert record["identity"] == owned_launches.identity(record["identity"]["pid"], Path("/proc"))
        assert await pool.release(root)
        assert not backend.alive
        assert pool.snapshot() == []
        assert owned_launches.identity(record["identity"]["pid"], Path("/proc")) is None
    finally:
        await pool.close()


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
    assert not edit.is_error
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
    assert edit.is_error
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
    assert stray.is_error
    assert _text(stray) == f"{outside} is not inside a git checkout. {UNBOUND}"
    assert removed.is_error
    assert _text(removed) == f"{repo['b']} does not exist. {UNBOUND}"
    assert _text(carried) == f"root={repo['a']}"


async def test_child_read_inherits_parent_worktree_without_activation(router, repo):
    parent_meta = {"sessionId": "parent", "threadId": "parent"}
    child_meta = {"sessionId": "parent", "threadId": "child"}
    async with connect(router) as parent, connect(router) as child, connect(router) as unrelated:
        await parent.call_tool("activate_project", {"project": str(repo["a"])}, meta=parent_meta)
        result = await child.call_tool("find_symbol", {"name_path_pattern": "Binding"}, meta=child_meta)
        assert not result.is_error
        assert _text(result) == f"root={repo['a']}"
        isolated = await unrelated.call_tool("find_symbol", {}, meta={"sessionId": "other", "threadId": "other-child"})
        assert isolated.is_error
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
        assert edit.is_error
        assert "primary checkout" in _text(edit)
        await parent.call_tool("activate_project", {"project": str(repo["a"])}, meta=parent_meta)
        _git(repo["primary"], "worktree", "remove", "--force", str(repo["a"]))
        removed = await child.call_tool("find_symbol", {}, meta=child_meta)
        assert removed.is_error
        assert UNBOUND in _text(removed)
        parent_read = await parent.call_tool("find_symbol", {}, meta=parent_meta)
        assert parent_read.is_error
        assert UNBOUND in _text(parent_read)


async def test_child_cannot_supply_another_child_as_the_root(router, repo):
    async with connect(router) as first, connect(router) as second:
        await first.call_tool(
            "activate_project", {"project": str(repo["a"])}, meta={"sessionId": "parent", "threadId": "first"}
        )
        result = await second.call_tool("find_symbol", {}, meta={"sessionId": "parent", "threadId": "second"})
        assert result.is_error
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
        assert result.is_error
        assert "No project" in _text(result)


async def test_edit_refused_while_unbound(router, repo):
    from hooks.serena_router.server import UNBOUND

    async with connect(router) as session:
        result = await session.call_tool("replace_content", {"relative_path": "f.txt", "repl": "x"})
        assert result.is_error
        assert UNBOUND in _text(result)


async def test_edit_refused_on_primary_checkout(router, repo):
    async with connect(router) as session:
        activated = await session.call_tool("activate_project", {"project": str(repo["primary"])})
        assert "primary checkout" in _text(activated)
        result = await session.call_tool("replace_content", {"relative_path": "f.txt", "repl": "x"})
        assert result.is_error
        assert not (repo["primary"] / "f.txt").exists()


async def test_reads_allowed_on_primary_checkout(router, repo):
    async with connect(router) as session:
        await session.call_tool("activate_project", {"project": str(repo["primary"])})
        result = await session.call_tool("find_symbol", {"name_path_pattern": "x"})
        assert not result.is_error
        assert f"root={repo['primary'].resolve()}" in _text(result)


async def test_relative_activation_refused(router, repo):
    async with connect(router) as session:
        result = await session.call_tool("activate_project", {"project": "wt-a"})
        assert result.is_error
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
        assert not result.is_error
        assert [r["root"] for r in pool.snapshot()] == [str(root)]


async def test_removed_worktree_unbinds_the_session(router, repo):
    from hooks.serena_router.server import UNBOUND

    async with connect(router) as session:
        await session.call_tool("activate_project", {"project": str(repo["a"])})
        _git(repo["primary"], "worktree", "remove", "--force", str(repo["a"]))
        result = await session.call_tool("find_symbol", {})
        assert result.is_error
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


async def _listed_over_http(router: tuple[Pool, list[Tool]], path: str) -> set[str]:
    async with serving(router) as client:
        return await (await opened(client, path)).tool_names()


@pytest.mark.feature("serena-router-session-worktree")
async def test_two_sessions_of_one_router_edit_only_their_own_worktrees(
    router: tuple[Pool, list[Tool]], repo: dict[str, Path]
) -> None:
    async with serving(router) as client:
        first, second, unbound = await opened(client), await opened(client), await opened(client)
        await first.call_tool("activate_project", {"project": str(repo["a"])})
        await second.call_tool("activate_project", {"project": str(repo["b"])})
        await first.call_tool("replace_content", {"relative_path": "f.txt", "repl": "from-a"})
        await second.call_tool("replace_content", {"relative_path": "f.txt", "repl": "from-b"})
        refused = await unbound.call_tool("replace_content", {"relative_path": "f.txt", "repl": "from-nobody"})
    assert (repo["a"] / "f.txt").read_text() == "from-a"
    assert (repo["b"] / "f.txt").read_text() == "from-b"
    assert refused.is_error
    assert "No project is active" in _text(refused)


@pytest.mark.feature("serena-router-session-worktree")
async def test_a_session_that_only_lists_tools_keeps_its_worktree(
    router: tuple[Pool, list[Tool]], repo: dict[str, Path]
) -> None:
    from hooks.serena_router.pool import SESSION_IDLE_SECONDS

    pool, _ = router
    async with connect(router) as session:
        await session.call_tool("activate_project", {"project": str(repo["a"])})
        for binding in pool.bindings.values():
            binding.seen -= SESSION_IDLE_SECONDS + 1
        await session.tool_names()
        await pool.evict_idle()
        read = await session.call_tool("find_symbol", {})
    assert _text(read) == f"root={repo['a']}"


@pytest.mark.feature("serena-router-session-worktree")
async def test_the_router_refuses_the_protocol_revision_that_has_no_sessions(router: tuple[Pool, list[Tool]]) -> None:
    async with serving(router) as client:
        session = Session(client, "/mcp")
        session.headers["mcp-protocol-version"] = "2026-07-28"
        response = await session.post("server/discover", {}, id=1)
    assert response.status_code == 400
    assert "2025-11-25" in _reply(response)["error"]["message"]


async def test_default_listing_hides_the_opt_in_tools(router):
    async with connect(router) as session:
        names = await session.tool_names()
    assert "find_symbol" in names
    assert not names & OPT_IN


async def test_mcp_endpoint_hides_the_opt_in_tools_without_a_query(router):
    names = await _listed_over_http(router, "/mcp")
    assert "find_symbol" in names
    assert not names & OPT_IN


async def test_mcp_endpoint_lists_the_opt_in_tools_its_query_names(router):
    assert await _listed_over_http(router, "/mcp?tools=read_file,search_for_pattern") >= OPT_IN | {"find_symbol"}
    assert OPT_IN - await _listed_over_http(router, "/mcp?tools=read_file") == {"search_for_pattern"}


def test_listed_ignores_names_outside_the_opt_in_set():
    from mcp.types import Tool

    from hooks.serena_router.server import listed

    tools = [Tool(name=name, input_schema={"type": "object"}) for name in ("find_symbol", "read_file", "mystery")]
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


@pytest.mark.feature("serena-router-idle-loop-survives-errors")
async def test_a_failed_wait_is_logged_and_its_round_still_evicts(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from hooks.serena_router import app
    from hooks.serena_router.pool import BackendConfig, Pool

    steps: list[str] = []

    async def wait(_delay: float) -> None:
        steps.append("wait")
        if steps.count("wait") > 1:
            raise asyncio.CancelledError
        raise ModuleNotFoundError("late import")

    async def pause(delay: float) -> None:
        steps.append(f"pause {delay}")

    async def evict() -> list[Path]:
        steps.append("evict")
        return []

    pool = Pool(BackendConfig(command=(sys.executable, str(FAKE))))
    monkeypatch.setattr(pool, "evict_idle", evict)
    monkeypatch.setattr(app, "scheduled_wait", wait)
    monkeypatch.setattr(asyncio, "sleep", pause)
    with pytest.raises(asyncio.CancelledError):
        await app._evict_forever(pool)
    assert steps == ["wait", f"pause {app.EVICT_EVERY_SECONDS}", "evict", "wait"]
    assert "ModuleNotFoundError: late import" in caplog.text


@pytest.mark.feature("serena-router-idle-loop-survives-errors")
async def test_a_failed_eviction_is_logged_and_the_next_round_evicts(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from hooks.serena_router import app
    from hooks.serena_router.pool import BackendConfig, Pool

    steps: list[str] = []

    async def wait(_delay: float) -> None:
        steps.append("wait")
        if steps.count("wait") > 2:
            raise asyncio.CancelledError

    async def evict() -> list[Path]:
        steps.append("evict")
        if steps.count("evict") == 1:
            raise RuntimeError("eviction failed")
        return []

    pool = Pool(BackendConfig(command=(sys.executable, str(FAKE))))
    monkeypatch.setattr(pool, "evict_idle", evict)
    monkeypatch.setattr(app, "scheduled_wait", wait)
    with pytest.raises(asyncio.CancelledError):
        await app._evict_forever(pool)
    assert steps == ["wait", "evict", "wait", "evict", "wait"]
    assert "RuntimeError: eviction failed" in caplog.text


@pytest.mark.feature("serena-router-idle-loop-survives-errors")
async def test_a_cancel_during_an_eviction_ends_the_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.serena_router import app
    from hooks.serena_router.pool import BackendConfig, Pool

    evicting = asyncio.Event()

    async def wait(_delay: float) -> None:
        return None

    async def evict() -> list[Path]:
        evicting.set()
        await asyncio.Event().wait()
        return []

    pool = Pool(BackendConfig(command=(sys.executable, str(FAKE))))
    monkeypatch.setattr(pool, "evict_idle", evict)
    monkeypatch.setattr(app, "scheduled_wait", wait)
    loop = asyncio.create_task(app._evict_forever(pool))
    await asyncio.wait_for(evicting.wait(), timeout=30)
    loop.cancel()
    await asyncio.wait([loop], timeout=30)
    assert loop.cancelled()


@pytest.mark.feature("serena-router-idle-loop-survives-errors")
async def test_only_a_backend_idle_for_thirty_minutes_is_released(
    router: tuple[Pool, list[Tool]], repo: dict[str, Path]
) -> None:
    pool, _ = router
    past, inside = await pool.get(repo["a"]), await pool.get(repo["b"])
    past.last_used -= 30 * 60 + 1
    inside.last_used -= 29 * 60
    assert await pool.evict_idle() == [repo["a"]]
    assert [row["root"] for row in pool.snapshot()] == [str(repo["b"])]
    assert not past.alive
    assert inside.alive


CACHE_LIMIT = 128 * 1024 * 1024
RECORDS_ITS_CACHE = (
    "import runpy, sys; from pathlib import Path; "
    "project = Path(sys.argv[sys.argv.index('--project') + 1]); "
    "(project / 'cache-at-start').write_text(str((project / '.serena/cache').exists())); "
    "runpy.run_path(sys.argv[1], run_name='__main__')"
)


def _cache(folder: Path, size: int) -> Path:
    python = folder / "python"
    python.mkdir(parents=True, exist_ok=True)
    for name, part in (("document_symbols.pkl", size - 1024), ("raw_document_symbols.pkl", 1024)):
        with (python / name).open("wb") as handle:
            handle.truncate(part)
    return folder


@pytest.fixture
async def recording_pool() -> AsyncIterator[Pool]:
    from hooks.serena_router.pool import BackendConfig, Pool

    pool = Pool(BackendConfig(command=(sys.executable, "-c", RECORDS_ITS_CACHE, str(FAKE)), start_timeout=30))
    yield pool
    await pool.close()


@pytest.mark.feature("serena-router-clears-oversized-cache")
async def test_an_oversized_cache_is_gone_before_the_backend_starts(
    recording_pool: Pool, repo: dict[str, Path], caplog: pytest.LogCaptureFixture
) -> None:
    root = repo["primary"]
    cache = _cache(root / ".serena" / "cache", CACHE_LIMIT + 1)
    config = root / ".serena" / "project.yml"
    config.write_text("language_servers: [python]\n")
    assert (await recording_pool.get(root)).alive
    assert (root / "cache-at-start").read_text() == "False"
    assert not cache.exists()
    assert config.read_text() == "language_servers: [python]\n"
    assert str(cache) in caplog.text


@pytest.mark.feature("serena-router-clears-oversized-cache")
async def test_a_cache_of_the_limit_is_kept(recording_pool: Pool, repo: dict[str, Path]) -> None:
    root = repo["a"]
    cache = _cache(root / ".serena" / "cache", CACHE_LIMIT)
    await recording_pool.get(root)
    assert (root / "cache-at-start").read_text() == "True"
    assert sum(file.stat().st_size for file in cache.rglob("*.pkl")) == CACHE_LIMIT


@pytest.mark.feature("serena-router-clears-oversized-cache")
async def test_a_running_backend_keeps_its_cache_until_its_next_start(
    recording_pool: Pool, repo: dict[str, Path]
) -> None:
    root = repo["primary"]
    running = await recording_pool.get(root)
    cache = _cache(root / ".serena" / "cache", CACHE_LIMIT + 1)
    assert await recording_pool.get(root) is running
    assert running.alive
    assert cache.exists()
    await recording_pool.release(root)
    await recording_pool.get(root)
    assert not cache.exists()


@pytest.mark.feature("serena-router-clears-oversized-cache")
@pytest.mark.parametrize("linked", [".serena", ".serena/cache"])
async def test_a_cache_behind_a_link_is_left_alone(
    recording_pool: Pool, repo: dict[str, Path], tmp_path: Path, linked: str, caplog: pytest.LogCaptureFixture
) -> None:
    root = repo["a"]
    outside = tmp_path / "outside"
    cache = _cache(outside if linked.endswith("cache") else outside / "cache", CACHE_LIMIT + 1)
    link = root / linked
    link.parent.mkdir(exist_ok=True)
    link.symlink_to(outside)
    assert (await recording_pool.get(root)).alive
    assert link.is_symlink()
    assert len(list(cache.rglob("*.pkl"))) == 2
    assert "Serena symbol cache" not in caplog.text


@pytest.mark.feature("serena-router-clears-oversized-cache")
async def test_a_cache_that_cannot_be_removed_is_logged_and_the_backend_starts(
    recording_pool: Pool, repo: dict[str, Path], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def refuse(path: Path) -> None:
        raise PermissionError(f"no removal of {path}")

    monkeypatch.setattr(shutil, "rmtree", refuse)
    cache = _cache(repo["a"] / ".serena" / "cache", CACHE_LIMIT + 1)
    assert (await recording_pool.get(repo["a"])).alive
    assert f"no removal of {cache}" in caplog.text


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
