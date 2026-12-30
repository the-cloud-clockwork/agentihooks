"""Ledgers with sync alerts past their hour, and the proof that a narrow expiry stores what the whole write stores."""

from collections.abc import Callable
from typing import Any

from tests.swarm_ledger.narrow_write_cases import HOUR_MS, expired, rows_of, sync_alert, twins

QUIET = "No repeat refusal for one hour."


def numbered(at: int, number: int, **extra: Any) -> dict[str, Any]:
    alert: dict[str, Any] = sync_alert("tasks/t3", at)
    return {**alert, "id": f"al-0-{number}", "text": f"refusal {number}", **extra}


def beside_live_ones(document: dict[str, Any]) -> None:
    at: int = document["_meta"]["updated_at"]
    document["alerts"] += [
        numbered(at - HOUR_MS + 1000, 0),
        numbered(at, 1),
        numbered(at - 2 * HOUR_MS, 2, source="size", target="master"),
        numbered(at - HOUR_MS + 1000, 3, state="claimed", claimed_by="boss", claimed_at=at),
    ]


def past_the_cap(document: dict[str, Any]) -> None:
    at: int = document["_meta"]["updated_at"]
    closed = {"state": "done", "closed_by": "swarm", "closed_at": at, "outcome": "settled"}
    document["alerts"] += [numbered(at, number, **closed) for number in range(200)]
    document["alerts"].append(numbered(at - HOUR_MS + 1000, 200))


def without_a_writer(document: dict[str, Any]) -> None:
    alert = numbered(document["_meta"]["updated_at"] - HOUR_MS + 1000, 0)
    del alert["writer"], alert["last_refused_at"]
    document["alerts"].append(alert)


CASES: dict[str, tuple[Callable[[dict[str, Any]], None], list[str]]] = {
    "one old alert": (expired, ["done"]),
    "beside live ones": (beside_live_ones, ["done", "open", "open", "done"]),
    "past the cap": (past_the_cap, ["done"] * 200),
    "without a writer": (without_a_writer, ["done"]),
}


def assert_same_expiry(make: Callable[[str], Any], case: str, monkeypatch: Any) -> None:
    prepare, states = CASES[case]
    whole, narrow, left, right, clock = twins(make, prepare, monkeypatch)
    clock.tick()
    whole.apply_ops(left)
    assert narrow.expire_alerts(right) is True
    assert rows_of(narrow, right) == rows_of(whole, left)
    stored = narrow.get_document(right)
    assert stored == make("narrow").get_document(right) == whole.get_document(left)
    assert [alert["state"] for alert in stored["alerts"]] == states
