"""The page event stream carries the swarm per part, so one failing source blanks only its own part."""

import json
import re
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.swarm import commands, context_view, lifecycle, quota_refresh, recovery_view, tick_activity
from scripts.swarm.store import SwarmError
from scripts.swarm_ledger import ledger_server as server
from scripts.swarm_ledger.events import Hub
from scripts.swarm_ledger.ledger_server import swarm_status as read_swarm_status
from tests.swarm_ledger.ledger_page import open_body
from tests.swarm_ledger.test_caps_columns import browser as chromium_browser
from tests.swarm_ledger.test_page_events import SLUG, stub_page
from tests.swarm_ledger.test_page_events import live as page_live
from tests.swarm_ledger.test_tabs import DOC, SWARM

browser = chromium_browser
live = page_live
EVENTS_JS = Path(__file__).resolve().parents[2] / "scripts" / "swarm_ledger" / "static" / "js" / "events.js"
UNREAD = ("history", "transfers", "launch_checks")
FETCHED_NOT_RENDERED = {"findings"}
PUBLISHED = {
    "status": {
        "config": {"max_eng": 3},
        "quota": {"old": 1},
        "task_revisions": {"t1": 3},
        "agents": [{"name": "engineer", "lane": "eng"}],
        "tasks": {"claimed": 1},
        "handoffs": [{"seat": "eng-1"}],
        "doctor": {"slug": ""},
        "findings": [{"kind": "idle"}],
        "last_tick": 7,
        "promotion": {"green": True},
        "history": [1],
        "transfers": [2],
        "launch_checks": [3],
    }
}


def page_parts() -> list[str]:
    return sorted(
        {
            name
            for path in EVENTS_JS.parent.glob("*.js")
            for name in re.findall(r"(?<![\w./])(?:sw|swarm)\??\.([a-z_]+)", path.read_text(encoding="utf-8"))
        }
        | FETCHED_NOT_RENDERED
    )


@pytest.fixture
def sources(monkeypatch: pytest.MonkeyPatch) -> dict[str, Mock]:
    store = SimpleNamespace(
        redis=SimpleNamespace(
            get=lambda key: json.dumps(PUBLISHED) if key == "published" else None, exists=lambda key: True
        ),
        key=lambda slug, name: name,
        config=lambda slug: SimpleNamespace(state="running", autonomy="delegate", template=""),
    )
    readers = {
        "quota": (quota_refresh, "latest", None),
        "last_tick_activity": (tick_activity, "read", {"stage": "done"}),
        "top_bottleneck": (commands.bottleneck_status, "report", {"reason": "none"}),
        "commands": (commands, "rows", []),
        "terminals": (commands.visibility, "read", {}),
        "lifecycle": (lifecycle, "view", {"agents": {}, "controls": [], "operations": []}),
        "recovery": (recovery_view, "view", {"waiting": []}),
        "context": (context_view, "view", {"loaded": True}),
    }
    mocks: dict[str, Mock] = {}
    for key, (module, attribute, value) in readers.items():
        mocks[key] = Mock(return_value=value)
        monkeypatch.setattr(module, attribute, mocks[key])
    monkeypatch.setattr(context_view, "enabled", lambda environ: True)
    monkeypatch.setattr(commands.execution_card, "cards", lambda agents, terminals: ({}, 0))
    monkeypatch.setattr(server, "swarm_store", lambda: store)
    monkeypatch.setattr(server, "HUB", Hub())
    mocks["store"] = Mock(return_value=store)
    return mocks


def refuse(mock: Mock) -> None:
    mock.return_value = None
    mock.side_effect = RuntimeError("bottleneck report went away")


@pytest.mark.feature("ledger-stream-swarm-parts")
def test_a_healthy_view_streams_every_part_from_one_view_read(
    sources: dict[str, Mock], monkeypatch: pytest.MonkeyPatch
) -> None:
    views: list[str] = []
    parts: list[str] = []
    real_view = commands.view
    monkeypatch.setattr(commands, "view", lambda store, slug: (views.append(slug), real_view(store, slug))[1])
    monkeypatch.setattr(server, "swarm_part", lambda slug, name: parts.append(name) or {})
    expected = {key: value for key, value in real_view(sources["store"](), "proof").items() if key not in UNREAD}
    server.HUB.open("proof", lambda: server.stream_resources("proof"))
    server.sample_streams()
    assert server.HUB.resource("proof", "swarm") == expected
    assert (views, parts) == (["proof", "proof"], [])


@pytest.mark.feature("ledger-stream-swarm-parts")
def test_a_missing_swarm_streams_nothing(sources: dict[str, Mock], monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(slug: str) -> None:
        raise SwarmError("no swarm")

    monkeypatch.setattr(sources["store"](), "config", missing)
    assert server.stream_swarm("proof", None) is None
    assert server.stream_resources("proof") == {"swarm": None}


@pytest.mark.feature("ledger-stream-swarm-parts")
def test_one_failing_source_leaves_every_other_page_part_in_the_stream(sources: dict[str, Mock]) -> None:
    healthy = server.stream_swarm("proof", None)
    assert healthy and "top_bottleneck" in healthy
    refuse(sources["top_bottleneck"])
    assert server.stream_swarm("proof", None) == {
        name: healthy[name] for name in page_parts() if name in healthy and name != "top_bottleneck"
    }


@pytest.mark.feature("ledger-stream-swarm-parts")
def test_a_failing_part_keeps_the_value_the_stream_last_published(
    sources: dict[str, Mock], capsys: pytest.CaptureFixture[str]
) -> None:
    server.HUB.open("proof", lambda: server.stream_resources("proof"))
    healthy = server.HUB.resource("proof", "swarm")
    refuse(sources["top_bottleneck"])
    sources["recovery"].return_value = {"waiting": ["t1"]}
    server.sample_streams()
    assert "swarm part proof top_bottleneck: bottleneck report went away" in capsys.readouterr().err
    assert server.HUB.resource("proof", "swarm") == {**healthy, "recovery": {"waiting": ["t1"]}}
    assert [list(entry[3]["patch"]["o"]) for entry in server.HUB.channels["proof"].log] == [["recovery"]]


@pytest.mark.feature("ledger-stream-swarm-parts")
def test_a_swarm_streams_only_while_its_config_answers_or_is_kept(
    sources: dict[str, Mock], monkeypatch: pytest.MonkeyPatch
) -> None:
    healthy = server.stream_swarm("proof", None)
    assert healthy

    def unreadable(slug: str) -> None:
        raise RuntimeError("config read went away")

    monkeypatch.setattr(sources["store"](), "config", unreadable)
    assert server.stream_swarm("proof", None) is None
    assert server.stream_swarm("proof", None, {"config": healthy["config"]}) == {
        name: healthy[name] for name in page_parts() if name in healthy
    }


@pytest.mark.feature("ledger-stream-swarm-parts")
def test_a_swarm_whose_every_part_fails_streams_nothing_even_with_kept_values(
    sources: dict[str, Mock], monkeypatch: pytest.MonkeyPatch
) -> None:
    healthy = server.stream_swarm("proof", None)
    assert healthy

    def unreachable(*args: Any, **kwargs: Any) -> None:
        raise ConnectionError("redis went away")

    monkeypatch.setattr(server, "swarm_part", unreachable)
    refuse(sources["top_bottleneck"])
    assert server.stream_swarm("proof", None, healthy) is None


@pytest.mark.feature("ledger-stream-swarm-parts")
def test_the_stream_part_names_are_the_page_swarm_parts() -> None:
    assert set(server.STREAM_PARTS) == set(page_parts())


@pytest.mark.feature("ledger-stream-swarm-parts")
@pytest.mark.parametrize("partial", [False, True])
@pytest.mark.browser
def test_an_empty_or_partial_stream_swarm_keeps_the_parts_already_read(browser: Any, partial: bool) -> None:
    doc = {**DOC, "_meta": {"rev": 3}}
    full = {
        **SWARM,
        "agents": [{"name": "engineer readable", "lane": "eng", "status": "working", "profile": "frontend"}],
    }
    paused = {"config": {**SWARM["config"], "state": "paused"}, "tasks": {}}
    context, page, _ = stub_page(browser, [(doc, full, "full"), (doc, paused if partial else None, "next")])
    page.locator("#tab-swarm").click()
    page.wait_for_function("() => document.querySelector('#swarm-agents').textContent.includes('engineer readable')")
    if partial:
        page.wait_for_function("() => document.querySelector('#swarm-state').textContent === 'paused'", timeout=10000)
        assert page.locator("#swarm-note").text_content() == ""
    else:
        page.wait_for_function(
            "() => document.querySelector('#swarm-note').textContent.includes('Last observed state shown')"
        )
    assert "engineer readable" in (page.locator("#swarm-agents").text_content() or "")
    context.close()


@pytest.mark.feature("ledger-stream-swarm-parts")
def test_fallback_reads_only_page_parts_and_keeps_unused_previous_values(
    sources: dict[str, Mock], monkeypatch: pytest.MonkeyPatch
) -> None:
    healthy = server.stream_swarm("proof", None)
    assert healthy
    previous = {**healthy, "unused_previous": {"kept": True}}
    refuse(sources["top_bottleneck"])
    reader = Mock(wraps=server.swarm_part)
    monkeypatch.setattr(server, "swarm_part", reader)
    assert server.stream_swarm("proof", None, previous) == previous
    assert [call.args[1] for call in reader.call_args_list] == list(server.STREAM_PARTS)


@pytest.mark.feature("ledger-stream-swarm-parts")
@pytest.mark.browser
def test_live_whole_value_swarm_patches_keep_read_parts_and_granular_deletes_remove_them(
    browser: Any, live: Any
) -> None:
    base, status = live
    full = {
        **status["value"],
        "agents": [{"name": "engineer readable", "lane": "eng", "status": "working", "profile": "frontend"}],
    }
    status["value"] = full
    context = browser.new_context(viewport={"width": 1920, "height": 1080})
    requests = []
    context.on("request", lambda request: requests.append(request.url))
    page = context.new_page()
    page.on("pageerror", lambda error: print(error.stack))
    page.goto(f"{base}/{SLUG}")
    page.locator("#tab-swarm").click()
    page.wait_for_function("() => document.querySelector('#swarm-agents').textContent.includes('engineer readable')")
    server.HUB.publish(SLUG, "swarm", None)
    page.wait_for_function(
        "() => document.querySelector('#swarm-note').textContent.includes('Last observed state shown')"
    )
    paused = {"config": {**full["config"], "state": "paused"}, "tasks": full["tasks"]}
    server.HUB.publish(SLUG, "swarm", paused)
    page.wait_for_function("() => document.querySelector('#swarm-state').textContent === 'paused'")
    assert "engineer readable" in (page.locator("#swarm-agents").text_content() or "")
    assert page.locator("#swarm-note").text_content() == ""
    recovered = {**full, **paused}
    server.HUB.publish(SLUG, "swarm", recovered)
    page.wait_for_function("() => document.querySelector('#swarm-agents').textContent.includes('engineer readable')")
    server.HUB.publish(SLUG, "swarm", {key: value for key, value in recovered.items() if key != "agents"})
    page.wait_for_function("() => !document.querySelector('#swarm-agents').textContent.includes('engineer readable')")
    assert [url for url in requests if url.split("?")[0] == f"{base}/api/v1/ledgers/{SLUG}/events"] == [
        f"{base}/api/v1/ledgers/{SLUG}/events"
    ]
    context.close()


@pytest.mark.feature("ledger-stream-swarm-parts")
@pytest.mark.parametrize("first", ["swarm", "events"])
@pytest.mark.parametrize("part", ["agents", "doctor"])
@pytest.mark.browser
def test_initial_swarm_reads_and_partial_streams_share_parts_in_either_order(
    browser: Any, live: Any, first: str, part: str
) -> None:
    base, status = live
    full = {
        **status["value"],
        "agents": [{"name": "engineer readable", "lane": "eng", "status": "working", "profile": "frontend"}],
    }
    full["config"] = {**full["config"], "scaling": "auto", "max_eng": 1, "lane_ceilings": {"eng": 7}}
    full["doctor"] = {"slug": ""}
    partial = {"config": {**full["config"], "state": "paused"}, "tasks": full["tasks"], "quota": []}
    context = browser.new_context(viewport={"width": 1920, "height": 1080})
    pending: dict[str, Any] = {}

    def hold(route: Any) -> None:
        name = route.request.url.split("?")[0].rsplit("/", 1)[1]
        if name in {"config", part, "events"}:
            pending[name] = route
            route.request.frame.evaluate("name => { (window.heldSwarmReads ||= {})[name] = true; }", name)
        elif name in full:
            route.fulfill(status=200, json={"data": full[name]})
        else:
            route.fulfill(status=404, json={"error": "unknown part"})

    context.route(f"{base}/api/v1/ledgers/{SLUG}/swarm/*", hold)
    context.route(f"{base}/api/v1/ledgers/{SLUG}/events", hold)
    page = context.new_page()
    page.on("pageerror", lambda error: print(error.stack))
    page.goto(f"{base}/{SLUG}", wait_until="domcontentloaded")
    page.locator("#tab-swarm").click()
    page.wait_for_function("part => ['config', part, 'events'].every(name => window.heldSwarmReads?.[name])", arg=part)
    if first == "swarm":
        pending["config"].fulfill(status=200, json={"data": full["config"]})
        pending[part].fulfill(status=200, json={"data": full[part]})
        page.wait_for_function(
            "() => document.querySelector('#swarm-agents').textContent.includes('engineer readable')"
        )
    pending["events"].fulfill(status=200, content_type="text/event-stream", body=open_body(DOC, partial))
    page.wait_for_function("() => document.querySelector('#swarm-state').textContent === 'paused'")
    if first == "events":
        pending["config"].fulfill(status=200, json={"data": full["config"]})
        pending[part].fulfill(status=200, json={"data": full[part]})
    page.wait_for_function(
        "() => document.querySelector('#swarm-state').textContent === 'paused' && "
        "document.querySelector('#swarm-agents').textContent.includes('engineer readable') && "
        "document.querySelector('#cap-eng').value === '7'",
        timeout=5000,
    )
    context.close()


def _until(page: Any, ready: Callable[[], object]) -> None:
    for _ in range(500):
        if ready():
            return
        page.wait_for_timeout(20)
    raise AssertionError("the page never got there")


LOAD_READ_STATE = """async () => {
  window.readState = await import(new URL("read_state.js", document.querySelector('script[type="module"]').src));
}"""
STREAM_DRAWN_AND_AGENTS_HELD = """() => {
  const { readNames, readPending } = window.readState;
  const names = readNames("swarm/");
  return window.agentsHeld && !names.includes("swarm/config")
    && names.filter((name) => readPending(name)).join() === "swarm/agents"
    && document.querySelector("#swarm-state").textContent === "running";
}"""


@pytest.mark.feature("ledger-stream-swarm-parts")
@pytest.mark.parametrize("reason", [None, ""], ids=["stream", "no-reason"])
@pytest.mark.parametrize(
    ("answer", "shown"),
    [
        ({"status": 200, "json": {"data": [{"name": "engineer readable", "lane": "eng"}]}}, "engineer readable"),
        ({"status": 503, "body": "temporarily unavailable"}, "unreadable"),
    ],
    ids=["answered", "failed"],
)
@pytest.mark.browser
def test_a_part_read_that_ends_after_the_swarm_was_lost_leaves_it_marked_as_lost(
    browser: Any, live: Any, answer: dict[str, Any], shown: str, reason: str | None
) -> None:
    base, status = live
    full = status["value"]
    status["value"] = {name: value for name, value in full.items() if name != "agents"}
    context = browser.new_context(viewport={"width": 1920, "height": 1080})
    held: list[Any] = []

    def hold(route: Any) -> None:
        held.append(route)
        route.request.frame.evaluate("() => { window.agentsHeld = true; }")

    context.route(f"{base}/api/v1/ledgers/{SLUG}/swarm/agents?*", hold)
    page = context.new_page()
    page.on("pageerror", lambda error: print(error.stack))
    page.goto(f"{base}/{SLUG}#swarm")
    page.evaluate(LOAD_READ_STATE)
    page.wait_for_function(STREAM_DRAWN_AND_AGENTS_HELD)
    if reason is None:
        server.HUB.publish(SLUG, "swarm", None)
    else:
        page.evaluate(
            "async reason => (await import(performance.getEntriesByType('resource').map(entry => entry.name)"
            ".find(name => name.endsWith('/js/swarm.js')))).swarmLost(reason)",
            reason,
        )
    page.wait_for_function(
        "() => document.querySelector('#swarm-note').textContent.includes('Last observed state shown')"
    )
    held[0].fulfill(**answer)
    page.wait_for_function("shown => document.querySelector('#swarm-agents').textContent.includes(shown)", arg=shown)
    assert "Last observed state shown" in (page.locator("#swarm-note").text_content() or "")
    assert page.locator("#capacity-unavailable").is_visible()
    server.HUB.publish(SLUG, "swarm", full)
    page.wait_for_function("() => !document.querySelector('#swarm-note').textContent")
    assert not page.locator("#capacity-unavailable").is_visible()
    context.close()


@pytest.mark.feature("ledger-stream-swarm-parts")
@pytest.mark.parametrize("gone", [False, True])
@pytest.mark.browser
def test_a_stream_that_comes_back_without_a_change_ends_only_the_loss_of_the_connection(
    browser: Any, live: Any, gone: bool
) -> None:
    base, _ = live
    note = "text => document.querySelector('#swarm-note').textContent.includes(text)"
    context = browser.new_context(viewport={"width": 1920, "height": 1080})
    page = context.new_page()
    page.on("pageerror", lambda error: print(error.stack))
    page.goto(f"{base}/{SLUG}")
    page.locator("#tab-swarm").click()
    page.wait_for_function("() => document.querySelector('#swarm-state').textContent === 'running'")
    _until(page, lambda: server.HUB.resource(SLUG, "swarm"))
    if gone:
        server.HUB.publish(SLUG, "swarm", None)
        page.wait_for_function(note, arg="no swarm for this ledger")
    events = f"{base}/api/v1/ledgers/{SLUG}/events"
    context.route(events, lambda route: route.fulfill(status=503, body="temporarily unavailable"))
    server.HUB.drain()
    page.wait_for_function(note, arg="server answered 503")
    server.HUB.closing = False
    context.unroute(events)
    if gone:
        page.wait_for_function(note, arg="no swarm for this ledger")
    else:
        page.wait_for_function("() => !document.querySelector('#swarm-note').textContent")
    assert page.locator("#capacity-unavailable").is_visible() is gone
    context.close()


@pytest.mark.feature("ledger-stream-swarm-parts")
@pytest.mark.browser
def test_a_stream_deletion_invalidates_a_pending_part_reply(browser: Any, live: Any) -> None:
    base, status = live
    context = browser.new_context(viewport={"width": 1920, "height": 1080})
    pending: dict[str, Any] = {}
    partial = {"config": {**status["value"]["config"], "state": "paused"}, "tasks": {}}
    deletion = {"patch": {"o": {"agents": {"d": 1}}}}

    def hold(route: Any) -> None:
        name = route.request.url.split("?")[0].rsplit("/", 1)[1]
        if name in {"agents", "events"}:
            pending[name] = route
            route.request.frame.evaluate("name => { (window.heldSwarmReads ||= {})[name] = true; }", name)
        elif name in status["value"]:
            route.fulfill(status=200, json={"data": status["value"][name]})
        else:
            route.fulfill(status=404, json={"error": "unknown part"})

    context.route(f"{base}/api/v1/ledgers/{SLUG}/swarm/*", hold)
    context.route(f"{base}/api/v1/ledgers/{SLUG}/events", hold)
    page = context.new_page()
    page.on("pageerror", lambda error: print(error.stack))
    page.goto(f"{base}/{SLUG}", wait_until="domcontentloaded")
    page.locator("#tab-swarm").click()
    page.wait_for_function("() => ['agents', 'events'].every(name => window.heldSwarmReads?.[name])")
    pending["events"].fulfill(
        status=200,
        content_type="text/event-stream",
        body=open_body(DOC, partial) + f"event: swarm\ndata: {json.dumps(deletion)}\n\n",
    )
    page.wait_for_function("() => document.querySelector('#swarm-state').textContent === 'paused'")
    pending["agents"].fulfill(
        status=200, json={"data": [{"name": "stale engineer", "lane": "eng", "status": "working"}]}
    )
    page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
    assert "stale engineer" not in (page.locator("#swarm-agents").text_content() or "")
    context.close()


@pytest.mark.feature("ledger-stream-swarm-parts")
@pytest.mark.browser
def test_one_failed_source_keeps_the_other_parts_on_the_scratch_page(
    browser: Any, sources: dict[str, Mock], live: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    base, _ = live
    published = {
        **SWARM,
        "config": {**SWARM["config"], "state": "running", "max_eng": 4, "max_ci": 1, "max_plan": 1},
        "agents": [
            {"name": f"proof engineer {n}", "lane": "eng", "status": "working", "profile": "frontend"}
            for n in range(1, 5)
        ],
    }
    monkeypatch.setitem(PUBLISHED, "status", published)
    refuse(sources["top_bottleneck"])
    monkeypatch.setattr(server, "swarm_status", read_swarm_status)
    streamed = server.stream_swarm(SLUG, None)
    assert streamed is not None
    assert len(streamed["agents"]) == 4
    assert len(server.swarm_part(SLUG, "agents")["agents"]) == 4
    context = browser.new_context(viewport={"width": 1920, "height": 1080})
    page = context.new_page()
    page.on("pageerror", lambda error: print(error.stack))
    page.goto(f"{base}/{SLUG}")
    page.locator("#tab-swarm").click()
    try:
        page.wait_for_function("() => document.querySelector('#swarm-agents').textContent.includes('proof engineer 4')")
        assert page.locator("#swarm-state").text_content() == "running"
        assert sources["top_bottleneck"].called
    finally:
        output = Path("test-results")
        output.mkdir(exist_ok=True)
        page.screenshot(path=str(output / "stream-one-source-failing-1920.png"))
        context.close()
