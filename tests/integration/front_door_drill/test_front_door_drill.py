"""The front door drill tells from the home machine's own notes whether two front doors could act at once, and
sends its status mail only once another reader's review approved it."""

import json
import time
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm import progress_email
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from tests.integration.front_door_drill.drill import both_at_once
from tests.integration.front_door_drill.machine import Session
from tests.store_double import StoreDouble

pytestmark = pytest.mark.unit

OPENED, CLOSED, AFTER = 200, 900, 1000


def record(state: str) -> dict[str, Any]:
    ends: dict[str, Any] = {"before": {"epoch": 4}, "after": {"at": AFTER}, "scenario": state}
    if state == "failover":
        starts = [{"seated_at": OPENED, "hive": "spare"}, {"seated_at": CLOSED, "hive": "root"}]
        return {**ends, "launches": starts, "history": []}
    lines = [(3, 10, "root"), (5, OPENED, "spare"), (7, CLOSED, "root")]
    return {**ends, "launches": [], "history": [{"epoch": epoch, "at": at, "hive": on} for epoch, at, on in lines]}


def may(name: str, at: int, answer: bool) -> dict[str, Any]:
    return {"kind": "may act", "name": name, "at": at, "may": answer}


@pytest.mark.feature("stand-in-evidence")
@pytest.mark.parametrize("state", ["stand-in", "failover"])
def test_a_home_machine_that_stopped_its_front_door_in_time_shows_nothing(state: str) -> None:
    rows = [may("old", 5, True), {"kind": "sent", "name": "old", "at": 50}, may("old", OPENED, False)]
    rows += [{"kind": "launched", "name": "next", "at": 880}, may("next", 890, False), may("next", CLOSED, True)]
    assert both_at_once(record(state), rows) == []


@pytest.mark.feature("stand-in-evidence")
@pytest.mark.parametrize("state", ["stand-in", "failover"])
def test_a_home_front_door_that_might_act_beside_the_other_one_is_named(state: str) -> None:
    late = [may("old", 5, True), may("old", OPENED + 1, False)]
    assert both_at_once(record(state), late) == [f"old might act 5 to {OPENED + 1}"]
    early = [may("next", CLOSED - 1, True)]
    assert both_at_once(record(state), early) == [f"next might act {CLOSED - 1} to {AFTER}"]
    again = [may("old", 5, True), may("old", 100, False), may("old", 500, True)]
    assert both_at_once(record(state), [*again, {"kind": "left", "name": "old", "at": 510}]) == [
        "old might act 500 to 510"
    ]


@pytest.fixture
def mail_due(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> RedisStore:
    """The store of a drill whose status mail is due, read from the session of its slave."""
    store = RedisStore(StoreDouble())
    store.create(SwarmConfig("sw", "/drill/repo", 2, 1))
    name = store.next_name("sw", "slave")
    store.put_agent("sw", AgentRecord(name, "slave", "slave", pane_id="p", seat="slave@sw", state="working"))
    named = {"AGENTIHOOKS_SWARM": "sw", "AGENTIHOOKS_SWARM_LANE": "slave", "AGENTIHOOKS_AGENT_NAME": name}
    played = {"AGENTIHOOKS_SEAT": "slave@sw", "SWARM_HIVE_ID": "root", "DRILL_REPO": "/drill/repo"}
    here = {"HOME": str(tmp_path), "FRONT_DOOR_DRILL": str(tmp_path), "AGENTIHOOKS_BUS_URL": "nats://127.0.0.1:1"}
    for key, value in {**named, **played, **here}.items():
        monkeypatch.setenv(key, value)
    given: dict[str, Any] = {"enabled": True, "cadence_hours": 4, "recipient": "nobody@drill.invalid"}
    due = time.time() - 1
    progress_email.change(store, "repo", tmp_path, lambda kept: progress_email.settings(kept, given, due))
    return store


@pytest.mark.feature("progress-email-review-gate")
def test_the_drill_mail_is_approved_by_another_reader_then_sent_once(mail_due: RedisStore, tmp_path: Path) -> None:
    session = Session()
    session.status_mail(mail_due)
    session.status_mail(mail_due)
    lines = [json.loads(line) for line in (tmp_path / "outbox.jsonl").read_text().splitlines()]
    assert [(line["to"], line["by"]) for line in lines] == [("nobody@drill.invalid", session.name)]
    kept = progress_email.read(mail_due, "repo", tmp_path)
    assert kept is not None
    review, sender = kept["history"]["review"], progress_email.sent_by(kept)
    assert review["author"] == session.name
    assert review["reviewer"] not in ("", session.name)
    assert sender is not None
    assert (sender["seat"], sender["agent"]) == ("slave@sw", session.name)
    assert "pending" not in kept["history"]


@pytest.mark.feature("progress-email-review-gate")
def test_a_drill_mail_with_no_review_never_reaches_the_outbox(
    mail_due: RedisStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(progress_email, "review_save", lambda *_: None)
    with pytest.raises(ValueError, match="no independent fact review"):
        Session().status_mail(mail_due)
    assert not (tmp_path / "outbox.jsonl").exists()
    kept = progress_email.read(mail_due, "repo", tmp_path)
    assert kept is not None
    assert progress_email.sent_at(kept) is None
