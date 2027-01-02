import asyncio
import json
from collections import Counter, OrderedDict
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import httpx
import pytest

from hooks.mcp import _session, build_server
from hooks.mcp._library import LIBRARY
from tests.mcp_homes import caller, write_home

pytestmark = [pytest.mark.unit, pytest.mark.feature("mcp-layer-lifespan"), pytest.mark.xdist_group("mcp-sdk")]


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


@pytest.mark.parametrize("mode", ["legacy", "2026-07-28"])
@pytest.mark.feature("mcp-layer-lifespan")
async def test_legacy_clients_receive_each_changed_list_on_their_next_request_once(tmp_path: Path, mode: str) -> None:
    from scripts.mcp_serving.watch import refresh

    first = write_home(tmp_path / "first", {"rule/one": "ONE"})
    other = write_home(tmp_path / "other", {"rule/other": "OTHER"})
    instance = server()
    heard, second_heard, unrelated = Heard(), Heard(), Heard()
    async with (
        caller(
            instance, first, sent={_session.header("AGENTIHOOKS_AGENT_NAME"): "first"}, mode=mode, message_handler=heard
        ) as client,
        caller(
            instance,
            first,
            sent={_session.header("AGENTIHOOKS_AGENT_NAME"): "second"},
            mode=mode,
            message_handler=second_heard,
        ) as second,
        caller(
            instance,
            other,
            sent={_session.header("AGENTIHOOKS_AGENT_NAME"): "other"},
            mode=mode,
            message_handler=unrelated,
        ) as untouched,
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
@pytest.mark.parametrize("mode", ["legacy", "2026-07-28"])
async def test_reload_marks_lists_dirty_even_without_a_rendered_file_change(tmp_path: Path, mode: str) -> None:
    from hooks.mcp._current import serve_state

    home = write_home(tmp_path / "home", {"rule/one": "ONE"})
    instance = server()
    serve_state(instance, "http")
    heard = Heard()
    async with caller(
        instance, home, sent={_session.header("AGENTIHOOKS_AGENT_NAME"): "caller"}, mode=mode, message_handler=heard
    ) as client:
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


@pytest.mark.parametrize("known_by", ["process", "names"])
@pytest.mark.parametrize("mode", ["legacy", "auto"])
@pytest.mark.feature("mcp-list-change-once-without-sessions")
async def test_many_requests_after_one_change_tell_each_client_once_without_sessions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, known_by: str
) -> None:
    import fastmcp

    from hooks.mcp import _peer
    from scripts.mcp_serving.watch import refresh

    monkeypatch.setattr(fastmcp.settings, "stateless_http", True)
    monkeypatch.setattr(_peer, "caller_pid", lambda: int(_session.caller_value("PWD") or 0))
    variable = {"process": "PWD", "names": "AGENTIHOOKS_AGENT_NAME"}[known_by]
    home = write_home(tmp_path / "home", {"rule/one": "ONE"})
    instance = server()
    first_heard, second_heard, later_heard = Heard(), Heard(), Heard()

    def client(name: str, heard: Heard) -> Any:
        return caller(instance, home, sent={_session.header(variable): name}, mode=mode, message_handler=heard)

    async def told(*clients: Any) -> list[int]:
        for asking in clients:
            for _ in range(5):
                await asking.list_resources()
        await asyncio.sleep(0.2)
        return [len(heard.methods) for heard in (first_heard, second_heard, later_heard)]

    async with client("4000001", first_heard) as first, client("4000002", second_heard) as second:
        assert await told(first, second) == [0, 0, 0]
        write_home(home, {"rule/one": "ONE", "rule/new": "NEW"})
        assert await refresh(instance)
        assert await told(first) == [3, 0, 0]
        assert await told(second, first) == [3, 3, 0]
        async with client("4000003", later_heard) as later:
            assert await told(later) == [3, 3, 0]
            write_home(home, {"rule/one": "ONE", "rule/new": "NEWER"})
            assert await refresh(instance)
            assert await told(first, second, later) == [6, 6, 3]


@pytest.mark.parametrize("known", [True, False])
@pytest.mark.feature("mcp-list-change-once-without-sessions")
async def test_ten_open_clients_that_list_again_fall_quiet_after_a_restart_and_a_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, known: bool
) -> None:
    import fastmcp
    from fastmcp.server.middleware import Middleware

    from scripts.mcp_serving import lifespan
    from scripts.mcp_serving.watch import refresh

    async def another() -> str:
        return uuid4().hex

    monkeypatch.setattr(fastmcp.settings, "stateless_http", True)
    if not known:
        monkeypatch.setattr(lifespan, "calling_client", another)
    home = write_home(tmp_path / "home", {"rule/one": "ONE"})
    instance = server()
    asked: Counter[str] = Counter()

    class Count(Middleware):
        async def on_request(self, context: Any, call_next: Any) -> Any:
            asked[context.method] += 1
            return await call_next(context)

    instance.add_middleware(Count())
    clients: list[Any] = []
    relisting: set[asyncio.Task[Any]] = set()
    flood = 200

    def listing(position: int) -> Any:
        async def hear(message: Any) -> None:
            kind = getattr(message, "method", "").split("/")[1:2]
            if len(relisting) < flood and kind and kind[0] in ("tools", "prompts", "resources"):
                relisting.add(asyncio.create_task(getattr(clients[position], f"list_{kind[0]}")()))

        return hear

    async with AsyncExitStack() as running:
        for position in range(10):
            sent = {_session.header("AGENTIHOOKS_AGENT_NAME"): f"client-{position}"}
            opened = caller(instance, home, sent=sent, mode="legacy", message_handler=listing(position))
            clients.append(await running.enter_async_context(opened))
        state = lifespan.changes(instance)
        state.dirty.clear()
        state.seen.clear()
        write_home(home, {"rule/one": "ONE", "rule/new": "NEW"})
        assert await refresh(instance)
        asked.clear()
        for client in clients:
            await client.list_tools()
        await asyncio.sleep(1)
        settled = Counter(asked)
        await asyncio.sleep(1)
        await asyncio.gather(*relisting, return_exceptions=True)
    if known:
        assert asked == settled == {"tools/list": 20, "prompts/list": 10, "resources/list": 10}
    else:
        assert len(relisting) == flood


@pytest.mark.parametrize("contract", ["paths", "poll_delay_ms", "rust_timeout"])
@pytest.mark.feature("mcp-layer-lifespan")
async def test_source_watcher_polls_only_served_inputs_with_a_five_second_delay(
    contract: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.mcp_serving import lifespan as _lifespan

    package, bundle, profile, external = (
        tmp_path / "package",
        tmp_path / "bundle",
        tmp_path / "bundle/profiles/sample",
        tmp_path / "linked",
    )
    layers = (package, bundle, profile, external)
    expected: set[Path] = set()
    for layer in layers:
        for name in ("manifestos", "templates", "skills", "rules", ".claude/skills", ".claude/rules"):
            folder = layer / name
            folder.mkdir(parents=True, exist_ok=True)
            expected.add(folder)
        sidecar = layer / "doctrine.yaml"
        sidecar.write_text("version: 1\nsections: {}\n")
        expected.add(sidecar)
        (layer / ".git/objects").mkdir(parents=True)
    monkeypatch.setattr(_lifespan, "source_layers", lambda _home=None: layers)
    monkeypatch.setattr(_lifespan, "_memberships", lambda: {tmp_path / "home": layers})
    captured = asyncio.Event()
    observed: dict[str, Any] = {}

    async def watch(*paths: Path, **options: Any) -> AsyncIterator[set[tuple[Any, str]]]:
        observed.update(paths=set(paths), **options)
        captured.set()
        yield set()
        await asyncio.Event().wait()

    monkeypatch.setattr(_lifespan, "awatch", watch)
    async with _lifespan.source_lifespan(server()):
        await asyncio.wait_for(captured.wait(), 10)
        assert observed[contract] == {"paths": expected, "poll_delay_ms": 5000, "rust_timeout": 2000}[contract]
        assert "force_polling" not in observed


@pytest.mark.parametrize("kind", ["rule", "skill"])
@pytest.mark.feature("mcp-layer-lifespan")
async def test_changed_source_rule_or_skill_is_served_within_ten_seconds(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastmcp.server.providers import Provider
    from mcp.types import TextResourceContents

    from hooks.context import profile_chain
    from scripts.mcp_serving import lifespan as _lifespan
    from scripts.mcp_serving import watch as content_watch
    from tests.mcp_homes import skill

    bundle = tmp_path / "bundle"
    layer = bundle / "profiles/sample"
    layer.mkdir(parents=True)
    (layer / "profile.yml").write_text("name: sample\n")
    source = layer / (".claude/rules/one.md" if kind == "rule" else ".claude/skills/one/SKILL.md")
    source.parent.mkdir(parents=True)
    before = "BEFORE" if kind == "rule" else skill("one", "BEFORE")
    after = "AFTER" if kind == "rule" else skill("one", "AFTER")
    source.write_text(before)
    (layer / "doctrine.yaml").write_text(
        "version: 1\nsections:\n  rule/one:\n    path: .claude/rules/one.md\n"
        if kind == "rule"
        else "version: 1\nsections: {}\n"
    )
    home = write_home(tmp_path / "home", {f"{kind}/one": before})
    (home / profile_chain.RENDER_STAMP).write_text(json.dumps({"chain": ["sample"], "profiles": "source"}))
    monkeypatch.setattr(profile_chain, "read_state", lambda: {"bundle": {"path": str(bundle)}})
    monkeypatch.setenv("WATCHFILES_FORCE_POLLING", "true")
    monkeypatch.delenv("WATCHFILES_POLL_DELAY_MS", raising=False)
    changed = asyncio.Event()

    async def idle(_mcp: Any) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(content_watch, "_watch", idle)
    watching = asyncio.Event()
    awatch = _lifespan.awatch

    async def watch(*paths: Path, **options: Any) -> AsyncIterator[set[tuple[Any, str]]]:
        async for batch in awatch(*paths, **options):
            if any(source.is_relative_to(path) for path in paths):
                watching.set()
            yield batch

    monkeypatch.setattr(_lifespan, "awatch", watch)

    class Dynamic(Provider):
        def invalidate(self) -> None:
            changed.set()

    instance = server()
    instance.add_provider(Dynamic())
    uri = "doctrine://rule/one" if kind == "rule" else "skill://one/SKILL.md"
    async with caller(instance, home) as client:
        initial = await client.read_resource(uri)
        assert isinstance(initial[0], TextResourceContents)
        assert initial[0].text == before
        await asyncio.wait_for(watching.wait(), 10)
        changed.clear()
        source.write_text(after)
        async with asyncio.timeout(10):
            await changed.wait()
            result = await client.read_resource(uri)
            assert isinstance(result[0], TextResourceContents)
            assert result[0].text == after


@pytest.mark.feature("mcp-layer-lifespan")
async def test_source_watcher_reloads_an_atomically_replaced_doctrine_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastmcp.server.providers import Provider

    from scripts.mcp_serving import lifespan as _lifespan

    layer = tmp_path / "layer"
    layer.mkdir()
    sidecar = layer / "doctrine.yaml"
    sidecar.write_text("version: 1\nsections: {}\n")
    monkeypatch.setattr(_lifespan, "source_layers", lambda _home=None: (layer,))
    monkeypatch.setenv("WATCHFILES_FORCE_POLLING", "true")
    monkeypatch.delenv("WATCHFILES_POLL_DELAY_MS", raising=False)
    changed = asyncio.Event()

    class Dynamic(Provider):
        def invalidate(self) -> None:
            changed.set()

    instance = server()
    instance.add_provider(Dynamic())
    async with _lifespan.source_lifespan(instance):
        await asyncio.wait_for(_lifespan.changes(instance).watching.wait(), 10)
        replacement = layer / "replacement.yaml"
        replacement.write_text("version: 1\nsections:\n  rule/new:\n    text: NEW\n")
        replacement.replace(sidecar)
        await asyncio.wait_for(changed.wait(), 10)


@pytest.mark.parametrize(
    "member",
    [
        "doctrine.yaml",
        "manifestos/ONE.md",
        "templates/one.md",
        ".claude/skills/one/SKILL.md",
        "skills/one/SKILL.md",
        ".claude/rules/one.md",
        "rules/one.md",
    ],
)
@pytest.mark.parametrize("existing", [True, False])
@pytest.mark.feature("mcp-layer-lifespan")
async def test_source_watcher_invalidates_providers_for_every_layer_input(
    member: str, existing: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastmcp.server.providers import Provider

    from scripts.mcp_serving import lifespan as _lifespan

    changed = asyncio.Event()

    class Dynamic(Provider):
        def invalidate(self) -> None:
            changed.set()

    layer = tmp_path / "layer"
    file = layer / member
    layer.mkdir()
    if existing:
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("BEFORE")
    monkeypatch.setattr(_lifespan, "source_layers", lambda _home=None: (layer,))
    instance = server()
    instance.add_provider(Dynamic())
    async with _lifespan.source_lifespan(instance):
        await asyncio.wait_for(_lifespan.changes(instance).watching.wait(), 10)
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("AFTER")
        await asyncio.wait_for(changed.wait(), 10)


@pytest.mark.feature("mcp-layer-lifespan")
async def test_source_watcher_does_not_busy_poll_membership_when_idle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.mcp_serving import lifespan as _lifespan

    layer = tmp_path / "layer"
    layer.mkdir()
    (layer / "doctrine.yaml").write_text("version: 1\nsections: {}\n")
    monkeypatch.setattr(_lifespan, "source_layers", lambda _home=None: (layer,))
    instance = server()
    calls = 0
    original = _lifespan._memberships

    def counting() -> dict[Path, tuple[Path, ...]]:
        nonlocal calls
        calls += 1
        return original()

    monkeypatch.setattr(_lifespan, "_memberships", counting)
    async with _lifespan.source_lifespan(instance):
        await asyncio.wait_for(_lifespan.changes(instance).watching.wait(), 10)
        calls = 0
        await asyncio.sleep(1.1)
    assert calls <= 2, f"idle membership recompute ran {calls} times in 1.1s"


@pytest.mark.feature("mcp-layer-lifespan")
async def test_source_watcher_is_shared_by_clients_and_stops_with_the_daemon(tmp_path: Path) -> None:
    from scripts.mcp_serving import lifespan as _lifespan

    home = write_home(tmp_path / "home", {"rule/one": "ONE"})
    instance = server()
    state = _lifespan.changes(instance)
    assert state.watcher is None
    with patch.object(_lifespan.loader, "load", wraps=_lifespan.loader.load) as loaded:
        async with _lifespan.source_lifespan(instance):
            await asyncio.wait_for(state.watching.wait(), 10)
            assert loaded.called
            watcher = state.watcher
            assert watcher is not None and not watcher.done()
            async with caller(instance, home) as first:
                await first.list_resources()
                assert state.watcher is watcher
                async with caller(instance, home):
                    assert state.watcher is watcher
                assert state.watcher is watcher and not watcher.done()
            assert state.watcher is watcher and not watcher.done()
        assert watcher.done()
        assert state.watcher is None


@pytest.mark.parametrize("mode", ["legacy", "2026-07-28"])
@pytest.mark.parametrize("location", ["state", "environment"])
@pytest.mark.feature("mcp-layer-lifespan")
async def test_sidecar_edit_exposes_a_new_uri_and_notifies_on_the_next_request(
    mode: str, location: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastmcp.server.providers import Provider
    from mcp.types import TextResourceContents

    from hooks.context import profile_chain
    from scripts.mcp_serving import lifespan as _lifespan

    bundle = tmp_path / "bundle"
    layer = bundle / "profiles" / "sample"
    layer.mkdir(parents=True)
    (layer / "profile.yml").write_text("name: sample\n")
    sidecar = layer / "doctrine.yaml"
    sidecar.write_text("version: 1\nsections:\n  rule/one:\n    text: ONE\n")
    home = write_home(tmp_path / "home", {"rule/one": "ONE"})
    (home / profile_chain.RENDER_STAMP).write_text(json.dumps({"chain": ["sample"], "profiles": "source"}))
    other_layer = bundle / "profiles" / "other"
    other_layer.mkdir()
    (other_layer / "profile.yml").write_text("name: other\n")
    other = write_home(tmp_path / "other", {"rule/other": "OTHER"})
    (other / profile_chain.RENDER_STAMP).write_text(json.dumps({"chain": ["other"], "profiles": "source"}))
    state = {"bundle": {"path": str(bundle)}} if location == "state" else {}
    monkeypatch.setattr(profile_chain, "read_state", lambda: state)
    if location == "environment":
        monkeypatch.setenv("AGENTIHOOKS_BUNDLE_PATH", str(bundle))
    from scripts.profiles import doctrine as store

    rendered = (home / store.DIR / store.INDEX).read_bytes()
    instance, heard, unrelated = server(), Heard(), Heard()
    invalidated, watching = asyncio.Event(), asyncio.Event()
    awatch = _lifespan.awatch
    from scripts.mcp_serving import watch as content_watch

    async def idle(_mcp: Any) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(content_watch, "_watch", idle)

    async def watch(*paths: Path, **options: Any) -> AsyncIterator[set[tuple[Any, str]]]:
        async for batch in awatch(*paths, **options):
            if any(sidecar.is_relative_to(path) for path in paths):
                watching.set()
            yield batch

    monkeypatch.setattr(_lifespan, "awatch", watch)

    class Dynamic(Provider):
        def invalidate(self) -> None:
            invalidated.set()

    instance.add_provider(Dynamic())
    async with (
        caller(
            instance, home, sent={_session.header("AGENTIHOOKS_AGENT_NAME"): "caller"}, mode=mode, message_handler=heard
        ) as client,
        caller(
            instance,
            other,
            sent={_session.header("AGENTIHOOKS_AGENT_NAME"): "other"},
            mode=mode,
            message_handler=unrelated,
        ) as untouched,
    ):
        await untouched.list_resources()
        before = {str(resource.uri) for resource in await client.list_resources()}
        assert "doctrine://rule/new" not in before
        await asyncio.wait_for(watching.wait(), 10)
        invalidated.clear()
        sidecar.write_text("version: 1\nsections:\n  rule/one:\n    text: ONE\n  rule/new:\n    text: NEW\n")
        await asyncio.wait_for(invalidated.wait(), 10)
        assert not heard.methods
        after = {str(resource.uri) for resource in await client.list_resources()}
        assert "doctrine://rule/new" in after
        await asyncio.wait_for(heard.ready.wait(), 10)
        result = await client.read_resource("doctrine://rule/new")
        assert isinstance(result[0], TextResourceContents)
        assert result[0].text == "NEW"
        await client.list_resources()
        assert len(heard.methods) == 3
        await untouched.list_resources()
        assert not unrelated.methods
        assert (home / store.DIR / store.INDEX).read_bytes() == rendered


@pytest.mark.parametrize("gone", ["folder", "bundle", "shared_bundle", "user_bundle", "profile", "parent"])
@pytest.mark.feature("mcp-layer-lifespan")
def test_a_home_whose_source_layer_is_gone_keeps_its_rendered_catalogue(
    gone: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks.context import profile_chain
    from hooks.mcp import _library

    for name in ("AGENTIHOOKS_BUNDLE_PATH", profile_chain.SHARED_BUNDLE_ENV, profile_chain.USER_BUNDLE_ENV):
        monkeypatch.delenv(name, raising=False)
    bundle = tmp_path / "bundle"
    sample = bundle / "profiles" / "sample"
    sample.mkdir(parents=True)
    (sample / "profile.yml").write_text("name: sample\n" + ("extends: [lost]\n" if gone == "parent" else ""))
    stamp: dict[str, Any] = {"chain": ["package:engineer"], "profiles": "source"}
    state: dict[str, Any] = {}
    if gone == "folder":
        state = {"bundle": {"path": str(tmp_path / "lost")}}
    elif gone in ("profile", "parent"):
        state, stamp["chain"] = {"bundle": {"path": str(bundle)}}, ["lost", "sample"]
    else:
        stamp[f"{gone}_commit"] = "rendered"
    docs = {"rule/one": "ONE\n\n", "shared/two": "TWO\n"}
    home = write_home(tmp_path / "home", docs)
    (home / profile_chain.RENDER_STAMP).write_text(json.dumps({"render": stamp}))
    monkeypatch.setattr(profile_chain, "read_state", lambda: state)

    assert list(LIBRARY.home(home).documents) == list(docs)
    assert {key: _library.read(home, key) for key in docs} == docs


@pytest.mark.feature("mcp-layer-lifespan")
async def test_source_watcher_skips_a_missing_parent_and_reads_it_again_when_restored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from hooks.context import profile_chain
    from hooks.mcp import _library
    from scripts.mcp_serving import lifespan as _lifespan

    for name in ("AGENTIHOOKS_BUNDLE_PATH", profile_chain.SHARED_BUNDLE_ENV, profile_chain.USER_BUNDLE_ENV):
        monkeypatch.delenv(name, raising=False)
    bundle = tmp_path / "bundle"
    for name in ("healthy", "parent", "child"):
        layer = bundle / "profiles" / name
        layer.mkdir(parents=True)
        (layer / "profile.yml").write_text(f"name: {name}\n" + ("extends: [parent]\n" if name == "child" else ""))
    for name in ("healthy", "parent"):
        layer = bundle / "profiles" / name
        (layer / "rules").mkdir()
        (layer / "rules/one.md").write_text(f"{name} before")
        (layer / "doctrine.yaml").write_text("version: 1\nsections:\n  rule/one:\n    path: rules/one.md\n")
    monkeypatch.setattr(
        profile_chain,
        "read_state",
        lambda: {"bundle": {"path": str(bundle)}, "active_profile": "healthy"},
    )
    monkeypatch.setattr(profile_chain, "active_profile", lambda _state: "healthy")
    homes = {}
    for name, chain in (("healthy", ["healthy"]), ("child", ["parent", "child"])):
        home = write_home(tmp_path / name, {"rule/one": f"{name} rendered"})
        (home / profile_chain.RENDER_STAMP).write_text(json.dumps({"chain": chain, "profiles": "source"}))
        LIBRARY.home(home)
        homes[name] = home
    healthy, child = homes["healthy"], homes["child"]
    assert _library.read(child, "rule/one") == "parent before"
    batches: asyncio.Queue[tuple[set[tuple[Any, str]], asyncio.Event]] = asyncio.Queue()

    async def source_changes(_roots: tuple[Path, ...]) -> AsyncIterator[set[tuple[Any, str]]]:
        while True:
            batch, processed = await batches.get()
            try:
                yield batch
            finally:
                processed.set()

    async def step(batch: set[tuple[Any, str]]) -> None:
        processed = asyncio.Event()
        await batches.put((batch, processed))
        await asyncio.wait_for(processed.wait(), 5)

    monkeypatch.setattr(_lifespan, "_source_changes", source_changes)
    monkeypatch.setattr(_lifespan, "_MEMBERSHIP_RECHECK_SECONDS", 0)
    instance = server()
    task = asyncio.create_task(_lifespan._watch_sources(instance))
    parent = bundle / "profiles/parent"
    healthy_rule = bundle / "profiles/healthy/rules/one.md"
    try:
        await step(set())
        parent.rename(tmp_path / "away")
        healthy_rule.write_text("healthy after")
        await step({(_lifespan.Change.modified, str(healthy_rule))})
        assert _library.read(healthy, "rule/one") == "healthy after"
        await step(set())
        warnings = [
            record for record in caplog.records if record.name == _lifespan.__name__ and record.levelname == "WARNING"
        ]
        assert len(warnings) == 1
        assert str(child) in warnings[0].getMessage()
        LIBRARY.refresh()
        (tmp_path / "away/rules/one.md").write_text("parent restored")
        (tmp_path / "away").rename(parent)
        await step(set())
        assert _library.read(child, "rule/one") == "parent restored"
        healthy_rule.write_text("healthy again")
        await step({(_lifespan.Change.modified, str(healthy_rule))})
        assert _library.read(healthy, "rule/one") == "healthy again"
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
