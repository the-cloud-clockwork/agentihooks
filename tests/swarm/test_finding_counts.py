"""Health findings show as counts per kind; only a rising count raises one item, sent to the slave, with no verdict."""

from typing import Any

import pytest

from scripts.inbox.store import InboxStore
from scripts.swarm import ledger_events, prompt
from scripts.swarm.health import report
from scripts.swarm.store import MASTER, SLAVE, AgentRecord, RedisStore, SwarmConfig

pytestmark = pytest.mark.unit

SLUG = "sw"
LEAD, SIDE = f"master@{SLUG}", f"slave@{SLUG}"
DOC: dict[str, Any] = {"tasks": [], "_meta": {"rev": 1, "events": []}}


def finding(kind: str, subject: str) -> dict[str, Any]:
    return {"id": f"{kind.replace(' ', '-')}/{subject}", "kind": kind, "subject": subject, "summary": "look"}


@pytest.fixture
def swarm() -> tuple[RedisStore, InboxStore]:
    import fakeredis

    store = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    store.create(SwarmConfig(SLUG, "/repo", 1, 1))
    store.put_agent(SLUG, AgentRecord("sw-master-1", MASTER, MASTER, pane_id="pm", seat=LEAD))
    store.seats.occupy(LEAD, "sw-master-1", at=1)
    return store, InboxStore(store.redis)


def live_slave(store: RedisStore) -> None:
    store.put_agent(SLUG, AgentRecord("sw-slave-1", SLAVE, "", pane_id="ps", seat=SIDE, state="working"))
    store.seats.occupy(SIDE, "sw-slave-1", at=1)


def texts(inbox: InboxStore, address: str) -> list[str]:
    return [item.text for item in inbox.pending_items(address)]


@pytest.mark.feature("health-finding-counts")
def test_status_shows_the_findings_as_counts_per_kind() -> None:
    found = [finding("stale claim", "t1"), finding("ceremony", "a"), finding("stale claim", "t2")]
    assert report.text(found, {}) == "findings  ceremony 1  stale claim 2\n"
    assert report.text([], {}) == ""


@pytest.mark.feature("health-finding-counts")
def test_a_rising_count_raises_one_item_per_kind_at_the_live_slave_and_asks_no_verdict(swarm: Any) -> None:
    store, inbox = swarm
    live_slave(store)
    shown = [finding("stale claim", "t1"), finding("stale claim", "t2"), finding("ceremony", "a")]
    ledger_events.findings_pass(inbox, store, SLUG, shown, DOC)
    sent = texts(inbox, SIDE)
    assert len(sent) == 2
    assert any("stale claim rose from 0 to 2" in text for text in sent)
    assert not any("verdict" in text for text in sent)
    assert texts(inbox, LEAD) == []


@pytest.mark.feature("health-finding-counts")
def test_a_steady_or_falling_count_raises_nothing_and_a_new_rise_raises_one(swarm: Any) -> None:
    store, inbox = swarm
    two = [finding("stale claim", "t1"), finding("stale claim", "t2")]
    ledger_events.findings_pass(inbox, store, SLUG, two, DOC)
    assert ledger_events.findings_pass(inbox, store, SLUG, two, DOC) == []
    assert ledger_events.findings_pass(inbox, store, SLUG, two[:1], DOC) == []
    assert len(ledger_events.findings_pass(inbox, store, SLUG, two, DOC)) == 1
    assert [text.partition(":")[2].strip()[:28] for text in texts(inbox, LEAD)][-1] == "stale claim rose from 1 to 2"


@pytest.mark.feature("health-finding-counts")
def test_the_master_prompt_asks_for_no_finding_verdict() -> None:
    built = prompt.build_master("sw", "/repo", "master@a1b2c3-0001", {"id": "master", "handoff": ""})
    assert "Give every new health finding a verdict" not in built


@pytest.mark.feature("health-finding-counts")
def test_no_seat_cron_asks_for_a_verdict() -> None:
    from scripts.swarm import seat_crons

    assert [cron.expression for cron in seat_crons.CRONS if "verdict" in cron.prompt] == []


@pytest.mark.feature("health-finding-counts")
def test_a_rise_whose_item_failed_to_send_is_raised_again_on_the_next_pass(swarm: Any) -> None:
    store, inbox = swarm
    shown = [finding("stale claim", "t1")]
    real = inbox.send

    def failing(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("inbox down")

    inbox.send = failing
    with pytest.raises(RuntimeError):
        ledger_events.findings_pass(inbox, store, SLUG, shown, DOC)
    inbox.send = real
    assert len(ledger_events.findings_pass(inbox, store, SLUG, shown, DOC)) == 1
