import asyncio
from collections import OrderedDict
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from fastmcp.server.providers import Provider

from hooks.mcp import _session, build_server
from hooks.mcp._library import LIBRARY
from tests.mcp_homes import caller, write_home

pytestmark = [pytest.mark.unit, pytest.mark.feature("mcp-layer-lifespan")]


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_session, "_ENV_FALLBACK_ALLOWED", False)
    monkeypatch.setattr(LIBRARY, "_homes", OrderedDict())
    monkeypatch.setattr(LIBRARY, "_changed", set())
    monkeypatch.setattr(LIBRARY, "_left", {})
    for name in ("ALLOWED_TOOLS", "MCP_CATEGORIES", "AGENTIHOOKS_DOCTRINE_SAMPLER"):
        monkeypatch.delenv(name, raising=False)


def server() -> Any:
    with patch("hooks.mcp._stateless", return_value=False):
        return build_server(["doctrine", "disclosure"])


class Heard:
    def __init__(self) -> None:
        self.methods: list[str] = []
        self.ready = asyncio.Event()

    async def __call__(self, message: Any) -> None:
        method = getattr(message, "method", "")
        if method in {
            "notifications/resources/list_changed",
            "notifications/prompts/list_changed",
            "notifications/tools/list_changed",
        }:
            self.methods.append(method)
            if len(set(self.methods)) == 3:
                self.ready.set()


@pytest.mark.feature("mcp-layer-lifespan")
async def test_legacy_clients_receive_each_changed_list_on_their_next_request_once(tmp_path: Path) -> None:
    from scripts.mcp_serving.watch import refresh

    first = write_home(tmp_path / "first", {"rule/one": "ONE"})
    other = write_home(tmp_path / "other", {"rule/other": "OTHER"})
    instance = server()
    heard, second_heard, unrelated = Heard(), Heard(), Heard()
    async with (
        caller(instance, first, mode="legacy", message_handler=heard) as client,
        caller(instance, first, mode="legacy", message_handler=second_heard) as second,
        caller(instance, other, mode="legacy", message_handler=unrelated) as untouched,
    ):
        await client.list_resources()
        await second.list_resources()
        await untouched.list_resources()
        write_home(first, {"rule/one": "ONE", "rule/new": "NEW"})
        assert await refresh(instance)
        assert not heard.methods and not second_heard.methods
        await client.list_resources()
        await asyncio.wait_for(heard.ready.wait(), 10)
        assert not second_heard.methods
        await second.list_resources()
        await asyncio.wait_for(second_heard.ready.wait(), 10)
        await untouched.list_resources()
        await client.list_resources()
    assert len(heard.methods) == len(second_heard.methods) == 3
    assert not unrelated.methods


@pytest.mark.feature("mcp-layer-lifespan")
async def test_reload_marks_lists_dirty_even_without_a_rendered_file_change(tmp_path: Path) -> None:
    from hooks.mcp._current import serve_state

    home = write_home(tmp_path / "home", {"rule/one": "ONE"})
    instance = server()
    serve_state(instance, "http")
    heard = Heard()
    async with caller(instance, home, mode="legacy", message_handler=heard) as client:
        await client.list_resources()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=instance.http_app()), base_url="http://test"
        ) as http:
            response = await http.post("/reload")
        assert response.status_code == 200
        assert not heard.methods
        await client.list_resources()
        await asyncio.wait_for(heard.ready.wait(), 10)
    assert len(heard.methods) == 3


@pytest.mark.parametrize(
    "member", ["doctrine.yaml", "manifestos/ONE.md", "templates/one.md", ".claude/skills/one/SKILL.md"]
)
@pytest.mark.feature("mcp-layer-lifespan")
async def test_source_watcher_invalidates_providers_for_every_layer_input(
    member: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks.mcp import _lifespan

    changed = asyncio.Event()

    class Dynamic(Provider):
        def invalidate(self) -> None:
            changed.set()

    layer = tmp_path / "layer"
    file = layer / member
    file.parent.mkdir(parents=True)
    file.write_text("BEFORE")
    monkeypatch.setattr(_lifespan, "source_layers", lambda _home=None: (layer,))
    instance = server()
    instance.add_provider(Dynamic())
    async with _lifespan.source_lifespan(instance):
        await asyncio.wait_for(_lifespan.changes(instance).watching.wait(), 10)
        file.write_text("AFTER")
        await asyncio.wait_for(changed.wait(), 10)


@pytest.mark.feature("mcp-layer-lifespan")
async def test_source_watcher_is_shared_by_clients_and_stops_with_the_daemon(tmp_path: Path) -> None:
    from hooks.mcp import _lifespan

    home = write_home(tmp_path / "home", {"rule/one": "ONE"})
    instance = server()
    state = _lifespan.changes(instance)
    assert state.watcher is None
    async with caller(instance, home) as first, caller(instance, home):
        await first.list_resources()
        watcher = state.watcher
        assert watcher is not None and not watcher.done()
    assert watcher.done()
    assert state.watcher is None
