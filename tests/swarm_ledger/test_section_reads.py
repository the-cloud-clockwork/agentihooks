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
