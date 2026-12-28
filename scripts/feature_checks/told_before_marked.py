"""Live check that a tick step for masters and slaves which a stop ends at its telling tells on the next pass and then
stays quiet: the word that no master answers, the notice of a promotion, its hand back, the post of a new master count,
the wake item of a slave and a revive asked for a master seat, asked of the installed steps over a stand in store."""

import json
from collections.abc import Callable
from contextlib import ExitStack
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, patch

SLUG = "probe"
FRONT, SLAVE_SEAT = f"master@{SLUG}", f"slave@{SLUG}"
ENGINEER, MASTER_NAME, SLAVE_NAME = "probe-engineer", "probe-master", "probe-slave"
NOW = 1_800_000_000_000

type Step = Callable[[int], Any]


class _Keys(dict[str, Any]):
    """The keys of one swarm, where one never written reads as empty."""

    def set(self, key: str, value: str) -> None:
        self[key] = value

    def delete(self, key: str) -> None:
        self.pop(key, None)

    def hset(self, key: str, field: str, value: Any) -> None:
        self.setdefault(key, {})[field] = value

    def hget(self, key: str, field: str) -> Any:
        return self.get(key, {}).get(field)

    def hexists(self, key: str, field: str) -> bool:
        return field in self.get(key, {})

    def hgetall(self, key: str) -> dict[str, Any]:
        return dict(self.get(key, {}))

    def hdel(self, key: str, *fields: str) -> None:
        for field in fields:
            self.get(key, {}).pop(field, None)

    def lrange(self, *_asked: Any) -> list[str]:
        return []

    def run_step(self, body: Callable[[Any], Any], _keys: Any) -> Any:
        return body(self)


class _Teller:
    """A call that tells, which a stop ends the first time before anybody hears it."""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, *_told: Any, **_named: Any) -> list[str]:
        from scripts.swarm.tick_stop import Stopped

        self.calls += 1
        if self.calls == 1:
            raise Stopped
        return ["told"]


def _store(*agents: Any) -> Any:
    def key(*parts: str) -> str:
        return ":".join(parts)

    store: Any = MagicMock(redis=_Keys())
    store.key.side_effect = key
    store.agents.return_value = list(agents)
    store.config.return_value = SimpleNamespace(state="running", masters_step=0)
    return store


def _runtime(*live: str) -> Any:
    runtime: Any = MagicMock()
    runtime.live_names.return_value = set(live)
    return runtime


def _nothing(*_given: Any) -> Any:
    return []


def _again(step: Step, teller: _Teller, every_ms: int = 1) -> bool:
    """Whether ``step`` tells on the pass after the stopped one, and nothing on the pass after that."""
    from scripts.swarm.tick_stop import Stopped

    try:
        step(NOW)
    except Stopped:
        step(NOW + every_ms)
        heard = teller.calls
        step(NOW + 2 * every_ms)
        return (heard, teller.calls) == (2, 2)
    return False


def _master_down(teller: _Teller, _patched: ExitStack) -> Step:
    from scripts.swarm import master_refusals, operator_grace
    from scripts.swarm_v2 import stand_in
    from scripts.tick.steps import masters as master_steps

    steps, noted = cast(Any, master_steps), list[str]()

    def note(_item: str, event: str, *_rest: Any) -> None:
        noted.append(event)

    def history(_item: str) -> list[dict[str, str]]:
        return [{"event": event} for event in noted]

    inbox: Any = MagicMock()
    inbox.inbox.return_value = [SimpleNamespace(id="line", state="pending", sender="operator", fyi=False, ref="")]
    inbox.worlds.return_value = [inbox]
    inbox.note.side_effect, inbox.history.side_effect = note, history
    for swapped in (
        patch.object(steps.tick, "InboxStore", return_value=inbox),
        patch.object(operator_grace, "seats", return_value=dict[str, str]()),
        patch.object(stand_in, "current", return_value=SimpleNamespace(state="", seat="")),
        patch.object(master_refusals, "notice", return_value="no master answers"),
    ):
        _patched.enter_context(swapped)
    store, ledger = _store(), SimpleNamespace(notify=teller)
    return lambda now_ms: steps._master_down(SLUG, store.config(SLUG), store, ledger, _runtime(), now_ms)


def _outage(teller: _Teller, patched: ExitStack, master: Any, **state: Any) -> Step:
    from scripts.swarm import master_alarm, tick_master
    from scripts.swarm.store import AgentRecord

    store = _store(AgentRecord(ENGINEER, "eng", "t1", state="working", seat=f"eng-1@{SLUG}"))
    store.redis.set(store.key(SLUG, tick_master.KEY), json.dumps({"since": NOW, "forced_at": NOW, **state}))
    for swapped in (
        patch.object(tick_master, "InboxStore", return_value=MagicMock()),
        patch.object(tick_master, "_bound", return_value=master),
        patch.object(tick_master, "_hookless", return_value=False),
        patch.object(master_alarm, "clear", _nothing),
    ):
        patched.enter_context(swapped)
    ledger, run = SimpleNamespace(notify=teller), cast(Any, tick_master).run
    return lambda now_ms: run(SLUG, store, ledger, _runtime(ENGINEER), now_ms, _nothing, {})


def _promotion(teller: _Teller, patched: ExitStack) -> Step:
    return _outage(teller, patched, None, failure="no login")


def _hand_back(teller: _Teller, patched: ExitStack) -> Step:
    return _outage(teller, patched, SimpleNamespace(name=MASTER_NAME), failure="no login", promoted=ENGINEER)


def _master_count(teller: _Teller, patched: ExitStack) -> Step:
    from scripts.swarm.store import AgentRecord
    from scripts.swarm_v2 import master_fill, master_scale, masters, stand_in

    counted = [1]

    def count(_slug: str) -> int:
        return counted[-1]

    def set_count(_slug: str, wanted: int) -> None:
        counted.append(wanted)

    seats: Any = MagicMock()
    seats.key.return_value = "seats"
    seats.count.side_effect, seats.set_count.side_effect = count, set_count
    seats.owners.return_value = dict[str, str]()
    for swapped in (
        patch.object(masters, "MasterSeats", return_value=seats),
        patch.object(master_scale, "MastersChannel", return_value=SimpleNamespace(announce=teller)),
        patch.object(master_scale, "rule", return_value="5"),
        patch.object(master_scale, "_measure", _nothing),
        patch.object(stand_in, "current", return_value=SimpleNamespace(state="", seat="")),
        patch.object(master_fill, "run", _nothing),
    ):
        patched.enter_context(swapped)
    store = _store(*(AgentRecord(f"{ENGINEER}-{n}", "eng", f"t{n}", state="working") for n in range(10)))
    return lambda now_ms: master_scale.run(SLUG, store.config(SLUG), store, _runtime(), {}, now_ms)


def _slave_pass(patched: ExitStack, skipped: str) -> tuple[Any, Step]:
    """The slave seats step of a swarm whose master is down and whose slave is live, without its part ``skipped``."""
    from scripts.swarm import operator_grace, seat_launch
    from scripts.swarm.store import SLAVE, AgentRecord
    from scripts.swarm_v2 import finished_seats, master_fence, masters, slave_seats

    seats: Any = MagicMock()
    seats.count.return_value, seats.retired.return_value = 1, []
    for swapped in (
        patch.object(masters, "held", return_value=dict[str, str]()),
        patch.object(masters, "MasterSeats", return_value=seats),
        patch.object(operator_grace, "seats", return_value=dict[str, str]()),
        patch.object(master_fence, "retiring", return_value=set[str]()),
        patch.object(seat_launch, "reserved", return_value=set[str]()),
        patch.object(finished_seats, "end", _nothing),
        patch.object(slave_seats, skipped, _nothing),
        patch.object(slave_seats, "_retire_orphans", _nothing),
        patch.object(slave_seats, "_paired", return_value=dict[str, Any]()),
    ):
        patched.enter_context(swapped)
    store = _store(AgentRecord(SLAVE_NAME, SLAVE, SLAVE, seat=SLAVE_SEAT, state="working"))
    runtime = _runtime(SLAVE_NAME)
    return store, lambda now_ms: slave_seats.run(SLUG, store.config(SLUG), store, runtime, {}, now_ms)


def _slave_wake(teller: _Teller, patched: ExitStack) -> Step:
    from scripts.inbox import store as inbox_store

    patched.enter_context(patch.object(inbox_store, "InboxStore", return_value=SimpleNamespace(send=teller)))
    return _slave_pass(patched, "_serve_requests")[1]


def _asked_revive(teller: _Teller, patched: ExitStack) -> Step:
    from scripts.swarm.health import night_watch
    from scripts.swarm_v2 import revive_requests, stand_in
    from scripts.tick.steps import masters as master_steps

    store, step = _slave_pass(patched, "_watch_masters")

    def stored(keys: _Keys, key: str, _expected: str, value: str) -> bool:
        keys.set(key, value)
        return True

    for swapped in (
        patch.object(night_watch, "swapped", stored),
        patch.object(stand_in, "refusal", return_value=""),
        patch.object(master_steps, "respawn_seat", teller),
    ):
        patched.enter_context(swapped)
    revive_requests.ask(store, SLUG, FRONT, NOW)
    return step


def told_again() -> bool:
    """Whether each step that a stop ended at its telling tells once on the next pass and not again after that."""
    from scripts.swarm.health import night_watch

    def plays(build: Callable[[_Teller, ExitStack], Step], every_ms: int = 1) -> bool:
        teller = _Teller()
        with ExitStack() as patched:
            return _again(build(teller, patched), teller, every_ms)

    at_once = (_master_down, _promotion, _hand_back, _master_count, _slave_wake)
    return all(map(plays, at_once)) and plays(_asked_revive, night_watch.REVIVE_GAP_MS)
