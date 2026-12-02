import json
from typing import Any

import pytest

from scripts.swarm_ledger.api import resources
from tests.swarm_ledger.test_api_v1 import authority_live, live, request, stored
from tests.swarm_ledger.test_summary_read import document

__all__ = ["authority_live", "live"]


def marked_document(count: int) -> dict[str, Any]:
    state = document()
    state["tasks"] = [
        {"id": f"t-{n:05}", "title": "Work", "state": "open", "lane": "eng", "phase": "p1"} for n in range(count)
    ]
    state["freezes"] = [{"id": "freeze", "verb": "freeze", "target": "lane:eng", "by": "operator", "at": 1}]
    return state


@pytest.mark.feature("ledger-page-row-marks")
def test_frozen_and_held_marks_preserve_effective_ancestor_state(
    live: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    state = document()
    state["phases"] = [{"id": name, "title": name} for name in ("p1", "p2", "p3")]
    state["tasks"] = [
        {"id": "cold", "title": "Frozen", "state": "open", "phase": "p1"},
        {"id": "active", "title": "Focused", "state": "open", "phase": "p2"},
        {"id": "waiting", "title": "Held", "state": "open", "phase": "p3"},
    ]
    state["freezes"] = [
        {"id": "freeze", "verb": "freeze", "target": "phases/p1", "by": "operator", "at": 1},
        {"id": "focus", "verb": "focus", "target": "phases/p2", "by": "operator", "at": 2},
    ]
    stored(monkeypatch, state)
    status, reply = request(live, "GET", "sections/marks")
    assert status == 200
    assert "tasks/cold" in reply["data"]["frozen"]
    assert "tasks/waiting" in reply["data"]["held"]
    assert "tasks/active" not in reply["data"]["frozen"] + reply["data"]["held"]


@pytest.mark.feature("ledger-page-row-marks")
def test_fixed_page_marks_bytes_stay_flat_as_open_items_grow(
    live: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    sizes = []
    for count in (200, 4000):
        stored(monkeypatch, marked_document(count))
        status, reply = request(live, "GET", "sections/marks")
        assert status == 200
        sizes.append(len(json.dumps(reply["data"], ensure_ascii=False).encode()))
    assert sizes[0] == sizes[1]


@pytest.mark.feature("ledger-page-row-marks")
def test_open_page_rows_carry_marks_within_the_reply_budget(
    live: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    stored(monkeypatch, marked_document(4000))
    status, reply = request(live, "GET", "tasks?state=open&offset=20&limit=20")
    assert status == 200
    assert reply["total"] == 4000
    assert reply["next_offset"] == 40
    assert [row["id"] for row in reply["data"]] == [f"t-{n:05}" for n in range(20, 40)]
    assert all(row["marks"] == {"frozen": True, "held": False} for row in reply["data"])
    assert resources.reply_size(reply) < resources.MAX_REPLY


@pytest.mark.feature("ledger-page-bounded-section-loads")
@pytest.mark.parametrize(("query", "ids"), [("", range(50)), ("&offset=20&limit=60", range(20, 80))])
def test_an_open_read_marks_every_row_of_its_page_window(
    live: dict[str, Any], monkeypatch: pytest.MonkeyPatch, query: str, ids: range
) -> None:
    stored(monkeypatch, marked_document(100))
    status, reply = request(live, "GET", f"tasks?state=open{query}")
    assert status == 200
    assert [row["id"] for row in reply["data"]] == [f"t-{n:05}" for n in ids]
    assert all(row["marks"] == {"frozen": True, "held": False} for row in reply["data"])
