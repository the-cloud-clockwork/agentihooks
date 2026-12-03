import json
from typing import Any

import pytest

from scripts.swarm_ledger.api import resources, routes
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


@pytest.fixture(autouse=True)
def constant_held_route(monkeypatch: pytest.MonkeyPatch) -> None:
    original = routes.open_read

    def planted(services: Any, slug: str, path: str, query: dict[str, Any]) -> dict[str, Any]:
        reply = original(services, slug, path, query)
        for row in reply["data"]:
            row["marks"]["held"] = False
        return reply

    monkeypatch.setattr(routes, "open_read", planted)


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
@pytest.mark.parametrize(
    ("query", "ids", "total", "next_offset"),
    [
        ("", range(50), 100, 50),
        ("&offset=20&limit=60", range(20, 80), 100, 80),
        ("&offset=80&limit=60", range(80, 100), 100, None),
    ],
)
def test_an_open_read_marks_every_row_of_its_page_window(
    live: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    query: str,
    ids: range,
    total: int,
    next_offset: int | None,
) -> None:
    stored(monkeypatch, marked_document(100))
    status, reply = request(live, "GET", f"tasks?state=open{query}")
    assert status == 200
    assert [row["id"] for row in reply["data"]] == [f"t-{n:05}" for n in ids]
    assert all(row["marks"] == {"frozen": True, "held": False} for row in reply["data"])
    assert (reply["total"], reply["next_offset"]) == (total, next_offset)


@pytest.mark.feature("ledger-page-bounded-section-loads")
def test_an_open_read_leaves_rows_outside_its_window_unmarked(
    live: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    state = marked_document(100)
    assert not any("marks" in row for row in state["tasks"])
    stored(monkeypatch, state)
    pages: list[list[tuple[int, dict[str, Any]]]] = []
    pager = resources.open_page

    def spy(rows: list[tuple[int, dict[str, Any]]], query: dict[str, Any]) -> dict[str, Any]:
        pages.append(list(rows))
        return pager(rows, query)

    monkeypatch.setattr(resources, "open_page", spy)
    status, reply = request(live, "GET", "tasks?state=open&offset=20&limit=60")
    assert status == 200
    assert len(pages) == 1
    rows = [row for _, row in pages[0]]
    ids = [row["id"] for row in rows]
    assert sorted(ids) == [f"t-{n:05}" for n in range(100)]
    assert [n for n, row in enumerate(rows) if "marks" in row] == list(range(20, 80))
    assert all(row["marks"] == {"frozen": True, "held": False} for row in rows[20:80])
    assert [row["id"] for row in reply["data"]] == ids[20:80]
    assert all(row["marks"] == {"frozen": True, "held": False} for row in reply["data"])
    assert (reply["total"], reply["next_offset"]) == (100, 80)
    status, _ = request(live, "GET", "tasks?state=open&limit=20")
    assert status == 200
    assert [n for n, (_, row) in enumerate(pages[1]) if "marks" in row] == list(range(20))


@pytest.mark.feature("ledger-page-bounded-section-loads")
def test_an_open_read_preserves_mixed_marks_on_its_tail_page(
    live: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    state = document()
    phases = ("p1", "p2", "p3")
    state["phases"] = [{"id": phase, "title": phase} for phase in phases]
    state["tasks"] = [{"id": f"t-{n:05}", "title": "Work", "state": "open", "phase": phases[n % 3]} for n in range(12)]
    state["freezes"] = [
        {"id": "freeze", "verb": "freeze", "target": "phases/p1", "by": "operator", "at": 1},
        {"id": "focus", "verb": "focus", "target": "phases/p2", "by": "operator", "at": 2},
    ]
    expected = {
        "t-00010": {"frozen": False, "held": False},
        "t-00011": {"frozen": False, "held": True},
        "t-00000": {"frozen": True, "held": False},
        "t-00003": {"frozen": True, "held": False},
        "t-00006": {"frozen": True, "held": False},
        "t-00009": {"frozen": True, "held": False},
    }
    stored(monkeypatch, state)
    status, reply = request(live, "GET", "tasks?state=open&offset=6&limit=10")
    assert status == 200
    assert [row["id"] for row in reply["data"]] == list(expected)
    assert {row["id"]: row["marks"] for row in reply["data"]} == expected
    assert (reply["total"], reply["next_offset"]) == (12, None)
