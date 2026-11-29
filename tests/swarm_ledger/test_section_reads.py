import json
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm import commands
from scripts.swarm_ledger import ledger_server
from scripts.swarm_ledger.api import resources, routes, summary
from tests.swarm_ledger.test_api_v1 import authority_live, live, request, stored
from tests.swarm_ledger.test_summary_read import document

__all__ = ["authority_live", "live", "commands", "routes"]


@pytest.mark.feature("ledger-section-reads")
def test_summary_reply_preserves_the_complete_existing_shape() -> None:
    parts = {"title": "Report", "overview": "Intent", "sources": ["plan.md"], "questions": [], "_meta": {"rev": 9}}
    assert summary.build(parts, [], ("", False), ledger_server.PAGE_LIMITS) == {
        "title": "Report",
        "overview": "Intent",
        "sources": ["plan.md"],
        "questions": [],
        "marks": {"frozen": [], "held": []},
        "phase_status": {},
        "sections": {name: {"open": 0, "states": {}} for name in summary.PAGED},
        "_meta": {"rev": 9, "closed": {}, "limits": ledger_server.PAGE_LIMITS, "events": []},
    }


@pytest.mark.feature("ledger-section-reads")
@pytest.mark.parametrize(
    "name", ["priorities", "questions", "notes", "chat", "artifacts", "artifact_trash", "sources", "plans"]
)
def test_each_summary_list_has_its_own_bounded_read(
    live: dict[str, Any], monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    state = document()
    rows: list[Any] = ["first", "second", "third"] if name == "sources" else [{"id": f"row-{at}"} for at in range(3)]
    state[name] = rows
    stored(monkeypatch, state)
    status, reply = request(live, "GET", f"sections/{name}?offset=1&limit=1")
    assert status == 200
    assert reply == {"data": rows[1:2], "revision": resources.revision(rows[1:2]), "total": 3, "next_offset": 2}


@pytest.mark.feature("ledger-section-reads")
@pytest.mark.parametrize("name", ["marks", "phase_status", "meta"])
def test_each_summary_object_has_its_own_read(live: dict[str, Any], monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    stored(monkeypatch, document())
    status, aggregate = request(live, "GET", "summary")
    assert status == 200
    expected = aggregate["data"].get(name)
    if name == "meta":
        expected = {
            key: value
            for key, value in aggregate["data"].items()
            if key
            not in {
                "priorities",
                "questions",
                "notes",
                "chat",
                "artifacts",
                "artifact_trash",
                "sources",
                "plans",
                "marks",
                "phase_status",
            }
        }
    status, reply = request(live, "GET", f"sections/{name}")
    assert status == 200
    assert reply == {"data": expected, "revision": resources.revision(expected)}


@pytest.mark.feature("ledger-section-reads")
def test_a_failed_stored_part_leaves_other_section_reads_available(
    live: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    state = document()
    state["notes"] = [{"id": "note-one", "text": "Saved"}]
    stored(monkeypatch, state)

    def read(slug: str, *keys: str) -> dict[str, Any]:
        if "notes" in keys:
            raise OSError("unreadable notes")
        return {key: state[key] for key in keys if key in state}

    monkeypatch.setattr(ledger_server.repository, "read", read)
    status, failed = request(live, "GET", "sections/notes")
    assert status == 503
    assert failed == {"error": {"code": "section_unavailable", "message": "Section notes could not be read"}}
    assert request(live, "GET", "sections/sources")[1]["data"] == ["plan.md"]
    assert request(live, "GET", "sections/meta")[0] == 200


@pytest.mark.feature("ledger-section-reads")
@pytest.mark.parametrize("path", ["sections/unknown", "swarm/unknown"])
def test_unknown_parts_answer_not_found(live: dict[str, Any], monkeypatch: pytest.MonkeyPatch, path: str) -> None:
    monkeypatch.setattr(ledger_server, "swarm_status", lambda slug: {"running": True})
    monkeypatch.setattr(ledger_server, "swarm_part", lambda slug, name: {})
    assert request(live, "GET", path)[0] == 404


@pytest.mark.feature("ledger-section-reads")
def test_a_swarm_scalar_read_bypasses_the_aggregate_view(live: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    published = {"status": {"promotion": {"state": "green"}, "agents": []}}
    store = SimpleNamespace(redis=SimpleNamespace(get=lambda key: json.dumps(published)), key=lambda slug, name: name)
    monkeypatch.setattr(ledger_server, "swarm_store", lambda: store)

    def refused(slug: str) -> None:
        raise OSError("unrelated swarm source")

    monkeypatch.setattr(ledger_server, "swarm_status", refused)
    status, reply = request(live, "GET", "swarm/promotion")
    assert status == 200
    assert reply == {"data": {"state": "green"}, "revision": resources.revision({"state": "green"})}


@pytest.mark.feature("ledger-section-reads")
def test_swarm_discovery_names_every_non_list_part() -> None:
    status = {"running": True, "quota": None, "agents": []}
    assert resources.swarm_read(status, "swarm", {}) == {
        "data": {"running": True, "quota": None},
        "revision": resources.revision({"running": True, "quota": None}),
        "collections": ["agents"],
        "parts": ["running", "quota"],
    }


@pytest.mark.feature("ledger-section-reads")
@pytest.mark.parametrize(
    "name",
    [
        "config",
        "quota",
        "last_tick_activity",
        "top_bottleneck",
        "commands",
        "terminals",
        "executions",
        "ledger_state_projection_errors",
        "lifecycle",
        "recovery",
        "context",
        "promotion",
        "agents",
        "missing",
    ],
)
def test_swarm_parts_only_invoke_their_own_live_sources(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    from typing import cast
    from unittest.mock import Mock

    from scripts.swarm import context_view, lifecycle, quota_refresh, recovery_view, tick_activity

    published = {
        "status": {
            "config": {"kept": 1},
            "quota": {"old": 1},
            "task_revisions": {"t": 3},
            "agents": [{"name": "one"}],
            "promotion": {"green": True},
        }
    }
    config = SimpleNamespace(state="running", autonomy="delegate")
    store = SimpleNamespace(
        redis=SimpleNamespace(get=Mock(return_value=json.dumps(published))),
        key=Mock(return_value="published"),
        config=Mock(return_value=config),
    )
    monkeypatch.setattr(commands.time, "time_ns", lambda: 10_000_000_000)
    readers = {
        "quota": (quota_refresh, "latest", {"new": 2}),
        "last_tick_activity": (tick_activity, "read", {"stage": "done"}),
        "top_bottleneck": (commands.bottleneck_status, "report", {"reason": "none"}),
        "commands": (commands, "rows", [{"id": "command"}]),
        "terminals": (commands.visibility, "read", {"panes": []}),
        "lifecycle": (lifecycle, "view", {"seats": []}),
        "recovery": (recovery_view, "view", {"waiting": []}),
        "context": (context_view, "view", {"loaded": True}),
    }
    mocks: dict[str, Any] = {}
    for key, (module, attribute, value) in readers.items():
        mocks[key] = Mock(return_value=value)
        monkeypatch.setattr(module, attribute, mocks[key])
    enabled = Mock(return_value=True)
    cards = Mock(return_value=([{"execution": 1}], [{"error": 2}]))
    monkeypatch.setattr(context_view, "enabled", enabled)
    monkeypatch.setattr(commands.execution_card, "cards", cards)
    expected = {key: value[2] for key, value in readers.items()}
    expected.update(
        config={"kept": 1, "state": "running", "autonomy": "delegate"},
        executions=[{"execution": 1}],
        ledger_state_projection_errors=[{"error": 2}],
        promotion={"green": True},
        agents=[{"name": "one"}],
    )
    assert commands.part(cast(Any, store), "proof", name) == ({} if name == "missing" else {name: expected[name]})
    called = {key for key, mock in mocks.items() if mock.called}
    assert called == (
        {"terminals"} if name in ("executions", "ledger_state_projection_errors") else {name} & mocks.keys()
    )
    assert store.config.called is (name == "config")
    assert cards.called is (name in ("executions", "ledger_state_projection_errors"))
    assert enabled.called is (name == "context")
    if name in ("last_tick_activity", "top_bottleneck", "commands", "terminals", "recovery", "context"):
        store.redis.get.assert_not_called()
        store.key.assert_not_called()
    else:
        store.redis.get.assert_called_once_with("published")
        store.key.assert_called_once_with("proof", "published")
    if name == "lifecycle":
        mocks[name].assert_called_once_with(store, "proof", task_revisions={"t": 3})
    if name == "quota":
        mocks[name].assert_called_once_with(store, "proof", {"old": 1})
    if name in ("last_tick_activity", "commands"):
        mocks[name].assert_called_once_with(store, "proof")
    if name in ("top_bottleneck", "terminals", "recovery", "context"):
        mocks[name].assert_called_once_with(store, "proof", 10_000)
    if name in ("executions", "ledger_state_projection_errors"):
        cards.assert_called_once_with([{"name": "one"}], {"panes": []})
    if name != "missing":
        assert commands.part(cast(Any, store), "proof", name)[name] == commands.view(cast(Any, store), "proof")[name]


@pytest.mark.feature("ledger-section-reads")
def test_a_failed_swarm_part_leaves_other_parts_readable(live: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import lifecycle

    stored(monkeypatch, document())
    store = SimpleNamespace(
        redis=SimpleNamespace(get=lambda key: json.dumps({"status": {"promotion": {"green": True}}})),
        key=lambda slug, name: name,
    )
    monkeypatch.setattr(ledger_server, "swarm_store", lambda: store)

    def refused(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("unrelated lifecycle source")

    monkeypatch.setattr(lifecycle, "view", refused)
    assert request(live, "GET", "swarm/lifecycle") == (
        503,
        {"error": {"code": "section_unavailable", "message": "Section lifecycle could not be read"}},
    )
    assert request(live, "GET", "swarm/promotion")[1]["data"] == {"green": True}
    assert request(live, "GET", "sections/sources")[1]["data"] == ["plan.md"]


@pytest.mark.feature("ledger-section-reads")
def test_section_cache_tracks_its_own_content(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import Mock

    state: dict[str, Any] = {"notes": [{"id": "first"}]}
    monkeypatch.setattr(ledger_server, "SECTIONS", {})
    read = Mock(side_effect=lambda slug, *keys: {key: state[key] for key in keys})
    monkeypatch.setattr(ledger_server.repository, "read", read)
    builder = Mock(wraps=summary.list_part)
    monkeypatch.setattr(summary, "list_part", builder)
    assert ledger_server.ledger_section("proof", "notes") == [{"id": "first"}]
    assert ledger_server.ledger_section("proof", "notes") == [{"id": "first"}]
    builder.assert_called_once()
    state["notes"] = [{"id": "second"}]
    assert ledger_server.ledger_section("proof", "notes") == [{"id": "second"}]
    assert builder.call_count == 2
    assert all(call.args == ("proof", "notes") for call in read.call_args_list)


@pytest.mark.feature("ledger-section-reads")
@pytest.mark.parametrize("query", ["state=open", "cursor=" + "a" * 64 + ":0", "q=text", "targets=one", "ids=one"])
def test_section_reads_reject_unrelated_query_keys(live: dict[str, Any], query: str) -> None:
    assert request(live, "GET", f"sections/notes?{query}")[0] == 400
    assert request(live, "GET", "sections/meta?limit=1")[0] == 400


@pytest.mark.feature("ledger-section-reads")
def test_question_part_keeps_the_same_closed_window(monkeypatch: pytest.MonkeyPatch) -> None:
    state = document()
    state["questions"] = [{"id": f"q-{at}", "answers": [{"text": "done"}]} for at in range(12)] + [{"id": "open"}]
    built = summary.build(
        {key: value for key, value in state.items() if key != "tasks"},
        state["tasks"],
        ("", False),
        ledger_server.PAGE_LIMITS,
    )
    stored(monkeypatch, state)
    assert ledger_server.ledger_section("proof", "questions") == built["questions"] == state["questions"][2:]


@pytest.mark.feature("ledger-section-reads")
def test_swarm_parts_preserve_optional_published_values(monkeypatch: pytest.MonkeyPatch) -> None:
    from typing import cast
    from unittest.mock import Mock

    from scripts.swarm import context_view, lifecycle, quota_refresh

    store = SimpleNamespace(
        redis=SimpleNamespace(get=Mock(return_value=None)),
        key=lambda slug, name: name,
        config=lambda slug: SimpleNamespace(state="running", autonomy="delegate", extra=3),
    )
    assert commands.part(cast(Any, store), "proof", "agents") == {"agents": []}
    assert commands.part(cast(Any, store), "proof", "tasks") == {"tasks": {}}
    assert commands.part(cast(Any, store), "proof", "config") == {
        "config": {"state": "running", "autonomy": "delegate", "extra": 3}
    }
    store.redis.get.return_value = json.dumps({"status": {"quota": {"old": 1}}})
    monkeypatch.setattr(quota_refresh, "latest", lambda *args: None)
    assert commands.part(cast(Any, store), "proof", "quota") == {"quota": {"old": 1}}
    store.redis.get.return_value = json.dumps({"status": {}})
    assert commands.part(cast(Any, store), "proof", "quota") == {"quota": None}
    monkeypatch.setattr(context_view, "enabled", lambda environ: False)
    assert commands.part(cast(Any, store), "proof", "context") == {"context": None}
    life = Mock(return_value={})
    monkeypatch.setattr(lifecycle, "view", life)
    assert commands.part(cast(Any, store), "proof", "lifecycle") == {"lifecycle": {}}
    life.assert_called_once_with(store, "proof", task_revisions={})
    monkeypatch.setattr(commands.visibility, "read", lambda *args: {})
    cards = Mock(return_value=({}, 0))
    monkeypatch.setattr(commands.execution_card, "cards", cards)
    assert commands.part(cast(Any, store), "proof", "executions") == {"executions": {}}
    cards.assert_called_once_with([], {})


@pytest.mark.feature("ledger-section-reads")
def test_a_swarm_domain_error_is_unavailable_for_only_its_part(
    live: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm.store import SwarmError

    def refused(slug: str) -> None:
        raise SwarmError("unreadable configuration")

    store = SimpleNamespace(
        redis=SimpleNamespace(get=lambda key: json.dumps({"status": {"promotion": 3}})),
        key=lambda slug, name: name,
        config=refused,
    )
    monkeypatch.setattr(ledger_server, "swarm_store", lambda: store)
    assert request(live, "GET", "swarm/config") == (
        503,
        {"error": {"code": "section_unavailable", "message": "Section config could not be read"}},
    )
    assert request(live, "GET", "swarm/promotion")[1]["data"] == 3


@pytest.mark.feature("ledger-section-reads")
def test_missing_and_empty_list_parts_remain_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    stored(monkeypatch, {})
    assert ledger_server.ledger_section("proof", "notes") == []
    assert ledger_server.ledger_section("proof", "questions") == []
    assert summary.build({"notes": None}, [], ("", False), {})["notes"] is None


@pytest.mark.feature("ledger-section-reads")
@pytest.mark.parametrize(
    "name", ["last_tick_activity", "top_bottleneck", "commands", "terminals", "recovery", "context"]
)
def test_live_swarm_parts_never_read_unrelated_published_status(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    from typing import cast
    from unittest.mock import Mock

    from scripts.swarm import context_view, recovery_view, tick_activity

    published = Mock(side_effect=OSError("unreadable published status"))
    store = SimpleNamespace(redis=SimpleNamespace(get=published), key=lambda slug, key: key)
    monkeypatch.setattr(tick_activity, "read", lambda *args: {"tick": True})
    monkeypatch.setattr(commands.bottleneck_status, "report", lambda *args: {"clear": True})
    monkeypatch.setattr(commands, "rows", lambda *args: [])
    monkeypatch.setattr(commands.visibility, "read", lambda *args: {})
    monkeypatch.setattr(recovery_view, "view", lambda *args: {"ready": True})
    monkeypatch.setattr(context_view, "enabled", lambda environ: False)
    expected: dict[str, Any] = {
        "last_tick_activity": {"tick": True},
        "top_bottleneck": {"clear": True},
        "commands": [],
        "terminals": {},
        "recovery": {"ready": True},
        "context": None,
    }
    assert commands.part(cast(Any, store), "proof", name) == {name: expected[name]}
    published.assert_not_called()
