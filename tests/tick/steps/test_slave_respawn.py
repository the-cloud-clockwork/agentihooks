"""The slave-seats step relaunches a down slave first, backs off per seat, alerts once and closes the alert."""

import json
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from scripts.inbox.store import InboxStore
from scripts.swarm import prompt
from scripts.swarm.runtime import HerdrRuntime
from scripts.swarm.store import SLAVE, AgentRecord, RedisStore, SwarmConfig, SwarmError
from scripts.swarm.tick import Placed
from scripts.swarm_v2 import slave_seats
from scripts.tick import registry

pytestmark = pytest.mark.unit

SLUG = "sw"
FRONT = f"master@{SLUG}"
SLAVE_FRONT = f"slave@{SLUG}"
MINUTE_MS = 60_000
START_MS = 1_000_000


class Ledger:
    """A ledger client that records the alerts the step raises and closes."""

    def __init__(self) -> None:
        self.raised: list[tuple[str, str, str, str | None]] = []
        self.closed: list[tuple[str, str, str]] = []

    def raise_alert(self, slug: str, source: str, text: str, item: str | None = None) -> None:
        self.raised.append((slug, source, text, item))

    def close_item_alerts(self, slug: str, item: str, outcome: str) -> None:
        self.closed.append((slug, item, outcome))


class Runtime:
    """A runtime with a full session slot pool whose spawns fail or succeed in the given order."""

    def __init__(self, outcomes: list[str]) -> None:
        self.outcomes = outcomes
        self.live = {"sw-master-1"}
        self.spawned: list[str] = []
        self.tasks: list[dict[str, Any]] = []

    def live_names(self) -> set[str]:
        return set(self.live)

    def has_capacity(self, config: SwarmConfig) -> bool:
        return False

    def spawn(self, config: SwarmConfig, lane: str, name: str, task: dict[str, Any]) -> Placed:
        self.spawned.append(name)
        self.tasks.append(task)
        if self.outcomes.pop(0) == "fail":
            raise RuntimeError("no room on the host")
        self.live.add(name)
        return Placed("local:pane", "claude", account="acc-1", model="opus", effort="high")

    def retire(self, agent: AgentRecord, homes: Any = ()) -> bool:
        return True


class RefusedRuntime(Runtime):
    def __init__(self, refusal: str) -> None:
        super().__init__(["ok"])
        self.refusal = refusal
        self.refusals = 0

    def placement_refusal(self, lane: str, task: dict[str, Any]) -> str:
        self.refusals += 1
        return self.refusal


@pytest.fixture
def swarm(monkeypatch: pytest.MonkeyPatch) -> RedisStore:
    import fakeredis

    from scripts.swarm import seat_crons

    store = RedisStore(fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True))
    store.create(SwarmConfig(SLUG, "/repo", max_eng=1, max_ci=1))
    store.put_agent(
        SLUG,
        AgentRecord(
            "sw-master-1",
            "master",
            "master",
            seat=FRONT,
            harness="claude",
            model="opus",
            account="acc-1",
            effort="high",
            state="working",
        ),
    )
    store.seats.occupy(FRONT, "sw-master-1", at=1)
    monkeypatch.setattr(seat_crons, "on_slave_placed", lambda *args: None)
    monkeypatch.setattr(seat_crons, "on_slave_retired", lambda *args: None)
    return store


def _pass(swarm: RedisStore, runtime: Runtime, ledger: Ledger, now_ms: int) -> list[str]:
    return slave_seats.run(SLUG, swarm.config(SLUG), swarm, runtime, {}, now_ms, ledger)


def _record(swarm: RedisStore) -> dict[str, Any]:
    found = swarm.redis.hget(swarm.key(SLUG, slave_seats.RESPAWN), SLAVE_FRONT)
    return json.loads(found) if found else {}


def _slaves(swarm: RedisStore) -> list[AgentRecord]:
    return [agent for agent in swarm.agents(SLUG) if agent.lane == SLAVE]


@pytest.mark.feature("slave-respawn-backoff")
def test_a_failed_launch_records_one_failure_and_the_next_attempt_a_minute_out(swarm: RedisStore) -> None:
    runtime = Runtime(["fail"])
    actions = _pass(swarm, runtime, Ledger(), START_MS)
    assert len(runtime.spawned) == 1
    assert any("no room on the host" in line for line in actions)
    record = _record(swarm)
    assert (record["failures"], record["next_ms"]) == (1, START_MS + MINUTE_MS)
    assert "no room on the host" in record["error"]
    assert _slaves(swarm) == []


@pytest.mark.feature("slave-respawn-backoff")
def test_a_pass_inside_the_window_skips_the_seat_without_spawning(swarm: RedisStore) -> None:
    runtime = Runtime(["fail", "ok"])
    _pass(swarm, runtime, Ledger(), START_MS)
    actions = _pass(swarm, runtime, Ledger(), START_MS + MINUTE_MS - 1)
    assert len(runtime.spawned) == 1
    assert actions == [
        f"slave seat {SLAVE_FRONT} waits for its relaunch until 1970-01-01 00:17:40 UTC after 1 failed launches"
    ]


@pytest.mark.feature("slave-respawn-backoff")
def test_the_window_grows_one_two_four_eight_then_stays_at_fifteen_minutes(swarm: RedisStore) -> None:
    runtime = Runtime(["fail"] * 6)
    now, windows = START_MS, []
    for _ in range(6):
        _pass(swarm, runtime, Ledger(), now)
        record = _record(swarm)
        windows.append((record["next_ms"] - now) // MINUTE_MS)
        now = record["next_ms"]
    assert windows == [1, 2, 4, 8, 15, 15]
    assert _record(swarm)["failures"] == 6
    assert [slave_seats.backoff_ms(n) // MINUTE_MS for n in range(1, 8)] == [1, 2, 4, 8, 15, 15, 15]


@pytest.mark.feature("slave-respawn-backoff")
def test_a_slave_that_fails_twice_is_placed_on_the_third_attempt_and_its_record_cleared(swarm: RedisStore) -> None:
    runtime, ledger = Runtime(["fail", "fail", "ok"]), Ledger()
    _pass(swarm, runtime, ledger, START_MS)
    _pass(swarm, runtime, ledger, START_MS + MINUTE_MS)
    actions = _pass(swarm, runtime, ledger, START_MS + 3 * MINUTE_MS)
    [slave] = _slaves(swarm)
    assert len(runtime.spawned) == 3
    assert actions[-1] == slave_seats.SPAWNED.format(name=slave.name, seat=SLAVE_FRONT)
    assert _record(swarm)["failures"] == 2
    _pass(swarm, runtime, ledger, START_MS + 4 * MINUTE_MS)
    assert _record(swarm) == {}
    assert ledger.raised == [] and ledger.closed == []


@pytest.mark.feature("slave-respawn-alert")
def test_three_failures_raise_one_alert_and_one_master_item_and_a_fourth_raises_nothing(swarm: RedisStore) -> None:
    runtime, ledger = Runtime(["fail"] * 4), Ledger()
    now = START_MS
    for _ in range(2):
        _pass(swarm, runtime, ledger, now)
        now = _record(swarm)["next_ms"]
    assert ledger.raised == []
    actions = _pass(swarm, runtime, ledger, now)
    [(slug, source, text, item)] = ledger.raised
    assert (slug, source, item) == (SLUG, slave_seats.ALERT_SOURCE, SLAVE_FRONT)
    assert "sw-master-1" in text and SLAVE_FRONT in text and "no room on the host" in text
    assert "failed to launch 3 times in a row" in text
    assert slave_seats.ALERTED.format(seat=SLAVE_FRONT, master=FRONT) in actions
    [message] = InboxStore(swarm.redis).inbox(FRONT)
    assert SLAVE_FRONT in message.text and "first priority" in message.text
    _pass(swarm, runtime, ledger, now + MINUTE_MS)
    _pass(swarm, runtime, ledger, _record(swarm)["next_ms"])
    assert len(ledger.raised) == 1
    assert len(InboxStore(swarm.redis).inbox(FRONT)) == 1
    assert _record(swarm)["failures"] == 4


@pytest.mark.feature("slave-respawn-alert")
def test_a_live_slave_closes_the_alert_and_the_master_item_and_clears_the_record(swarm: RedisStore) -> None:
    runtime, ledger = Runtime(["fail", "fail", "fail", "ok"]), Ledger()
    now = START_MS
    for _ in range(4):
        _pass(swarm, runtime, ledger, now)
        now = _record(swarm)["next_ms"] if _record(swarm) else now
    assert len(_slaves(swarm)) == 1 and len(ledger.raised) == 1 and ledger.closed == []
    actions = _pass(swarm, runtime, ledger, now + MINUTE_MS)
    assert ledger.closed and ledger.closed[0][:2] == (SLUG, SLAVE_FRONT)
    assert slave_seats.RECOVERED.format(seat=SLAVE_FRONT, outcome=slave_seats.LIVE_AGAIN) in actions
    assert _record(swarm) == {}
    [message] = InboxStore(swarm.redis).inbox(FRONT)
    assert message.state != "pending"
    _pass(swarm, runtime, ledger, now + 2 * MINUTE_MS)
    assert len(ledger.closed) == 1


@pytest.mark.feature("slave-respawn-alert")
def test_placement_refusals_back_off_alert_once_and_settle_on_recovery(swarm: RedisStore) -> None:
    runtime, ledger = RefusedRuntime("no live hive takes slave"), Ledger()
    now = START_MS
    for failures, minutes in enumerate((1, 2, 4), 1):
        actions = _pass(swarm, runtime, ledger, now)
        assert runtime.refusal in actions
        record = _record(swarm)
        assert record["failures"] == failures
        assert record["since_ms"] == START_MS
        assert record["next_ms"] == now + minutes * MINUTE_MS
        assert record["error"] == runtime.refusal
        assert runtime.spawned == []
        assert len(ledger.raised) == (1 if failures == 3 else 0)
        assert len(InboxStore(swarm.redis).inbox(FRONT)) == (1 if failures == 3 else 0)
        _pass(swarm, runtime, ledger, record["next_ms"] - 1)
        assert runtime.refusals == failures
        assert _record(swarm) == record
        now = record["next_ms"]
    [(slug, source, text, item)] = ledger.raised
    assert (slug, source, item) == (SLUG, slave_seats.ALERT_SOURCE, SLAVE_FRONT)
    assert runtime.refusal in text and "failed to launch 3 times in a row" in text
    inbox = InboxStore(swarm.redis)
    [message] = inbox.inbox(FRONT)
    assert message.state == "pending" and "first priority" in message.text
    runtime.refusal = ""
    _pass(swarm, runtime, ledger, now)
    assert len(_slaves(swarm)) == 1
    _pass(swarm, runtime, ledger, now + 1)
    assert _record(swarm) == {}
    assert len(ledger.closed) == 1 and ledger.closed[0][:2] == (SLUG, SLAVE_FRONT)
    [settled] = inbox.inbox(FRONT)
    assert settled.id == message.id and settled.state == "done"
    _pass(swarm, runtime, ledger, now + 2)
    assert len(ledger.raised) == len(ledger.closed) == len(inbox.inbox(FRONT)) == 1


@pytest.mark.feature("slave-respawn-alert")
@pytest.mark.parametrize("refusal", ["no hive for slave has room: full", "no listed master hive is live: root"])
def test_placement_room_waits_keep_no_respawn_record(swarm: RedisStore, refusal: str) -> None:
    runtime, ledger = RefusedRuntime(refusal), Ledger()
    for now in (START_MS, START_MS + 1):
        assert refusal in _pass(swarm, runtime, ledger, now)
        assert _record(swarm) == {}
    assert runtime.refusals == 2 and runtime.spawned == []
    assert ledger.raised == [] and InboxStore(swarm.redis).inbox(FRONT) == []


@pytest.mark.feature("slave-placed-first")
def test_a_full_session_slot_pool_never_refuses_a_slave_relaunch(swarm: RedisStore) -> None:
    runtime = Runtime(["ok"])
    actions = _pass(swarm, runtime, Ledger(), START_MS)
    [slave] = _slaves(swarm)
    assert actions == [slave_seats.SPAWNED.format(name=slave.name, seat=SLAVE_FRONT)]


@pytest.mark.feature("slave-placed-first")
def test_slave_seats_runs_ahead_of_every_placing_step_that_needs_drained_resume() -> None:
    ordered = registry.ordered(registry.steps())
    names = [step.name for step in ordered]
    placing = [step.name for step in ordered if getattr(step, "placing", False) and "drained resume" in step.needs]
    assert placing[0] == "slave-seats"
    later = {"master down", "tick master", "master scale", "dispatch seat", "expert seats", "settle"}
    assert later <= set(placing[1:]) | {"settle"}
    assert all(names.index(name) > names.index("slave-seats") for name in later)


@pytest.mark.feature("slave-placed-first")
def test_the_record_place_prepares_builds_a_real_slave_prompt_and_launch_arguments(
    swarm: RedisStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hive import daemon

    runtime = Runtime(["ok"])
    _pass(swarm, runtime, Ledger(), START_MS)
    [task], [name] = runtime.tasks, runtime.spawned
    config = swarm.config(SLUG)
    text = prompt.build(SLUG, config.repo, SLAVE, name, task)
    assert text == prompt.build_slave(SLUG, config.repo, name, task)
    assert task["title"] in text and "sw-master-1" in text and FRONT in text
    monkeypatch.setattr(daemon, "local_checkout", lambda repo: repo)
    argv = HerdrRuntime(home=tmp_path)._argv(config, name, "claude", text, f"{name}.md", "slave")
    prompt_file = Path(argv[argv.index("--prompt-file") + 1])
    assert prompt_file.read_text(encoding="utf-8") == text
    assert argv[argv.index("--profile") + 1] == "slave"


class FlakyLedger(Ledger):
    """A ledger whose first raises and first closes refuse with a ledger error."""

    def __init__(self, raise_refusals: int = 0, close_refusals: int = 0) -> None:
        super().__init__()
        self.raise_refusals, self.close_refusals = raise_refusals, close_refusals

    def raise_alert(self, slug: str, source: str, text: str, item: str | None = None) -> None:
        if self.raise_refusals:
            self.raise_refusals -= 1
            raise SwarmError("ledger unreachable")
        super().raise_alert(slug, source, text, item)

    def close_item_alerts(self, slug: str, item: str, outcome: str) -> None:
        if self.close_refusals:
            self.close_refusals -= 1
            raise OSError("ledger reset")
        super().close_item_alerts(slug, item, outcome)


def _fail_until_alerted(
    swarm: RedisStore, runtime: Runtime, ledger: Ledger, failures: int = 3
) -> tuple[int, list[str]]:
    now, actions = START_MS, []
    for _ in range(failures):
        actions = _pass(swarm, runtime, ledger, now)
        now = _record(swarm)["next_ms"]
    return now, actions


@pytest.mark.feature("slave-respawn-alert")
def test_a_refused_alert_is_retried_at_the_next_failed_launch_until_the_ledger_takes_it(swarm: RedisStore) -> None:
    runtime, ledger = Runtime(["fail"] * 5), FlakyLedger(raise_refusals=1)
    now, actions = _fail_until_alerted(swarm, runtime, ledger)
    assert ledger.raised == []
    assert slave_seats.NO_ALERT.format(seat=SLAVE_FRONT, error="ledger unreachable") in actions
    assert slave_seats.ALERTED.format(seat=SLAVE_FRONT, master=FRONT) not in actions
    assert _record(swarm)[slave_seats.RAISED] is False
    assert len(InboxStore(swarm.redis).inbox(FRONT)) == 1
    _pass(swarm, runtime, ledger, now)
    assert [(source, item) for _, source, _, item in ledger.raised] == [(slave_seats.ALERT_SOURCE, SLAVE_FRONT)]
    _pass(swarm, runtime, ledger, _record(swarm)["next_ms"])
    assert len(ledger.raised) == 1
    assert len(InboxStore(swarm.redis).inbox(FRONT)) == 1


@pytest.mark.feature("slave-respawn-alert")
def test_with_no_ledger_client_the_alert_stays_unraised_until_a_ledger_takes_it(swarm: RedisStore) -> None:
    runtime, ledger = Runtime(["fail"] * 4), Ledger()
    now, actions = START_MS, list[str]()
    for _ in range(3):
        actions = slave_seats.run(SLUG, swarm.config(SLUG), swarm, runtime, {}, now, None)
        now = _record(swarm)["next_ms"]
    assert slave_seats.NO_ALERT.format(seat=SLAVE_FRONT, error=slave_seats.NO_LEDGER) in actions
    assert slave_seats.ALERTED.format(seat=SLAVE_FRONT, master=FRONT) not in actions
    assert (_record(swarm)[slave_seats.RAISED], _record(swarm)[slave_seats.TOLD]) == (False, True)
    actions = _pass(swarm, runtime, ledger, now)
    assert [(source, item) for _, source, _, item in ledger.raised] == [(slave_seats.ALERT_SOURCE, SLAVE_FRONT)]
    assert slave_seats.ALERTED.format(seat=SLAVE_FRONT, master=FRONT) in actions
    assert len(InboxStore(swarm.redis).inbox(FRONT)) == 1


@pytest.mark.feature("slave-respawn-backoff")
def test_clock_renders_epoch_milliseconds_as_a_utc_time(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TZ", "JST-9")
    time.tzset()
    try:
        assert slave_seats.clock(1_797_112_742_041) == "2026-12-12 21:59:02 UTC"
    finally:
        monkeypatch.undo()
        time.tzset()


@pytest.mark.feature("slave-respawn-alert")
def test_a_refused_close_keeps_the_record_until_the_ledger_closes_the_alert(swarm: RedisStore) -> None:
    runtime, ledger = Runtime(["fail", "fail", "fail", "ok"]), FlakyLedger(close_refusals=1)
    now, _ = _fail_until_alerted(swarm, runtime, ledger)
    _pass(swarm, runtime, ledger, now)
    actions = _pass(swarm, runtime, ledger, now + MINUTE_MS)
    assert slave_seats.NO_CLOSE.format(seat=SLAVE_FRONT, error="ledger reset") in actions
    assert _record(swarm)[slave_seats.RAISED] is True and _record(swarm)[slave_seats.TOLD] is False
    [message] = InboxStore(swarm.redis).inbox(FRONT)
    assert message.state != "pending"
    actions = _pass(swarm, runtime, ledger, now + 2 * MINUTE_MS)
    assert actions == [slave_seats.RECOVERED.format(seat=SLAVE_FRONT, outcome=slave_seats.LIVE_AGAIN)]
    assert ledger.closed == [(SLUG, SLAVE_FRONT, slave_seats.LIVE_AGAIN)]
    assert _record(swarm) == {}


@pytest.mark.feature("slave-respawn-alert")
def test_a_gone_master_seat_closes_the_alert_and_clears_the_record(swarm: RedisStore) -> None:
    runtime, ledger = Runtime(["fail"] * 3), Ledger()
    _fail_until_alerted(swarm, runtime, ledger)
    master = next(agent for agent in swarm.agents(SLUG) if agent.name == "sw-master-1")
    swarm.put_agent(SLUG, replace(master, state="finished"))
    actions = _pass(swarm, runtime, ledger, START_MS + 60 * MINUTE_MS)
    assert actions == [slave_seats.RECOVERED.format(seat=SLAVE_FRONT, outcome=slave_seats.MASTER_GONE)]
    assert ledger.closed == [(SLUG, SLAVE_FRONT, slave_seats.MASTER_GONE)]
    assert _record(swarm) == {}
    assert len(runtime.spawned) == 3


@pytest.mark.feature("slave-respawn-alert")
def test_without_a_ledger_the_master_is_still_told_once_per_episode(swarm: RedisStore) -> None:
    runtime = Runtime(["fail"] * 4)
    now = START_MS
    for _ in range(4):
        slave_seats.run(SLUG, swarm.config(SLUG), swarm, runtime, {}, now)
        now = _record(swarm)["next_ms"]
    [message] = InboxStore(swarm.redis).inbox(FRONT)
    assert message.id == _record(swarm)["item"] and len(message.id) == 12
    assert (_record(swarm)[slave_seats.RAISED], _record(swarm)[slave_seats.TOLD]) == (False, True)


@pytest.mark.feature("slave-respawn-alert")
def test_a_recovery_without_a_ledger_client_keeps_the_record_until_the_ledger_closes_the_alert(
    swarm: RedisStore,
) -> None:
    runtime, ledger = Runtime(["fail", "fail", "fail", "ok"]), Ledger()
    now, _ = _fail_until_alerted(swarm, runtime, ledger)
    _pass(swarm, runtime, ledger, now)
    actions = slave_seats.run(SLUG, swarm.config(SLUG), swarm, runtime, {}, now + MINUTE_MS, None)
    assert slave_seats.NO_CLOSE.format(seat=SLAVE_FRONT, error=slave_seats.NO_LEDGER) in actions
    assert (_record(swarm)[slave_seats.RAISED], _record(swarm)[slave_seats.TOLD]) == (True, False)
    assert ledger.closed == []
    actions = _pass(swarm, runtime, ledger, now + 2 * MINUTE_MS)
    assert actions == [slave_seats.RECOVERED.format(seat=SLAVE_FRONT, outcome=slave_seats.LIVE_AGAIN)]
    assert ledger.closed == [(SLUG, SLAVE_FRONT, slave_seats.LIVE_AGAIN)]
    assert _record(swarm) == {}


def _seed(swarm: RedisStore, seat: str) -> None:
    record = {"failures": 3, "since_ms": START_MS, "next_ms": START_MS, "error": "x", slave_seats.RAISED: True}
    swarm.redis.hset(swarm.key(SLUG, slave_seats.RESPAWN), seat, json.dumps(record))


@pytest.mark.feature("slave-respawn-alert")
def test_a_refused_item_close_keeps_the_record_until_the_master_item_closes(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.inbox.store import InboxError

    def refuse(*args: Any) -> None:
        raise InboxError("inbox down")

    runtime, ledger = Runtime(["fail", "fail", "fail", "ok"]), Ledger()
    now, _ = _fail_until_alerted(swarm, runtime, ledger)
    _pass(swarm, runtime, ledger, now)
    settle = InboxStore.settle
    monkeypatch.setattr(InboxStore, "settle", refuse)
    actions = _pass(swarm, runtime, ledger, now + MINUTE_MS)
    assert actions == [slave_seats.NO_SETTLE.format(master=FRONT, seat=SLAVE_FRONT, error="inbox down")]
    assert (_record(swarm)[slave_seats.RAISED], _record(swarm)[slave_seats.TOLD]) == (False, True)
    monkeypatch.setattr(InboxStore, "settle", settle)
    actions = _pass(swarm, runtime, ledger, now + 2 * MINUTE_MS)
    assert actions == [slave_seats.RECOVERED.format(seat=SLAVE_FRONT, outcome=slave_seats.LIVE_AGAIN)]
    assert ledger.closed == [(SLUG, SLAVE_FRONT, slave_seats.LIVE_AGAIN)]
    assert _record(swarm) == {}
    [message] = InboxStore(swarm.redis).inbox(FRONT)
    assert message.state != "pending"


@pytest.mark.feature("slave-respawn-alert")
def test_one_pass_reports_every_retired_orphan_and_every_settled_seat(swarm: RedisStore) -> None:
    swarm.put_agent(SLUG, AgentRecord("sw-slave-2", "slave", "slave", seat=f"slave-2@{SLUG}", state="working"))
    _seed(swarm, f"slave-2@{SLUG}")
    _seed(swarm, f"slave-3@{SLUG}")
    runtime, ledger = Runtime(["ok"]), Ledger()
    actions = _pass(swarm, runtime, ledger, START_MS)
    assert actions[:3] == [
        slave_seats.RETIRED.format(name="sw-slave-2", seat=f"slave-2@{SLUG}"),
        slave_seats.RECOVERED.format(seat=f"slave-2@{SLUG}", outcome=slave_seats.MASTER_GONE),
        slave_seats.RECOVERED.format(seat=f"slave-3@{SLUG}", outcome=slave_seats.MASTER_GONE),
    ]
    assert ledger.closed == [
        (SLUG, f"slave-2@{SLUG}", slave_seats.MASTER_GONE),
        (SLUG, f"slave-3@{SLUG}", slave_seats.MASTER_GONE),
    ]
    assert slave_seats.respawn_records(swarm, SLUG) == {}


@pytest.mark.feature("slave-respawn-alert")
def test_a_dead_slave_awaiting_resume_keeps_its_alert_open(swarm: RedisStore) -> None:
    swarm.put_agent(SLUG, AgentRecord("sw-slave-1", "slave", "slave", seat=SLAVE_FRONT, state="working"))
    _seed(swarm, SLAVE_FRONT)
    runtime, ledger = Runtime([]), Ledger()
    assert _pass(swarm, runtime, ledger, START_MS) == []
    assert ledger.closed == [] and runtime.spawned == []
    assert _record(swarm)[slave_seats.RAISED] is True


@pytest.mark.feature("slave-respawn-alert")
def test_tell_returns_empty_once_the_item_already_reached_the_master(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.inbox.store import DuplicateItem, InboxStore

    def duplicate(*args: Any, **kwargs: Any) -> None:
        raise DuplicateItem("dup")

    monkeypatch.setattr(InboxStore, "send", duplicate)
    assert slave_seats._tell(swarm, SLUG, SLAVE_FRONT, "text", "item-1") == ""


@pytest.mark.feature("slave-respawn-alert")
def test_tell_names_the_paired_master_when_the_inbox_refuses(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.inbox.store import InboxError, InboxStore

    def refuse(*args: Any, **kwargs: Any) -> None:
        raise InboxError("inbox down")

    monkeypatch.setattr(InboxStore, "send", refuse)
    result = slave_seats._tell(swarm, SLUG, SLAVE_FRONT, "text", "item-1")
    assert result == slave_seats.NO_ITEM.format(master=FRONT, seat=SLAVE_FRONT, error="inbox down")


@pytest.mark.feature("slave-respawn-alert")
def test_tell_returns_empty_once_the_master_item_is_sent(swarm: RedisStore) -> None:
    assert slave_seats._tell(swarm, SLUG, SLAVE_FRONT, "text", "item-2") == ""
    [message] = InboxStore(swarm.redis).inbox(FRONT)
    assert message.id == "item-2"


@pytest.mark.feature("slave-respawn-alert")
def test_alert_does_nothing_once_both_the_raise_and_the_tell_already_succeeded(swarm: RedisStore) -> None:
    record = {"failures": 3, "since_ms": START_MS, "error": "x", slave_seats.RAISED: True, slave_seats.TOLD: True}
    swarm.redis.hset(swarm.key(SLUG, slave_seats.RESPAWN), SLAVE_FRONT, json.dumps(record))
    master = AgentRecord("sw-master-1", "master", "master", seat=FRONT)
    assert slave_seats._alert(SLUG, swarm, Ledger(), SLAVE_FRONT, master) == []


@pytest.mark.feature("slave-respawn-alert")
def test_alert_computes_the_item_id_from_the_seat_and_since_ms(swarm: RedisStore) -> None:
    since_ms = START_MS + 12345
    record = {"failures": 3, "since_ms": since_ms, "error": "x", slave_seats.FRESH: True}
    swarm.redis.hset(swarm.key(SLUG, slave_seats.RESPAWN), SLAVE_FRONT, json.dumps(record))
    master = AgentRecord("sw-master-1", "master", "master", seat=FRONT)
    slave_seats._alert(SLUG, swarm, Ledger(), SLAVE_FRONT, master)
    assert _record(swarm)["item"] == slave_seats._item_id(SLAVE_FRONT, since_ms)


@pytest.mark.feature("slave-respawn-alert")
def test_alert_does_not_retell_the_master_once_told_already_succeeded(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.inbox.store import InboxStore

    record = {"failures": 3, "since_ms": START_MS, "error": "x", slave_seats.TOLD: True, slave_seats.FRESH: True}
    swarm.redis.hset(swarm.key(SLUG, slave_seats.RESPAWN), SLAVE_FRONT, json.dumps(record))
    master = AgentRecord("sw-master-1", "master", "master", seat=FRONT)

    def fail_if_called(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("tell should not run again once told already succeeded")

    monkeypatch.setattr(InboxStore, "send", fail_if_called)
    ledger = Ledger()
    actions = slave_seats._alert(SLUG, swarm, ledger, SLAVE_FRONT, master)
    assert ledger.raised
    assert slave_seats.ALERTED.format(seat=SLAVE_FRONT, master=FRONT) in actions


@pytest.mark.feature("slave-respawn-alert")
def test_alert_does_not_reraise_once_the_ledger_already_took_it(swarm: RedisStore) -> None:
    record = {"failures": 3, "since_ms": START_MS, "error": "x", slave_seats.RAISED: True, slave_seats.FRESH: True}
    swarm.redis.hset(swarm.key(SLUG, slave_seats.RESPAWN), SLAVE_FRONT, json.dumps(record))
    master = AgentRecord("sw-master-1", "master", "master", seat=FRONT)

    class RefusingLedger(Ledger):
        def raise_alert(self, slug: str, source: str, text: str, item: str | None = None) -> None:
            raise AssertionError("raise should not run again once the ledger already took it")

    ledger = RefusingLedger()
    actions = slave_seats._alert(SLUG, swarm, ledger, SLAVE_FRONT, master)
    assert ledger.raised == []
    [message] = InboxStore(swarm.redis).inbox(FRONT)
    assert SLAVE_FRONT in message.text
    assert slave_seats.ALERTED.format(seat=SLAVE_FRONT, master=FRONT) in actions


@pytest.mark.feature("slave-respawn-alert")
def test_a_long_launch_error_is_bounded_to_the_ledgers_alert_limit(swarm: RedisStore) -> None:
    from scripts.swarm_ledger import ledger_alerts

    class LongFailure(Runtime):
        def spawn(self, config: SwarmConfig, lane: str, name: str, task: dict[str, Any]) -> Placed:
            self.spawned.append(name)
            raise RuntimeError("x" * 3000)

    runtime, ledger = LongFailure([]), Ledger()
    now, _ = _fail_until_alerted(swarm, runtime, ledger)
    [(slug, source, text, item)] = ledger.raised
    assert len(text) == ledger_alerts.MAX_OUTCOME
    assert "sw-master-1" in text and SLAVE_FRONT in text
    ledger_alerts.check_raise(
        {"op": "alert_raise", "id": "a", "by": "swarm", "source": source, "text": text, "item": item}
    )
    assert _record(swarm)["error"] == "x" * 3000


@pytest.mark.feature("slave-respawn-alert")
def test_bounded_alert_leaves_no_room_for_the_error_when_the_fixed_part_already_fills_the_budget() -> None:
    from scripts.swarm_ledger import ledger_alerts

    huge_master = "m" * (ledger_alerts.MAX_OUTCOME + 50)
    head_only = slave_seats.SLAVE_DOWN.format(master=huge_master, seat=SLAVE_FRONT, failures=3, error="")

    text = slave_seats._bounded_alert(huge_master, SLAVE_FRONT, 3, "the error")

    assert text == head_only


@pytest.mark.feature("slave-respawn-alert")
def test_a_successful_retry_sends_no_stale_down_notice_after_a_refused_tell(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.inbox.store import InboxError, InboxStore

    refused: list[str] = []
    original_send = InboxStore.send

    def flaky_send(self: InboxStore, *args: Any, **kwargs: Any) -> Any:
        if not refused:
            refused.append("once")
            raise InboxError("inbox down")
        return original_send(self, *args, **kwargs)

    monkeypatch.setattr(InboxStore, "send", flaky_send)
    runtime, ledger = Runtime(["fail", "fail", "fail", "ok"]), Ledger()
    now, _ = _fail_until_alerted(swarm, runtime, ledger)
    assert (_record(swarm)[slave_seats.RAISED], _record(swarm)[slave_seats.TOLD]) == (True, False)
    assert InboxStore(swarm.redis).inbox(FRONT) == []

    actions = _pass(swarm, runtime, ledger, now)

    [slave] = _slaves(swarm)
    assert actions == [slave_seats.SPAWNED.format(name=slave.name, seat=SLAVE_FRONT)]
    assert InboxStore(swarm.redis).inbox(FRONT) == []
    assert len(ledger.raised) == 1
    actions = _pass(swarm, runtime, ledger, now + MINUTE_MS)
    assert actions == [slave_seats.RECOVERED.format(seat=SLAVE_FRONT, outcome=slave_seats.LIVE_AGAIN)]
    assert _record(swarm) == {}
