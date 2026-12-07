"""The focus push minutes setting defaults to sixty and keeps zero, to turn the push off, or thirty and above, refusing
one to twenty nine; the focus id list holds the open focused ids first, then the open urgent and ordered ids, once each."""

import json
from types import SimpleNamespace
from typing import Any, cast

import pytest

from scripts.inbox.store import InboxError, InboxStore
from scripts.swarm.focus_push import due, ids, push
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig, SwarmError
from scripts.tick.adapters.inbox import StoreInbox
from scripts.tick.deadline import Deadline
from tests.swarm.test_cli import env as env
from tests.swarm.test_cli import run
from tests.swarm.test_freeze import record, task
from tests.swarm.test_order_check import ORDER, ledger_doc

SLUG = "sw"
MINUTE = 60_000
START = 1_800_000_000_000
REFUSED = "^focus push minutes must be 0 to turn the push off or a whole number of 30 or more$"
KEPT = json.dumps({"at": START, "found": ["t1"], "recipients": ["engineer@two"]})


def configured(value: int) -> SwarmConfig:
    fields: dict[str, Any] = {"focus_push_minutes": value}
    return SwarmConfig(SLUG, "/repo", 0, 0, **fields)


@pytest.mark.feature("swarm-focus-id-push")
def test_the_focus_push_minutes_default_to_sixty_and_load_for_swarms_stored_before_the_setting() -> None:
    import fakeredis

    assert SwarmConfig(SLUG, "/repo", 0, 0).focus_push_minutes == 60
    store = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    store.create(SwarmConfig(SLUG, "/repo", max_eng=2, max_ci=1))
    store.redis.hdel(store.key(SLUG, "config"), "focus_push_minutes")
    assert store.config(SLUG).focus_push_minutes == 60


@pytest.mark.feature("swarm-focus-id-push")
@pytest.mark.parametrize("kept", [0, 30, 90])
def test_zero_or_thirty_and_above_is_kept(kept: int) -> None:
    assert configured(kept).focus_push_minutes == kept


@pytest.mark.feature("swarm-focus-id-push")
@pytest.mark.parametrize("refused", [1, 29, -30])
def test_one_to_twenty_nine_is_refused(refused: int) -> None:
    with pytest.raises(SwarmError, match=REFUSED):
        configured(refused)


@pytest.mark.feature("swarm-focus-id-push")
def test_swarm_set_stores_the_focus_push_minutes_and_refuses_one_to_twenty_nine(
    env: tuple[Any, ...], capsys: pytest.CaptureFixture[str]
) -> None:
    saved = env[0]
    run(SLUG, "create", "--repo", "/repo")
    capsys.readouterr()
    assert run(SLUG, "set", "focus-push-minutes=30") == 0
    assert json.loads(capsys.readouterr().out)["swarm"] == SLUG
    assert saved.config(SLUG).focus_push_minutes == 30
    assert run(SLUG, "set", "focus-push-minutes=0") == 0
    assert saved.config(SLUG).focus_push_minutes == 0
    for refused in ("1", "29"):
        assert run(SLUG, "set", f"focus-push-minutes={refused}") == 1
        assert saved.config(SLUG).focus_push_minutes == 0


@pytest.mark.feature("swarm-focus-id-push")
def test_swarm_set_of_a_nonzero_period_or_another_key_keeps_the_kept_push(env: tuple[Any, ...]) -> None:
    saved = env[0]
    run(SLUG, "create", "--repo", "/repo")
    saved.redis.set(saved.key(SLUG, "focus-push-pending"), KEPT)
    assert run(SLUG, "set", "focus-push-minutes=30") == 0
    assert run(SLUG, "set", "max-eng-agents=3") == 0
    assert run(SLUG, "set", "focus-push-minutes=1") == 1
    assert saved.redis.get(saved.key(SLUG, "focus-push-pending")) == KEPT


@pytest.mark.feature("swarm-focus-id-push")
def test_swarm_set_of_zero_drops_the_kept_push_at_once(env: tuple[Any, ...]) -> None:
    saved = env[0]
    run(SLUG, "create", "--repo", "/repo")
    saved.redis.set(saved.key(SLUG, "focus-push-pending"), KEPT)
    saved.redis.set(saved.key(SLUG, "focus-push-pending-off"), "1")
    assert run(SLUG, "set", "focus-push-minutes=0") == 0
    assert saved.redis.get(saved.key(SLUG, "focus-push-pending")) is None
    assert saved.redis.get(saved.key(SLUG, "focus-push-pending-off")) is None


@pytest.mark.feature("swarm-focus-id-push")
def test_each_swarm_set_of_zero_moves_the_focus_push_off_mark(env: tuple[Any, ...]) -> None:
    saved = env[0]
    run(SLUG, "create", "--repo", "/repo")
    assert run(SLUG, "set", "focus-push-minutes=30") == 0
    assert saved.redis.get(saved.key(SLUG, "focus-push-off")) is None
    assert run(SLUG, "set", "focus-push-minutes=0") == 0
    assert run(SLUG, "set", "focus-push-minutes=60") == 0
    assert run(SLUG, "set", "focus-push-minutes=0") == 0
    assert saved.redis.get(saved.key(SLUG, "focus-push-off")) == "2"


@pytest.mark.feature("swarm-focus-id-push")
def test_a_swarm_set_of_another_key_while_the_push_is_off_leaves_the_off_mark(env: tuple[Any, ...]) -> None:
    saved = env[0]
    run(SLUG, "create", "--repo", "/repo")
    assert run(SLUG, "set", "focus-push-minutes=0") == 0
    assert run(SLUG, "set", "max-eng-agents=3") == 0
    assert saved.redis.get(saved.key(SLUG, "focus-push-off")) == "1"


@pytest.mark.feature("swarm-focus-id-push")
def test_focused_ids_come_first_then_urgent_and_ordered_ids_once_each_skipping_finished_work() -> None:
    tasks = [
        task("t1", phase="p2", rank="urgent"),
        task("t2", phase="p2"),
        task("t3", phase="p2", rank="urgent"),
        task("t4"),
        task("t5", phase="p2", rank="urgent", state="done"),
        task("t6", phase="p2", rank="urgent", out_of_scope=True),
        task("t7", phase="p2"),
    ]
    doc = ledger_doc(tasks, record("tasks/t2", "focus"), record("tasks/t1", "focus"), p1=ORDER)
    assert ids(doc) == ["t1", "t2", "t3", "t4"]


@pytest.mark.feature("swarm-focus-id-push")
def test_no_focus_urgent_or_order_gives_no_ids() -> None:
    assert ids(ledger_doc([task("t1"), task("t2", rank="urgent", state="done")])) == []


@pytest.mark.feature("swarm-focus-id-push")
@pytest.mark.parametrize(
    ("last", "minutes", "now", "expected"),
    [
        (None, 60, START, True),
        (None, 1, START, True),
        (None, 0, START, False),
        ("", 30, START, True),
        (str(START), 0, START + 600 * MINUTE, False),
        (str(START), 60, START + 60 * MINUTE - 1, False),
        (str(START), 60, START + 60 * MINUTE, True),
        (str(START), 30, START + 30 * MINUTE, True),
        (str(START), 30, START + 30 * MINUTE - 1, False),
    ],
)
def test_a_push_is_due_once_the_push_is_on_and_a_whole_period_passed_since_the_kept_one(
    last: str | None, minutes: int, now: int, expected: bool
) -> None:
    assert due(last, minutes, now) is expected


@pytest.mark.feature("swarm-focus-id-push")
def test_push_gives_each_live_agent_one_information_only_item_of_the_ids_named_by_its_push_time() -> None:
    import fakeredis

    inbox = InboxStore(fakeredis.FakeRedis(decode_responses=True))
    port = StoreInbox(inbox, "tick@sw")
    agents = [
        AgentRecord("engineer@ended", "eng", "t2", state="ended"),
        AgentRecord("engineer@one", "eng", ""),
        AgentRecord("engineer@gone", "eng", "t3", state="finished"),
        AgentRecord("engineer@two", "eng", ""),
        AgentRecord("engineer@claimed", "eng", "t4"),
        AgentRecord("master@one", "master", ""),
        AgentRecord("master@two", "master", "t5"),
        AgentRecord("master@ended", "master", "", state="ended"),
    ]
    lines = push(port, Deadline.after(5), agents, ["t1", "t2", "t3"], 5)
    heading = "Focused, urgent and operator ordered task ids. A seat holding a claimed task keeps working it."
    recipients = ["engineer@one", "engineer@two", "master@one", "master@two"]
    for name in recipients:
        [item] = inbox.inbox(name)
        assert (item.sender, item.text, item.ref, item.fyi) == (
            "tick@sw",
            f"{heading}\nt1 t2 t3",
            "focus-push:5",
            True,
        )
        assert item.text.splitlines()[1].split() == ["t1", "t2", "t3"]
    for name in ["engineer@ended", "engineer@gone", "engineer@claimed", "master@ended"]:
        assert inbox.inbox(name) == []
    assert lines == [f"pushed the focus ids to {name}" for name in recipients]


@pytest.mark.feature("swarm-focus-id-push")
def test_push_reports_a_refused_agent_and_still_sends_to_the_agents_after_it() -> None:
    sent: list[str] = []

    def send(address: str, body: str, *, deadline: Deadline, ref: str = "", fyi: bool = False) -> object:
        if address == "engineer@one":
            raise InboxError("refused")
        sent.append(address)
        return None

    agents = [AgentRecord("engineer@one", "eng", "t1"), AgentRecord("engineer@two", "eng", "t2")]
    lines = push(cast(Any, SimpleNamespace(send=send)), Deadline.after(5), agents, ["t1"], 5)
    assert sent == ["engineer@two"]
    assert lines == ["could not push the focus ids to engineer@one: refused", "pushed the focus ids to engineer@two"]
