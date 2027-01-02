"""Which sessions of the shared MCP server hear of a changed profile home, and whom the change keeps waiting."""

import asyncio
import os
import shutil
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import AsyncExitStack
from pathlib import Path
from threading import Event
from typing import Any

import pytest

from hooks.mcp import _library, _peer, _session
from hooks.mcp._library import Library
from tests.mcp_homes import caller, read_text, write_home

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]

SESSIONS = 5
KINDS = 3


@pytest.fixture
def library(monkeypatch: pytest.MonkeyPatch) -> Library:
    monkeypatch.setattr(_session, "_ENV_FALLBACK_ALLOWED", False)
    monkeypatch.setattr(_library.LIBRARY, "_homes", OrderedDict())
    monkeypatch.setattr(_library.LIBRARY, "_changed", set())
    monkeypatch.setattr(_library.LIBRARY, "_left", {})
    for name in ("ALLOWED_TOOLS", "MCP_CATEGORIES", "AGENTIHOOKS_DOCTRINE_SAMPLER"):
        monkeypatch.delenv(name, raising=False)
    return _library.LIBRARY


async def _heard(events: Any, into: list[str]) -> None:
    async for event in events:
        into.append(type(event).__name__)


async def _until(done: Callable[[], bool]) -> None:
    async with asyncio.timeout(10):
        while not done():
            await asyncio.sleep(0.01)


@pytest.mark.feature("mcp-home-change-own-sessions")
@pytest.mark.usefixtures("library")
async def test_ten_sessions_on_two_homes_and_only_those_of_the_changed_home_hear_of_it(tmp_path: Path) -> None:
    from hooks.mcp import build_server
    from scripts.mcp_serving.watch import refresh

    homes = [write_home(tmp_path / name, {"rule/one": name}) for name in ("changed", "still")]
    server = build_server(["doctrine", "disclosure"])
    heard: dict[Path, list[list[str]]] = {home: [[] for _ in range(SESSIONS)] for home in homes}
    readers: list[asyncio.Task[None]] = []
    clients: dict[Path, Any] = {}
    async with AsyncExitStack() as running:
        for home in homes:
            for told in heard[home]:
                clients[home] = client = await running.enter_async_context(caller(server, home, mode="auto"))
                await client.list_tools()
                await client.list_resources()
                stream = client.listen(tools_list_changed=True, prompts_list_changed=True, resources_list_changed=True)
                readers.append(asyncio.create_task(_heard(await running.enter_async_context(stream), told)))
        write_home(homes[0], {"rule/one": "new text"})
        read = await read_text(clients[homes[0]], "doctrine://docs/rule/one")
        assert read.startswith("new text\n\n[this home changed on disk at ")
        assert await refresh(server) is True
        await _until(lambda: all(len(told) == KINDS for told in heard[homes[0]]))
        await asyncio.sleep(0.2)
        assert heard[homes[1]] == [[]] * SESSIONS
        await server.notify_tools_changed()
        await _until(lambda: all(told == ["ToolsListChanged"] for told in heard[homes[1]]))
        for reader in readers:
            reader.cancel()
        await asyncio.gather(*readers, return_exceptions=True)


@pytest.mark.feature("mcp-home-change-own-sessions")
def test_the_home_a_render_makes_to_ask_for_the_brain_is_answered_and_not_watched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.profiles import brain_server
    from scripts.swarm import brain_binding
    from scripts.targets._common import MCP_SERVER_NAME

    library = Library()
    kept = library.home(write_home(tmp_path / "kept", {"rule/one": "kept"}))

    def ask(_url: str, _headers: dict[str, str], home: Path, _bound: str) -> list[str]:
        return sorted(library.home(home).connectors)

    monkeypatch.setattr(brain_server, "_answer", ask)
    shared = {"type": "http", "url": "http://localhost:1/mcp", "headers": {brain_server.HOME: "home"}}
    servers = {MCP_SERVER_NAME: shared, brain_binding.SERVER: {}}
    assert brain_server.proxied(servers, {}, tmp_path / "state") == ["brain", "project-rules"]
    assert not library.refresh()
    assert library.home(kept.root) is kept


@pytest.mark.feature("mcp-home-change-own-sessions")
def test_a_home_that_lost_its_place_is_still_reported_once_when_it_changes(tmp_path: Path) -> None:
    roots = [write_home(tmp_path / name, {"rule/one": name}) for name in ("a", "b", "c")]
    library = Library(kept=1)
    for root in roots:
        library.home(root)
    assert not library.refresh()
    write_home(roots[0], {"rule/one": "changed", "rule/two": "new"})
    shutil.rmtree(roots[1])
    assert library.refresh() == {roots[0], roots[1]}
    assert not library.refresh()


@pytest.mark.feature("mcp-same-list-told-to-nobody")
@pytest.mark.parametrize("kept", [1, 2])
def test_a_home_written_again_is_reported_only_when_what_it_serves_differs(tmp_path: Path, kept: int) -> None:
    from tests.mcp_homes import skill

    docs = {"skill/one": skill("one")}
    root, last = tmp_path / "home", write_home(tmp_path / "last", {"rule/last": "LAST"})

    def written(text: str = "FORM", **options: Any) -> None:
        write_home(root, docs, assets={"skill/one": {"form.md": text}}, **options)

    written()
    library = Library(kept=kept)
    library.home(root)
    library.home(last)
    index = root / "doctrine" / "index.json"
    for position in range(2):
        written()
        os.utime(index, ns=(position, position))
        assert not library.refresh()
    written(instructions="Hello.")
    assert library.refresh() == {root}
    written(instructions="Hello.")
    os.utime(index, ns=(5, 5))
    assert not library.refresh()
    whole = index.read_text()
    index.write_text("{")
    assert not library.refresh()
    index.write_text(whole)
    assert not library.refresh()
    if kept == 2:
        assert library.home(root).reloaded
        written("ANOTHER FORM", instructions="Hello.")
        assert library.refresh() == {root}


@pytest.mark.feature("mcp-same-list-told-to-nobody")
@pytest.mark.parametrize("kept", [1, 2])
def test_a_request_that_reads_a_home_written_again_reports_no_change_and_gives_no_notice(
    tmp_path: Path, kept: int
) -> None:
    root, last = (write_home(tmp_path / name, {"rule/one": name}) for name in ("home", "last"))
    library = Library(kept=kept)
    library.home(root)
    library.home(last)
    os.utime(root / "doctrine" / "index.json", ns=(1, 1))
    assert library.home(root).reloaded == ""
    assert not library.refresh()
    write_home(root, {"rule/one": "changed"})
    os.utime(root / "doctrine" / "index.json", ns=(2, 2))
    library.home(last)
    library.home(root)
    assert library.refresh() == {root}


@pytest.mark.feature("mcp-list-change-once-without-sessions")
@pytest.mark.parametrize("kinds", [KINDS, 1])
@pytest.mark.usefixtures("library")
async def test_a_client_that_listens_and_asks_is_told_once_of_a_change(tmp_path: Path, kinds: int) -> None:
    from hooks.mcp import build_server
    from scripts.mcp_serving.watch import refresh

    home = write_home(tmp_path / "home", {"rule/one": "ONE"})
    server = build_server(["doctrine", "disclosure"])
    heard: list[str] = []
    handled: list[str] = []

    async def hear(message: Any) -> None:
        if (method := getattr(message, "method", "")).endswith("/list_changed"):
            handled.append(method)

    def reached(count: int) -> Callable[[], bool]:
        return lambda: len(heard) == count

    whole = kinds == KINDS
    async with caller(server, home, mode="auto", message_handler=hear) as client:
        await client.list_resources()
        async with client.listen(
            tools_list_changed=True, prompts_list_changed=whole, resources_list_changed=whole
        ) as events:
            reader = asyncio.create_task(_heard(events, heard))
            for number in (1, 2):
                write_home(home, {"rule/one": f"text {number}"})
                assert await refresh(server) is True
                await _until(reached(kinds * number))
                for _ in range(3):
                    await client.list_resources()
                await asyncio.sleep(0.2)
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
    assert len(heard) == kinds * 2
    from_requests = 0 if whole else KINDS * 2
    assert len(handled) == len(heard) + from_requests


@pytest.mark.feature("mcp-home-change-own-sessions")
def test_a_changed_home_is_read_again_while_the_other_homes_are_answered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    changed, still = [write_home(tmp_path / name, {"rule/one": name}) for name in ("changed", "still")]
    library = Library()
    held = [library.home(root) for root in (changed, still)]
    reading, go_on = Event(), Event()
    whole = _library._load

    def slow(root: Path, reloaded: str) -> Any:
        reading.set()
        assert go_on.wait(60)
        return whole(root, reloaded)

    monkeypatch.setattr(_library, "_load", slow)
    write_home(changed, {"rule/one": "new", "rule/two": "added"})
    with ThreadPoolExecutor(2) as pool:
        refreshed = pool.submit(library.refresh)
        try:
            assert reading.wait(10)
            assert pool.submit(library.home, still).result(timeout=15) is held[1]
        finally:
            go_on.set()
        assert refreshed.result(timeout=60)
    assert set(library.home(changed).documents) == {"rule/one", "rule/two"}


HEAD = "  sl  local_address rem_address st tx_queue rx_queue tr tm->when retrnsmt uid timeout inode"
LOOPBACK = "0100007F"
SERVER = 0x21C2
FIRST = 0xC001


@pytest.mark.feature("mcp-home-change-own-sessions")
def test_one_pass_over_the_processes_names_the_callers_of_ten_connections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ports = [FIRST + number for number in range(10)]
    rows = [f"0: {LOOPBACK}:{port:04X} {LOOPBACK}:{SERVER:04X} 01 0:0 00:0 0 1000 0 {port} 1" for port in ports]
    (tmp_path / "net").mkdir()
    (tmp_path / "net" / "tcp").write_text("\n".join([HEAD, *rows]) + "\n")
    for pid, inode in {39: 7, **{100 + number: port for number, port in enumerate(ports)}}.items():
        (tmp_path / str(pid) / "fd").mkdir(parents=True)
        (tmp_path / str(pid) / "fd" / "3").symlink_to(f"socket:[{inode}]")
    passes: list[str] = []
    read = os.readlink

    def noted(path: Any, **options: Any) -> str:
        if str(path) == str(tmp_path / "39" / "fd" / "3"):
            passes.append(str(path))
        return read(path, **options)

    monkeypatch.setattr(os, "readlink", noted)
    with ThreadPoolExecutor(10) as pool:
        found = list(pool.map(lambda port: _peer.holder(("127.0.0.1", port), ("127.0.0.1", SERVER), tmp_path), ports))
    assert found == [100 + number for number in range(10)]
    assert len(passes) == 1
    os.replace(tmp_path / "100", tmp_path / "200")
    assert _peer.holder(("127.0.0.1", FIRST), ("127.0.0.1", SERVER), tmp_path) == 200
    assert len(passes) == 2
