"""A worker whose wait cannot end soon is logged, or hung on a waiting task and asked for its handoff."""

import itertools
import json
from collections import Counter
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.events import state as state_config
from scripts.gates import log as gate_log
from scripts.hive import auth, scope
from scripts.inbox import record_step, records, store_calls
from scripts.inbox.store import InboxStore
from scripts.storage.errors import StoreError
from scripts.swarm import idle, install_wait, long_wait, waits
from scripts.swarm.ledger_events import PullRequest
from scripts.swarm.store import AgentRecord, RedisStore
from scripts.swarm_ledger import ledger_kinds, ledger_tasks
from scripts.tick.steps import host, report
from tests.store_double import StoreDouble
from tests.swarm.client_class import client_class

pytestmark = pytest.mark.unit

ME = "engineer@a1b2c3-0001"
URL = "https://github.com/o/r/pull/7"
MINUTE = 60_000
NOW = 1_798_000_000_000
AWAY = "2026-12-23T07:26:40+00:00"
CHECKS = {"kind": "checks", "target": URL, "head": "first"}
REPLY = {"kind": "reply", "target": "r1"}
TIME = {"kind": "time", "target": AWAY}
INSTALL = {"kind": "install", "target": f"https://github.com/o/r/commit/{'a' * 40}", "task": "t1"}
MOST_REQUESTS = 8
MOST_LOGGING = 10


class Ledger:
    """The rows of a ledger behind the checks the real one makes on each write."""

    def __init__(self, rows: dict[str, dict[str, Any]]) -> None:
        self.rows, self.told = rows, dict[str, str]()

    def task(self, slug: str, task: str) -> dict[str, Any] | None:
        return self.rows.get(task)

    def add_task(self, slug: str, fields: dict[str, Any], by: str) -> None:
        ledger_tasks.check({"op": "task_add", "by": by, **fields})
        assert fields["task"] not in self.rows
        self.rows[fields["task"]] = {**fields, "id": fields["task"], "state": "open"}

    def update_task(
        self, slug: str, task: str, fields: dict[str, Any], if_state: tuple[str, ...], if_match: dict[str, Any]
    ) -> dict[str, Any]:
        ledger_tasks.check({"op": "task_update", "by": "swarm", "item": f"tasks/{task}", "fields": fields})
        row = self.rows[task]
        if row["state"] in if_state and all(row.get(key) == value for key, value in if_match.items()):
            row.update(fields)
        return dict(row)

    def finish_tasks(
        self, slug: str, texts: dict[str, str], fields: dict[str, Any], by: str, if_state: tuple[str, ...]
    ) -> set[str]:
        for task in texts:
            ledger_tasks.check({"op": "task_update", "by": by, "item": f"tasks/{task}", "fields": fields})
            assert self.rows[task]["state"] in if_state
            self.rows[task].update(fields)
            assert ledger_kinds.unmet(self.rows[task]) == []
        self.told.update(texts)
        return set(texts)


class Rig:
    def __init__(self, mode: str, lane: str = "eng") -> None:
        self.store: Any = RedisStore(StoreDouble())
        self.gates = {"long-wait": mode} if mode else {}
        self.inbox = InboxStore(self.store.redis)
        self.pulls: dict[str, PullRequest] = {}
        row = {"id": "t1", "state": "claimed", "claimed_by": ME, "claim_generation": 3, "phase": "p1"}
        self.rows: dict[str, dict[str, Any]] = {
            "t1": {**row, "depends_on": ["t0"]},
            "t2": {"id": "t2", "state": "open"},
        }
        self.ledger = Ledger(self.rows)
        self.store.put_agent("sw", AgentRecord(ME, lane, "t1", seat="eng-1@sw", state="working"))

    def wait(self, minutes: int, on: dict[str, Any] | None = None, at: int = NOW, reason: str = "a build") -> None:
        idle.declare_wait(self.store.redis, "sw", ME, at + minutes * MINUTE, reason, at, on)

    def crew(self, count: int) -> None:
        """Agents of two hives and of none, each with its own task: every second one waits on another task, which is
        long at once, the others on a reply, which their history decides."""
        for hive in ("m1", "m2"):
            self.join(hive)
        for number in range(count):
            name, task = f"engineer@a1b2c3-1{number:03}", f"c{number}"
            row = {"id": task, "state": "claimed", "claimed_by": name, "claim_generation": 0, "phase": "p1"}
            self.rows[task] = row
            self.store.put_agent("sw", AgentRecord(name, "eng", task, seat=f"eng-{number + 2}@sw"))
            self.place(name, ("", "m1", "m2")[number % 3])
            on = {"kind": "task", "target": "t2"} if number % 2 else REPLY
            idle.declare_wait(self.store.redis, "sw", name, NOW + 720 * MINUTE, "", NOW, on)

    def join(self, hive: str) -> None:
        self.store.redis.hset(f"{auth.PREFIX}:member:{hive}", mapping={"name": hive, "ledger": "digest"})
        self.store.redis.sadd(auth.INDEX, hive)

    def place(self, name: str, hive: str) -> None:
        self.store.redis.hset(self.store.key("sw", "hosts"), name, hive)

    def asks(self, now: int) -> tuple[int, dict[str, int]]:
        """The store requests one pass makes after the tick read the hive members and the agents, and its commands by
        the key they name."""
        made, kinds = store_calls.Count(), Counter[str]()
        agents = host.listed(self.store, "sw")
        with scope.one_pass():
            scope.joined(self.store.redis)
            self.store.redis.server.on_command = lambda *command: kinds.update([" ".join(map(str, command[:2]))])
            with store_calls.into(made):
                self.step(agents, now)
        return made.calls, dict(kinds)

    def run(self, now: int = NOW) -> list[str]:
        return self.step(host.listed(self.store, "sw"), now)

    def step(self, agents: list[AgentRecord] | None, now: int = NOW) -> list[str]:
        """One run of the tick step in a pass that stored ``agents`` and the swarm config, which no read finds."""
        tick = SimpleNamespace(now_ms=lambda: now, skip_refused=lambda call, *args: call(*args))
        state = {"store": self.store, "slug": "sw", "ledger": self.ledger, "rows": self.rows, "inbox": self.inbox}
        state |= {"view": self.pulls.get, "agents": agents, "config": SimpleNamespace(gates=self.gates)}
        return report._long_waits(tick, state.__getitem__)

    def asked(self) -> list[str]:
        return [item.text for item in self.inbox.inbox("eng-1@sw")]

    def waiting(self) -> list[str]:
        return [task for task in self.rows if "-wait-" in task]


@pytest.fixture
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., Rig]:
    monkeypatch.setattr(gate_log, "swarm_home", lambda: tmp_path)
    monkeypatch.setattr(waits.time, "time", lambda: NOW / 1000)
    monkeypatch.setattr(records, "boot_s", lambda: NOW / 1000)
    return Rig


@pytest.mark.feature("swarm-long-wait-frees-place")
def test_a_wait_for_a_time_three_hours_away_hangs_the_task_and_asks_for_the_handoff(rig: Callable[..., Rig]) -> None:
    held = rig("")
    held.wait(240, TIME)
    assert len(held.run()) == 1
    [waiting] = held.waiting()
    assert held.rows["t1"]["depends_on"] == ["t0", waiting]
    assert (held.rows[waiting]["lane"], held.rows[waiting]["kind"], held.rows[waiting]["phase"]) == (
        "slave",
        "ops",
        "p1",
    )
    [text] = held.asked()
    assert "swarm sw park <doc>" in text and f"it waits until {AWAY}" in text
    assert "do that work first" in text and "You keep your place until the document arrives" in text


@pytest.mark.feature("swarm-long-wait-frees-place")
def test_an_agent_whose_handoff_has_not_arrived_keeps_its_place_and_is_asked_once(rig: Callable[..., Rig]) -> None:
    held = rig("enforce")
    held.wait(240, TIME)
    held.run()
    assert held.run(NOW + 5 * MINUTE) == []
    assert len(held.asked()) == 1 and len(held.waiting()) == 1
    assert held.rows["t1"]["claimed_by"] == ME and held.rows["t1"]["state"] == "claimed"
    assert [agent.state for agent in held.store.agents("sw")] == ["working"]


@pytest.mark.feature("swarm-long-wait-frees-place")
def test_the_log_only_mode_logs_each_long_wait_once_and_touches_nothing(rig: Callable[..., Rig]) -> None:
    held = rig("observe")
    before = json.dumps(held.rows)
    held.wait(240, TIME)
    assert held.run() == [f"would free the place of {ME}: it waits until {AWAY}"]
    assert held.run(NOW + MINUTE) == []
    assert json.dumps(held.rows) == before and held.asked() == []
    [row] = long_wait.quiet.kept_lines(held.store, "sw", long_wait.LOGGED, NOW)
    assert (row["gate"], row["kind"], row["agent"], row["task"]) == ("long-wait", "observe", ME, "t1")
    assert gate_log.recent("sw") or gate_log.gate_log_path("sw").exists()


@pytest.mark.feature("swarm-long-wait-frees-place")
def test_the_off_mode_logs_nothing(rig: Callable[..., Rig]) -> None:
    held = rig("off")
    held.wait(240, TIME)
    assert held.run() == []


@pytest.mark.parametrize(
    "own", [True, False], ids=["judged by its own number", "a pull request number nobody measured"]
)
@pytest.mark.feature("swarm-hold-registered-or-shrinking")
def test_a_retired_long_wait_hold_keeps_the_workers_place(rig: Callable[..., Rig], own: bool) -> None:
    from scripts.swarm import hold_expiry

    held = rig("enforce")
    held.wait(240, TIME)
    metric = hold_expiry.HOLDS["long-wait"].metric if own else "median_hours_open"
    hold_expiry._save(held.store.redis, "long-wait", {"metric": metric, "status": hold_expiry.RETIRED})
    held.run()
    assert bool(held.waiting()) is bool(held.asked()) is not own


def ended(held: Rig, name: str, lane: str, minutes: int) -> None:
    """One life of ``lane`` that ended ``minutes`` after NOW."""
    row = {"name": name, "lane": lane, "task": "gone", "ended_at": NOW + minutes * MINUTE}
    held.store.redis.rpush(held.store.key("sw", "history"), json.dumps(row))


@pytest.mark.feature("swarm-long-wait-frees-place")
def test_the_hours_kept_past_the_mark_count_live_and_ended_workers_inside_the_window(rig: Callable[..., Rig]) -> None:
    held = rig("enforce")
    task = {"kind": "task", "target": "t2"}
    held.wait(720, task)
    for number, lane, end, waited in (
        (1, "eng", 90, [(0, 50, REPLY), (50, 700, REPLY)]),
        (2, "ci", 600, [(0, 700, CHECKS)]),
        (3, "slave", 600, [(0, 700, task)]),
        (4, "eng", 30, [(0, 700, REPLY)]),
        (5, "review", -10, [(-60, 700, task)]),
    ):
        name = f"engineer@a1b2c3-2{number:03}"
        ended(held, name, lane, end)
        for start, stop, on in waited:
            idle.declare_wait(held.store.redis, "sw", name, NOW + stop * MINUTE, "", NOW + start * MINUTE, on)
    assert long_wait.hours(held.store, "sw", NOW, NOW + 120 * MINUTE) == pytest.approx(2.5)


@pytest.mark.feature("swarm-long-wait-frees-place")
def test_a_history_cut_after_the_window_began_measures_nothing(
    rig: Callable[..., Rig], monkeypatch: pytest.MonkeyPatch
) -> None:
    held = rig("enforce")
    ended(held, "engineer@a1b2c3-2001", "eng", 30)
    assert long_wait.hours(held.store, "sw", NOW, NOW + 120 * MINUTE) == pytest.approx(0.0)
    monkeypatch.setattr(long_wait, "HISTORY_KEPT", 1)
    assert long_wait.hours(held.store, "sw", NOW, NOW + 120 * MINUTE) is None


@pytest.mark.feature("swarm-long-wait-frees-place")
@pytest.mark.parametrize(
    ("minutes", "on", "age", "long"),
    [
        (30, None, 0, False),
        (31, None, 0, True),
        (720, {"kind": "task", "target": "t2"}, 0, True),
        (720, CHECKS, 700, False),
        (720, {"kind": "lab", "target": "https://github.com/o/r/runs/7"}, 700, False),
        (720, {"kind": "reply", "target": "abc"}, 60, False),
        (720, {"kind": "reply", "target": "abc"}, 61, True),
        (720, {"kind": "merge", "target": URL}, 61, True),
    ],
)
def test_what_a_wait_is_on_decides_when_it_is_long(
    rig: Callable[..., Rig], minutes: int, on: dict[str, Any] | None, age: int, long: bool
) -> None:
    held = rig("observe")
    held.wait(minutes, on)
    assert bool(held.run(NOW + age * MINUTE)) is long


@pytest.mark.feature("swarm-long-wait-frees-place")
def test_a_time_half_an_hour_away_keeps_the_place(rig: Callable[..., Rig]) -> None:
    held = rig("observe")
    at = NOW + 150 * MINUTE
    held.wait(90, TIME, at)
    assert held.run(at) == []


@pytest.mark.feature("swarm-long-wait-frees-place")
def test_waits_declared_again_on_one_thing_count_as_one_wait(rig: Callable[..., Rig]) -> None:
    held = rig("observe")
    for start in (0, 25, 50):
        held.wait(25, at=NOW + start * MINUTE)
    assert held.run(NOW + 60 * MINUTE) == []
    assert held.run(NOW + 61 * MINUTE) == [f"would free the place of {ME}: it has waited 61 minutes on a build"]


@pytest.mark.feature("swarm-long-wait-frees-place")
def test_a_wait_on_another_thing_or_after_a_pause_starts_again(rig: Callable[..., Rig]) -> None:
    held = rig("observe")
    held.wait(25)
    held.wait(720, REPLY, NOW + 25 * MINUTE)
    assert held.run(NOW + 70 * MINUTE) == []
    late = rig("observe")
    late.wait(25)
    late.wait(25, at=NOW + 40 * MINUTE)
    assert late.run(NOW + 62 * MINUTE) == []


@pytest.mark.feature("swarm-long-wait-frees-place")
@pytest.mark.parametrize("lane", ["master", "slave", "expert", "dispatch"])
def test_masters_slaves_and_experts_are_never_asked(rig: Callable[..., Rig], lane: str) -> None:
    held = rig("enforce", lane)
    held.wait(240, TIME)
    assert held.run() == [] and held.asked() == [] and held.waiting() == []


@pytest.mark.feature("swarm-long-wait-frees-place")
def test_a_lost_claim_hangs_nothing_and_asks_nobody(rig: Callable[..., Rig], monkeypatch: pytest.MonkeyPatch) -> None:
    held = rig("enforce")
    held.wait(240, TIME)
    monkeypatch.setattr(held.ledger, "update_task", lambda *args, **guards: {"depends_on": ["t0"]})
    assert held.run() == [] and held.asked() == []


@pytest.mark.feature("swarm-long-wait-frees-place")
@pytest.mark.parametrize("mode", ["enforce", "observe", "off"])
def test_the_waiting_task_closes_when_the_wait_ends_in_every_mode(rig: Callable[..., Rig], mode: str) -> None:
    held = rig("enforce")
    held.wait(720, {"kind": "task", "target": "t2"})
    held.run()
    [waiting] = held.waiting()
    idle.end_wait(held.store.redis, "sw", ME, NOW + MINUTE)
    held.gates = {"long-wait": mode} if mode else {}
    assert held.run(NOW + MINUTE) == []
    held.rows["t2"]["state"] = "done"
    assert held.run(NOW + 2 * MINUTE) == [f"closed the waiting task {waiting}: task t2, now done"]
    assert held.rows[waiting]["state"] == "done" and held.rows[waiting]["proof"]["output"] == "task t2, now done"
    assert held.run(NOW + 3 * MINUTE) == []


@pytest.mark.feature("swarm-long-wait-frees-place")
def test_a_bare_wait_ends_with_its_time(rig: Callable[..., Rig]) -> None:
    held = rig("enforce")
    held.wait(45)
    held.run()
    [waiting] = held.waiting()
    assert held.run(NOW + 45 * MINUTE) == [f"closed the waiting task {waiting}: its time passed"]


GREEN = PullRequest("OPEN", None, NOW, False, resolved=True, draft=True)


def minutes_away(minutes: int) -> dict[str, Any]:
    moment = datetime.fromtimestamp(NOW / 1000 + minutes * 60, UTC)
    return {"kind": "time", "target": moment.isoformat()}


def drafted(rig: Callable[..., Rig], pull: PullRequest | None = GREEN) -> Rig:
    """A CI agent whose task records the pull request ``pull``."""
    held = rig("enforce", "ci")
    held.rows["t1"] |= {"state": "pr", "pr_url": URL}
    if pull:
        held.pulls[URL] = pull
    return held


@pytest.mark.feature("swarm-long-wait-frees-place")
def test_a_green_draft_that_waits_for_its_minute_frees_the_seat_and_comes_back_at_that_minute(
    rig: Callable[..., Rig],
) -> None:
    held = drafted(rig)
    held.wait(26, minutes_away(26))
    assert len(held.run()) == 1
    [waiting] = held.waiting()
    [text] = held.asked()
    assert held.rows["t1"]["depends_on"] == ["t0", waiting] and f"its draft {URL} is green" in text
    held.store.drop_agent("sw", ME)
    assert held.run(NOW + 25 * MINUTE) == []
    assert held.run(NOW + 26 * MINUTE) == [f"closed the waiting task {waiting}: its time passed"]
    assert held.rows["t1"]["state"] == "pr" and held.pulls[URL].draft


@pytest.mark.feature("swarm-long-wait-frees-place")
def test_a_green_draft_that_waits_for_a_word_comes_back_with_the_answer(rig: Callable[..., Rig]) -> None:
    held = drafted(rig)
    asked = held.inbox.send(ME, "slave@sw", "may it merge now?")
    held.wait(720, {"kind": "reply", "target": asked.id})
    assert held.run(NOW + 10 * MINUTE) == []
    assert len(held.run(NOW + 11 * MINUTE)) == 1
    [waiting] = held.waiting()
    assert "wait --on reply <id>" in held.asked()[0]
    assert held.run(NOW + 30 * MINUTE) == []
    held.inbox.reply(asked.id, asked.address, "merge now")
    [closed] = held.run(NOW + 31 * MINUTE)
    assert closed.startswith(f"closed the waiting task {waiting}: message {asked.id}, now done")


@pytest.mark.feature("swarm-long-wait-frees-place")
@pytest.mark.parametrize(
    ("minutes", "on", "age", "long"),
    [
        (10, minutes_away(10), 0, False),
        (11, minutes_away(11), 0, True),
        (25, None, 10, False),
        (25, None, 11, True),
        (720, {"kind": "merge", "target": "https://github.com/o/r/pull/8"}, 11, True),
        (720, CHECKS, 700, False),
        (720, {"kind": "lab", "target": "https://github.com/o/r/runs/7"}, 700, False),
    ],
)
def test_what_a_wait_beside_a_green_draft_is_on_decides_when_it_is_long(
    rig: Callable[..., Rig], minutes: int, on: dict[str, Any] | None, age: int, long: bool
) -> None:
    held = drafted(rig)
    held.wait(minutes, on)
    assert bool(held.run(NOW + age * MINUTE)) is long


@pytest.mark.feature("swarm-long-wait-frees-place")
@pytest.mark.parametrize(
    "pull",
    [
        replace(GREEN, resolved=False, running=True),
        replace(GREEN, red=True),
        replace(GREEN, running=True),
        replace(GREEN, checks_pending=True),
        replace(GREEN, merge_problem="has a merge conflict"),
        replace(GREEN, draft=False),
        replace(GREEN, state="MERGED"),
        None,
    ],
    ids=[
        "checks running",
        "red",
        "a run started again",
        "a check outside the gate pending",
        "conflict",
        "no draft",
        "merged",
        "GitHub gave no answer",
    ],
)
def test_only_a_green_draft_shortens_the_mark(rig: Callable[..., Rig], pull: PullRequest | None) -> None:
    held = drafted(rig, pull)
    held.wait(26, minutes_away(26))
    assert held.run(NOW + 20 * MINUTE) == [] and held.asked() == [] and held.waiting() == []


@pytest.mark.feature("swarm-long-wait-frees-place")
@pytest.mark.parametrize(
    ("minutes", "on", "age", "reads"),
    [(720, CHECKS, 20, 0), (240, TIME, 20, 0), (720, REPLY, 10, 0), (720, REPLY, 61, 0), (720, REPLY, 11, 1)],
)
def test_only_a_wait_the_shorter_mark_decides_reads_the_pull_request(
    rig: Callable[..., Rig], monkeypatch: pytest.MonkeyPatch, minutes: int, on: dict[str, Any], age: int, reads: int
) -> None:
    held, asked = drafted(rig), list[str]()
    monkeypatch.setattr(held, "pulls", SimpleNamespace(get=lambda url: asked.append(url) or GREEN))
    held.wait(minutes, on)
    held.run(NOW + age * MINUTE)
    assert asked == [URL] * reads


@pytest.mark.feature("swarm-long-wait-frees-place")
def test_a_wait_declared_after_the_ask_holds_the_waiting_task(rig: Callable[..., Rig]) -> None:
    held = rig("enforce")
    held.wait(45)
    held.run()
    [waiting] = held.waiting()
    held.wait(720, {"kind": "task", "target": "t2"}, NOW + 10 * MINUTE)
    assert held.run(NOW + 10 * MINUTE) == []
    assert held.run(NOW + 45 * MINUTE) == [] and len(held.asked()) == 1
    held.rows["t2"]["state"] = "done"
    assert held.run(NOW + 46 * MINUTE) == [f"closed the waiting task {waiting}: task t2, now done"]


def install(held: Rig, monkeypatch: pytest.MonkeyPatch, at: int) -> None:
    """One hourly install that began at ``at`` and holds the commit of INSTALL, told to the store of ``held``."""
    moment = datetime.fromtimestamp(at / 1000, UTC).isoformat()
    ledger = SimpleNamespace(
        task=held.ledger.task, update_task=lambda slug, task, fields, **_: {**held.rows[task], **fields}
    )
    monkeypatch.setattr(held.store, "slugs", lambda: ["sw"])
    monkeypatch.setattr("scripts.swarm.store.connect", lambda: held.store)
    monkeypatch.setattr("scripts.swarm.ledger_client.LedgerClient", client_class(ledger))
    monkeypatch.setattr(install_wait, "contains", lambda repo, commit, revision: True)
    receipt = {"started_at": moment, "ended_at": moment, "init": True, "revisions": {"/repo": "b" * 40}}
    install_wait.publish({**receipt, "repository_urls": {"/repo": "https://github.com/o/r"}}, [Path("/repo")])


@pytest.mark.parametrize("hive", ["", "m1"])
@pytest.mark.parametrize("declared", ["first", "after the ask"])
@pytest.mark.feature("swarm-long-wait-frees-place")
def test_an_install_releases_the_task_parked_on_it(
    rig: Callable[..., Rig], monkeypatch: pytest.MonkeyPatch, declared: str, hive: str
) -> None:
    held = rig("enforce")
    if hive:
        held.join(hive)
        held.place(ME, hive)
    start = NOW
    if declared == "after the ask":
        held.wait(45)
        held.run()
        start += 10 * MINUTE
    waits.declare_wait(held.store.redis, "sw", ME, start + 720 * MINUTE, "", start, INSTALL)
    held.run(start)
    asked = start + 61 * MINUTE
    held.run(asked)
    [waiting] = held.waiting()
    held.store.drop_agent("sw", ME)
    assert held.run(asked + MINUTE) == []
    install(held, monkeypatch, asked + 2 * MINUTE)
    [closed] = held.run(asked + 3 * MINUTE)
    assert closed.startswith(f"closed the waiting task {waiting}: install {INSTALL['target']}, completed at ")
    assert held.rows[waiting]["state"] == "done"


@pytest.mark.feature("swarm-long-wait-frees-place")
def test_an_install_never_releases_a_task_whose_agent_went_on_to_another_wait(
    rig: Callable[..., Rig], monkeypatch: pytest.MonkeyPatch
) -> None:
    held = rig("enforce")
    waits.declare_wait(held.store.redis, "sw", ME, NOW + 720 * MINUTE, "", NOW, INSTALL)
    held.run(NOW + 61 * MINUTE)
    held.wait(720, {"kind": "task", "target": "t2"}, NOW + 62 * MINUTE)
    assert held.run(NOW + 62 * MINUTE) == []
    install(held, monkeypatch, NOW + 63 * MINUTE)
    assert held.run(NOW + 64 * MINUTE) == []


@pytest.mark.feature("swarm-long-wait-frees-place")
def test_an_install_wait_parked_by_an_older_build_ends_with_its_time(rig: Callable[..., Rig]) -> None:
    held = rig("enforce")
    waits.declare_wait(held.store.redis, "sw", ME, NOW + 720 * MINUTE, "", NOW, INSTALL)
    held.run(NOW + 61 * MINUTE)
    [waiting] = held.waiting()
    older = {"waiting": waiting, "on": INSTALL, "until": NOW + 720 * MINUTE, "asked": True}
    held.store.drop_agent("sw", ME)
    held.store.redis.hset(held.store.key("sw", long_wait.OPEN), "t1", json.dumps(older))
    assert held.run(NOW + 70 * MINUTE) == []
    assert held.run(NOW + 720 * MINUTE) == [f"closed the waiting task {waiting}: its time passed"]


@pytest.mark.feature("swarm-long-wait-frees-place")
def test_an_asked_agent_that_worked_on_to_a_wait_on_checks_is_held_only_by_that_wait(rig: Callable[..., Rig]) -> None:
    held = rig("enforce")
    held.wait(720, {"kind": "task", "target": "t2"})
    held.run()
    [waiting] = held.waiting()
    held.wait(30, CHECKS, NOW + 10 * MINUTE)
    assert held.run(NOW + 10 * MINUTE) == []
    assert held.run(NOW + 40 * MINUTE) == [f"closed the waiting task {waiting}: its time passed"]


@pytest.mark.feature("swarm-long-wait-frees-place")
def test_a_pass_cut_while_it_hung_the_task_is_finished_by_the_next(
    rig: Callable[..., Rig], monkeypatch: pytest.MonkeyPatch
) -> None:
    held = rig("enforce")
    held.wait(45)
    update = held.ledger.update_task

    def cut(*args: Any, **guards: Any) -> dict[str, Any]:
        raise OSError("cut")

    monkeypatch.setattr(held.ledger, "update_task", cut)
    assert held.run() == [] and held.asked() == [] and len(held.waiting()) == 1
    monkeypatch.setattr(held.ledger, "update_task", update)
    assert len(held.run(NOW + MINUTE)) == 1
    assert len(held.asked()) == 1 and held.rows["t1"]["depends_on"] == ["t0", *held.waiting()]


@pytest.mark.feature("swarm-long-wait-frees-place")
def test_a_dependency_added_since_the_pass_read_the_task_is_kept(
    rig: Callable[..., Rig], monkeypatch: pytest.MonkeyPatch
) -> None:
    held = rig("enforce")
    held.wait(45)
    monkeypatch.setattr(held.ledger, "task", lambda slug, task: {"depends_on": ["t0", "t9"]})
    held.run()
    assert held.rows["t1"]["depends_on"] == ["t0", "t9", *held.waiting()]


@pytest.mark.feature("swarm-long-wait-frees-place")
def test_a_waiting_task_gone_from_the_ledger_is_forgotten(rig: Callable[..., Rig]) -> None:
    held = rig("enforce")
    held.wait(45)
    held.run()
    [waiting] = held.waiting()
    del held.rows[waiting]
    assert held.run(NOW + 45 * MINUTE) == [f"closed the waiting task {waiting}: its time passed"]
    assert held.run(NOW + 46 * MINUTE) == []


@pytest.mark.feature("swarm-long-wait-frees-place")
def test_a_failed_agent_leaves_the_others_their_turn(
    rig: Callable[..., Rig], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    held = rig("enforce")
    other = "engineer@a1b2c3-0002"
    held.rows["t3"] = {"id": "t3", "state": "claimed", "claimed_by": other, "claim_generation": 0, "phase": "p1"}
    held.store.put_agent("sw", AgentRecord(other, "eng", "t3", state="working"))
    held.wait(45)
    idle.declare_wait(held.store.redis, "sw", other, NOW + 45 * MINUTE, "a build", NOW)
    add = held.ledger.add_task

    def refuse(slug: str, fields: dict[str, Any], by: str) -> None:
        if fields["task"].startswith("t1-"):
            raise ValueError("refused")
        add(slug, fields, by)

    monkeypatch.setattr(held.ledger, "add_task", refuse)
    assert len(held.run()) == 1 and held.waiting() == [f"t3-wait-{NOW // 1000}"]
    assert f"long wait of {ME} failed: refused" in capsys.readouterr().err


@pytest.mark.feature("swarm-long-wait-frees-place")
@pytest.mark.parametrize("mode", ["observe", "enforce"])
def test_a_pass_over_fifty_agents_makes_the_requests_of_a_pass_over_two(rig: Callable[..., Rig], mode: str) -> None:
    made: dict[int, tuple[int, dict[str, int]]] = {}
    for count in (2, 50):
        held = rig(mode)
        held.crew(count)
        assert len(held.run(NOW + 20 * MINUTE)) == count // 2
        made[count] = held.asks(NOW + 21 * MINUTE)
        assert made[count][1][f"GET {long_wait.hold_expiry.KEY}:long-wait"] == 1
    assert made[50][0] == made[2][0] <= MOST_REQUESTS + 1, f"{made[50][0]} requests for fifty agents, for two {made[2]}"


@pytest.mark.feature("swarm-long-wait-frees-place")
def test_a_pass_that_logs_many_long_waits_makes_the_requests_of_one_that_logs_one(rig: Callable[..., Rig]) -> None:
    made: dict[int, tuple[int, dict[str, int]]] = {}
    for count in (2, 50):
        held = rig("observe")
        held.crew(count)
        made[count] = held.asks(NOW + 20 * MINUTE)
        assert made[count][1][f"GET {long_wait.hold_expiry.KEY}:long-wait"] == 1
        lines = long_wait.quiet.kept_lines(held.store, "sw", long_wait.LOGGED, NOW)
        assert {line["agent"] for line in lines} == {f"engineer@a1b2c3-1{number:03}" for number in range(1, count, 2)}
        assert held.run(NOW + 21 * MINUTE) == []
    assert made[50][0] == made[2][0] <= MOST_LOGGING + 1, f"{made[50]} for twenty five lines, for one {made[2]}"


@pytest.mark.feature("swarm-long-wait-frees-place")
@pytest.mark.parametrize(
    ("minutes", "on", "age", "long"),
    [
        (720, CHECKS, 20, False),
        (720, {"kind": "lab", "target": URL}, 20, False),
        (720, {"kind": "task", "target": "t2"}, 20, True),
        (180, TIME, 20, True),
        (31, None, 20, True),
        (720, REPLY, 61, True),
    ],
)
@pytest.mark.parametrize("host_step", [0.0, 2.0])
def test_fifty_waits_with_a_decided_verdict_read_no_history(
    rig: Callable[..., Rig],
    monkeypatch: pytest.MonkeyPatch,
    minutes: int,
    on: dict[str, Any] | None,
    age: int,
    long: bool,
    host_step: float,
) -> None:
    host_clock = itertools.count(0.0, host_step)
    monkeypatch.setattr(records.time, "clock_gettime", lambda _: next(host_clock))
    made: dict[int, tuple[int, dict[str, int]]] = {}
    for count in (2, 50):
        held = rig("observe")
        held.crew(count)
        for number in range(count):
            name = f"engineer@a1b2c3-1{number:03}"
            idle.declare_wait(held.store.redis, "sw", name, NOW + minutes * MINUTE, "a build", NOW, on)
        made[count] = held.asks(NOW + age * MINUTE)
        assert made[count][1][f"GET {long_wait.hold_expiry.KEY}:long-wait"] == 1
        histories = {command: calls for command, calls in made[count][1].items() if "wait-history" in command}
        assert not histories, f"unneeded histories: {histories}; requests by kind: {made[count]}"
        lines = long_wait.quiet.kept_lines(held.store, "sw", long_wait.LOGGED, NOW)
        assert len(lines) == (count if long else 0)
    assert made[50][0] == made[2][0] <= 8, f"requests by kind: {made}"


@pytest.mark.feature("swarm-long-wait-frees-place")
@pytest.mark.parametrize(
    ("minutes", "on", "age", "long"),
    [
        (720, CHECKS, 20, False),
        (720, {"kind": "lab", "target": URL}, 20, False),
        (720, {"kind": "task", "target": "t2"}, 20, True),
        (180, TIME, 20, True),
        (31, None, 20, True),
        (720, REPLY, 61, True),
    ],
)
@pytest.mark.parametrize("names", [(True, 3), (False, 5)])
def test_quiet_decided_waits_batch_reads_for_two_or_fifty_agents(
    rig: Callable[..., Rig],
    monkeypatch: pytest.MonkeyPatch,
    minutes: int,
    on: dict[str, Any] | None,
    age: int,
    long: bool,
    names: tuple[bool, int],
) -> None:
    native, limit = names
    made: dict[int, tuple[int, dict[str, int]]] = {}
    for count in (2, 50):
        held = rig("observe")
        held.crew(count)
        for number in range(count):
            name = f"engineer@a1b2c3-1{number:03}"
            idle.declare_wait(held.store.redis, "sw", name, NOW + minutes * MINUTE, "a build", NOW, on)
        now = NOW + age * MINUTE
        with monkeypatch.context() as environment:
            if native:
                environment.setenv(
                    state_config.BUS_BUCKETS_ENV, ",".join(sorted(state_config.bus_buckets() | {"names"}))
                )
            assert len(held.run(now)) == (count if long else 0)
            made[count] = held.asks(now + MINUTE)
        assert not {command: calls for command, calls in made[count][1].items() if "wait-history" in command}
        assert not {
            command: calls for command, calls in made[count][1].items() if command.startswith(("HSET ", "HDEL "))
        }
        lines = long_wait.quiet.kept_lines(held.store, "sw", long_wait.LOGGED, NOW)
        assert len(lines) == (count if long else 0)
    assert made[50][0] == made[2][0] <= limit, f"requests by kind: {made}"


@pytest.mark.feature("swarm-long-wait-frees-place")
def test_ledger_effects_of_long_waits_run_outside_record_read_preparation(
    rig: Callable[..., Rig], monkeypatch: pytest.MonkeyPatch
) -> None:
    held = rig("enforce")
    seen: list[str] = []
    for name in ("add_task", "update_task", "finish_tasks"):
        method = getattr(held.ledger, name)

        def outside(*args: Any, call: Callable[..., Any] = method, kind: str = name, **kwargs: Any) -> Any:
            assert record_step.JOINED.get() is None
            seen.append(kind)
            return call(*args, **kwargs)

        monkeypatch.setattr(held.ledger, name, outside)
    held.wait(180, TIME)
    assert held.run()
    assert held.run(NOW + 181 * MINUTE)
    assert seen == ["add_task", "update_task", "finish_tasks"]


@pytest.mark.feature("swarm-long-wait-frees-place")
def test_a_refused_write_keeps_no_line_and_the_next_pass_logs_the_wait_again(
    rig: Callable[..., Rig], monkeypatch: pytest.MonkeyPatch
) -> None:
    held = rig("observe")
    held.wait(240, TIME)

    def refuse(*_: Any) -> None:
        raise StoreError("refused")

    with monkeypatch.context() as patched:
        patched.setattr(long_wait.quiet, "queue_lines", refuse)
        with pytest.raises(StoreError):
            held.run()
    assert held.run(NOW + MINUTE) == [f"would free the place of {ME}: it waits until {AWAY}"]
    assert len(long_wait.quiet.kept_lines(held.store, "sw", long_wait.LOGGED, NOW)) == 1


@pytest.mark.feature("swarm-long-wait-frees-place")
@pytest.mark.parametrize("gone", [False, True])
def test_a_long_wait_that_ended_is_forgotten_with_its_agent_there_or_gone(rig: Callable[..., Rig], gone: bool) -> None:
    held = rig("observe")
    held.crew(2)
    held.wait(240, TIME)
    held.run()
    seen = held.store.key("sw", long_wait.SEEN)
    assert set(held.store.redis.hgetall(seen)) == {ME, "engineer@a1b2c3-1001"}
    if gone:
        del held.rows["t1"]
    else:
        idle.end_wait(held.store.redis, "sw", ME, NOW + MINUTE)
    assert held.run(NOW + 2 * MINUTE) == []
    assert set(held.store.redis.hgetall(seen)) == {"engineer@a1b2c3-1001"}


@pytest.mark.feature("swarm-long-wait-frees-place")
@pytest.mark.parametrize("mode", ["observe", "enforce"])
def test_the_step_judges_the_agents_its_pass_listed_and_never_reads_the_registry(
    rig: Callable[..., Rig], monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    held = rig(mode)
    held.crew(50)
    agents = host.listed(held.store, "sw")

    def refuse(slug: str) -> list[AgentRecord]:
        raise AssertionError("read the registry again")

    monkeypatch.setattr(held.store, "agents", refuse)
    assert len(held.step(agents, NOW + 20 * MINUTE)) == 25


@pytest.mark.feature("swarm-long-wait-frees-place")
def test_the_step_reads_the_registry_when_its_pass_stored_no_list(rig: Callable[..., Rig]) -> None:
    held = rig("observe")
    held.wait(240, TIME)
    assert held.step(None) == [f"would free the place of {ME}: it waits until {AWAY}"]


@pytest.mark.feature("swarm-long-wait-frees-place")
def test_a_wait_declared_again_after_its_agent_moved_to_a_hive_counts_as_one_wait(rig: Callable[..., Rig]) -> None:
    held = rig("observe")
    held.wait(25)
    held.join("m1")
    held.place(ME, "m1")
    for start in (25, 50):
        held.wait(25, at=NOW + start * MINUTE)
    assert held.run(NOW + 60 * MINUTE) == []
    assert held.run(NOW + 61 * MINUTE) == [f"would free the place of {ME}: it has waited 61 minutes on a build"]


@pytest.mark.feature("swarm-long-wait-frees-place")
def test_a_history_nobody_can_read_costs_only_its_agent(
    rig: Callable[..., Rig], capsys: pytest.CaptureFixture[str]
) -> None:
    held = rig("observe")
    held.crew(1)
    held.wait(720, REPLY, NOW + 30 * MINUTE)
    held.store.redis.hset(idle.key("sw", "wait-history", ME), "1", "torn")
    assert held.run(NOW + 61 * MINUTE) == [
        "would free the place of engineer@a1b2c3-1000: it has waited 61 minutes on reply r1"
    ]
    assert f"long wait of {ME} failed" in capsys.readouterr().err
