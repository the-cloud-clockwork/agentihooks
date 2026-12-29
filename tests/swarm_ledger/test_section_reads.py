import json
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm import commands
from scripts.swarm_ledger import ledger_server
from scripts.swarm_ledger.api import resources, routes, summary
from scripts.swarm_ledger.repository import refresh
from tests.swarm_ledger.test_api_v1 import SLUG, authority_live, live, request, stored
from tests.swarm_ledger.test_summary_read import document

__all__ = ["authority_live", "live", "commands", "routes"]


@pytest.fixture(autouse=True)
def every_part_read_afresh(monkeypatch: pytest.MonkeyPatch) -> None:
    """The stored ledgers here are stand-ins with no change log, so each new generation reads every part again."""

    def touched_parts(slug: str, since: int) -> tuple[int, set[str] | None]:
        found = ledger_server.stored_ledgers().generation(slug)
        return found, set() if found == since else None

    monkeypatch.setattr(ledger_server.repository, "touched_parts", touched_parts, raising=False)
    monkeypatch.setattr(refresh, "HELD", {})


@pytest.mark.feature("ledger-section-reads")
def test_summary_reply_preserves_the_complete_existing_shape() -> None:
    parts = {"title": "Report", "overview": "Intent", "sources": ["plan.md"], "questions": [], "_meta": {"rev": 9}}
    assert summary.build(parts, [], ledger_server.PAGE_LIMITS) == {
        "title": "Report",
        "overview": "Intent",
        "sources": ["plan.md"],
        "questions": [],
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
    state = document()
    state["artifacts"] = [{"id": "artifact-one"}]
    state["plans"] = [{"id": "plan-one"}]
    stored(monkeypatch, state)
    status, aggregate = request(live, "GET", "summary")
    assert status == 200
    expected = aggregate["data"].get(name)
    if name == "marks":
        assert name not in aggregate["data"]
        expected = summary.marks_part(state, ledger_server.doctor_holds(SLUG))
        assert expected == ledger_server.page_view(document(), "", False)["marks"]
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
                "phase_status",
            }
        }
    status, reply = request(live, "GET", f"sections/{name}")
    assert status == 200
    assert reply["data"] == expected
    assert reply["revision"] == resources.revision(expected)
    if name == "marks":
        assert reply["total"] == len(set(expected["held"]))
        assert reply["next_offset"] is None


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
    message = "No such ledger section" if path.startswith("sections/") else "No such swarm resource"
    assert request(live, "GET", path) == (404, {"error": {"code": "resource_missing", "message": message}})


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

    def configuration(slug: str) -> SimpleNamespace:
        assert slug == "proof"
        return config

    store = SimpleNamespace(
        redis=SimpleNamespace(get=Mock(return_value=json.dumps(published))),
        key=Mock(return_value="published"),
        config=Mock(side_effect=configuration),
    )
    monkeypatch.setattr(commands.time, "time_ns", lambda: 10_000_000_001)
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
    enabled = Mock(side_effect=lambda environ: environ is commands.os.environ)
    cards = Mock(return_value=([{"execution": 1}], [{"error": 2}]))
    monkeypatch.setattr(context_view, "enabled", enabled)
    monkeypatch.setattr(commands.execution_card, "cards", cards)
    expected = {key: value[2] for key, value in readers.items()}
    expected.update(
        config={"kept": 1, "state": "running", "autonomy": "delegate", "master_model": "fable"},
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
        mocks["terminals"].assert_called_once_with(store, "proof", 10_000)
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
def test_section_cache_tracks_the_ledger_generation(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import Mock

    from tests.swarm_ledger.api_fakes import task_rows

    entry = SimpleNamespace(generation=1, state={"notes": [{"id": "first"}]})
    monkeypatch.setattr(ledger_server, "SECTIONS", {})
    monkeypatch.setattr(routes.task_list, "HELD", {})
    monkeypatch.setattr(ledger_server.repository, "task_rows", task_rows(lambda: entry))
    monkeypatch.setattr(ledger_server.repository, "generation", lambda slug: entry.generation)
    read = Mock(side_effect=lambda slug, *keys: {key: entry.state[key] for key in keys})
    monkeypatch.setattr(ledger_server.repository, "read", read)
    builder = Mock(wraps=summary.list_part)
    monkeypatch.setattr(summary, "list_part", builder)
    assert ledger_server.ledger_section("proof", "notes") == [{"id": "first"}]
    assert ledger_server.ledger_section("proof", "notes") == [{"id": "first"}]
    builder.assert_called_once()
    entry.state = {"notes": [{"id": "second"}]}
    entry.generation = 2
    assert ledger_server.ledger_section("proof", "notes") == [{"id": "second"}]
    assert builder.call_count == 2
    assert all(call.args == ("proof", "notes") for call in read.call_args_list)


@pytest.mark.feature("ledger-section-reads")
@pytest.mark.parametrize("query", ["state=open", "cursor=" + "a" * 64 + ":0", "q=text", "targets=one", "ids=one"])
def test_section_reads_reject_unrelated_query_keys(live: dict[str, Any], query: str) -> None:
    expected = (400, {"error": {"code": "schema_invalid", "message": "Only list sections take offset and limit"}})
    assert request(live, "GET", f"sections/notes?{query}") == expected
    assert request(live, "GET", "sections/meta?limit=1") == expected


@pytest.mark.feature("ledger-section-reads")
def test_question_part_keeps_the_same_closed_window(monkeypatch: pytest.MonkeyPatch) -> None:
    state = document()
    state["questions"] = [{"id": f"q-{at}", "answers": [{"text": "done"}]} for at in range(12)] + [{"id": "open"}]
    built = summary.build(
        {key: value for key, value in state.items() if key != "tasks"},
        state["tasks"],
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
        "config": {"state": "running", "autonomy": "delegate", "extra": 3, "master_model": "fable"}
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
    assert summary.build({"notes": None}, [], {})["notes"] is None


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


@pytest.mark.feature("ledger-section-reads")
def test_section_pages_keep_exact_byte_boundaries_and_continue(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [{"id": "one", "text": "first"}, {"id": "two", "text": "ok"}]
    full = resources.closed_reply(rows, 2, 0)
    monkeypatch.setattr(resources, "MAX_REPLY", resources.reply_size(full))
    assert resources.section_page(rows, {"limit": 2}) == full
    first = resources.closed_reply(rows[:1], 2, 0)
    monkeypatch.setattr(resources, "MAX_REPLY", resources.reply_size(first))
    assert resources.section_page(rows, {"limit": 2}) == first
    assert resources.section_page(rows, {"offset": 1, "limit": 1}) == resources.closed_reply(rows[1:], 2, 1)


@pytest.mark.feature("ledger-section-reads")
def test_a_section_row_over_the_byte_limit_requires_export() -> None:
    from scripts.swarm_ledger.api.errors import APIError

    row = {"id": "large", "text": "x" * (resources.MAX_REPLY + 1)}
    with pytest.raises(APIError) as caught:
        resources.section_page([row], {})
    assert caught.value.status == 413
    assert caught.value.envelope() == {
        "error": {"code": "resource_too_large", "message": "Use the explicit export operation for this resource"}
    }


@pytest.mark.feature("ledger-section-reads")
def test_named_reads_keep_the_requested_ledger_identity(live: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import Mock

    from tests.swarm_ledger.test_api_v1 import SLUG

    section = Mock(return_value=[])
    monkeypatch.setattr(ledger_server, "ledger_section", section)
    assert request(live, "GET", "sections/notes")[0] == 200
    section.assert_called_once_with(SLUG, "notes")
    store = object()
    source = Mock(return_value={"promotion": 3})
    monkeypatch.setattr(ledger_server, "swarm_store", lambda: store)
    monkeypatch.setattr(commands, "part", source)
    assert request(live, "GET", "swarm/promotion")[1]["data"] == 3
    source.assert_called_once_with(store, SLUG, "promotion")


@pytest.mark.feature("ledger-section-reads")
def test_marks_use_cached_tasks_and_the_requested_doctor_holds(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import Mock

    state = document()
    stored(monkeypatch, state)
    monkeypatch.setattr(ledger_server, "SECTIONS", {})
    cached = [{"id": "cached-task", "state": "open", "phase": "p1", "rank": "normal"}]
    tasks = Mock(return_value=(1, {}, cached))
    monkeypatch.setattr(routes.task_list, "rows", tasks)

    def read(slug: str, *keys: str) -> dict[str, Any]:
        assert slug == "proof"
        assert "tasks" not in keys
        return {key: state[key] for key in keys if key in state}

    reader = Mock(side_effect=read)
    monkeypatch.setattr(ledger_server.repository, "read", reader)
    holds = Mock(return_value=("", True))
    monkeypatch.setattr(ledger_server, "doctor_holds", holds)
    result = ledger_server.ledger_section("proof", "marks")
    assert "tasks/cached-task" in result["held"]
    holds.assert_called_once_with("proof")
    tasks.assert_called_once_with(ledger_server.repository, "proof")
    assert set(reader.call_args.args[1:]) == {"plans", "phases", "slices", "freezes"}


@pytest.mark.feature("ledger-section-reads")
def test_section_caches_do_not_share_values_between_names(monkeypatch: pytest.MonkeyPatch) -> None:
    stored(monkeypatch, {})
    monkeypatch.setattr(ledger_server, "SECTIONS", {})
    monkeypatch.setattr(routes.task_list, "rows", lambda repository, slug: (1, {}, []))
    meta = ledger_server.ledger_section("proof", "meta")
    assert "sections" in meta
    assert ledger_server.ledger_section("proof", "phase_status") == {}


@pytest.mark.feature("ledger-section-reads")
def test_meta_reads_keep_active_crew_and_refresh_its_window(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import Mock

    state = document()
    now = 100_000
    state["_meta"]["members"] = {"eng": {"role": "member", "last_seen": now, "joined_at": now - 100, "handled_rev": 9}}
    stored(monkeypatch, state)
    monkeypatch.setattr(ledger_server, "SECTIONS", {})
    monkeypatch.setattr(ledger_server.core, "now_ms", lambda: now)
    builder = Mock(wraps=summary.meta_part)
    monkeypatch.setattr(summary, "meta_part", builder)
    expected = ledger_server.active_crew(state["_meta"], now)
    assert expected
    assert ledger_server.ledger_section("proof", "meta")["_meta"]["crew"] == expected
    now += ledger_server.CREW_WINDOW_MS + 1
    assert ledger_server.ledger_section("proof", "meta")["_meta"]["crew"] == []
    builder.assert_called_once()


@pytest.mark.feature("ledger-section-reads")
def test_marks_rebuild_when_the_doctor_holds_change_at_one_generation(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import Mock

    stored(monkeypatch, document())
    monkeypatch.setattr(ledger_server, "SECTIONS", {})
    holds = Mock(return_value=("", False))
    monkeypatch.setattr(ledger_server, "doctor_holds", holds)
    builder = Mock(wraps=summary.marks_part)
    monkeypatch.setattr(summary, "marks_part", builder)
    free = ledger_server.ledger_section("proof", "marks")
    assert ledger_server.ledger_section("proof", "marks") == free
    builder.assert_called_once()
    holds.return_value = ("", True)
    held = ledger_server.ledger_section("proof", "marks")
    assert builder.call_count == 2
    assert builder.call_args.args[1] == ("", True)
    assert "tasks/t-open" in held["held"]
    assert held != free


@pytest.mark.feature("ledger-section-reads")
@pytest.mark.parametrize("name", ["meta", "marks", "phase_status", "notes"])
def test_repeated_section_reads_at_one_generation_neither_read_nor_hash(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    from unittest.mock import Mock

    stored(monkeypatch, document())
    monkeypatch.setattr(ledger_server, "SECTIONS", {})
    monkeypatch.setattr(ledger_server, "doctor_holds", lambda slug: ("", False))
    monkeypatch.setattr(ledger_server.core, "now_ms", lambda: 100_000)
    first = ledger_server.ledger_section("proof", name)
    reader = Mock(wraps=ledger_server.repository.read)
    monkeypatch.setattr(ledger_server.repository, "read", reader)
    hashes = Mock(wraps=resources.revision)
    monkeypatch.setattr(resources, "revision", hashes)
    assert [ledger_server.ledger_section("proof", name) for _ in range(3)] == [first] * 3
    assert reader.call_count == 0
    assert hashes.call_count == 0


@pytest.mark.feature("ledger-section-reads")
def test_concurrent_section_reads_at_one_generation_share_one_read_and_build(monkeypatch: pytest.MonkeyPatch) -> None:
    import threading

    readers = 17
    stored(monkeypatch, document())
    monkeypatch.setattr(ledger_server, "SECTIONS", {})
    monkeypatch.setattr(ledger_server, "SUMMARY_BUILDS", {})
    routes.task_list.rows(ledger_server.repository, "proof")
    generation = ledger_server.repository.generation
    arrived: list[str] = []
    everyone = threading.Event()

    def counted(slug: str) -> int:
        found = generation(slug)
        arrived.append(slug)
        if len(arrived) >= readers:
            everyone.set()
        return found

    read = ledger_server.repository.read
    reads: list[tuple[str, ...]] = []

    def counted_read(slug: str, *keys: str) -> dict[str, Any]:
        reads.append(keys)
        return read(slug, *keys)

    revision = resources.revision
    hashes: list[object] = []

    def counted_revision(value: object) -> str:
        hashes.append(value)
        return revision(value)

    original = summary.part
    builds: list[str] = []

    def build(name: str, parts: dict[str, Any], limits: dict[str, Any]) -> Any:
        builds.append(name)
        assert everyone.wait(10)
        return original(name, parts, limits)

    monkeypatch.setattr(ledger_server.repository, "generation", counted)
    monkeypatch.setattr(ledger_server.repository, "read", counted_read)
    monkeypatch.setattr(resources, "revision", counted_revision)
    monkeypatch.setattr(summary, "part", build)
    barrier = threading.Barrier(readers)
    results: list[Any] = []
    failures: list[BaseException] = []

    def reader() -> None:
        try:
            barrier.wait()
            results.append(ledger_server.ledger_section("proof", "phase_status"))
        except Exception as exc:
            failures.append(exc)

    threads = [threading.Thread(target=reader) for _ in range(readers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert not failures, failures[0]
    assert len(results) == readers and all(result == results[0] for result in results)
    assert len(reads) == 1
    assert hashes == []
    assert builds == ["phase_status"]


@pytest.mark.feature("ledger-section-reads")
def test_a_blocked_section_build_leaves_another_section_readable(monkeypatch: pytest.MonkeyPatch) -> None:
    class Lock:
        def __init__(self) -> None:
            self.held = False

        def __enter__(self) -> None:
            assert not self.held
            self.held = True

        def __exit__(self, *args: object) -> None:
            self.held = False

    locks: dict[object, Lock] = {}

    def acquire(key: object, default: object) -> Lock:
        return locks.setdefault(key, Lock())

    stored(monkeypatch, {"notes": [{"id": "one"}], "chat": [{"id": "two"}]})
    monkeypatch.setattr(ledger_server, "SECTIONS", {})
    monkeypatch.setattr(ledger_server, "SUMMARY_BUILDS", SimpleNamespace(setdefault=acquire))
    original = summary.part

    def build(name: str, parts: dict[str, Any], limits: dict[str, Any]) -> Any:
        if name == "notes":
            assert ledger_server.ledger_section("proof", "chat") == [{"id": "two"}]
        return original(name, parts, limits)

    monkeypatch.setattr(summary, "part", build)
    assert ledger_server.ledger_section("proof", "notes") == [{"id": "one"}]
