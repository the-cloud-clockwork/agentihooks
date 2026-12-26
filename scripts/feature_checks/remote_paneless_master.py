"""Live check that a master of another hive whose process runs on after its pane is gone is held for the minutes of the
outage pass and then asked back of its hive, which takes that order by the seat of the master and refuses it while a
tool call is open, asked of the installed rule over a stand in store."""

from contextlib import ExitStack, nullcontext
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

SLUG, NAME, PANE = "probe", "probe-master", "w0:p0"
HERE, THERE = "probe-here", "probe-there"
NOW = 1_800_000_000_000
MINUTE_MS = 60_000


class _Keys(dict[str, Any]):
    """The keys of one swarm, and whether the hive was sent an order."""

    sent = False

    def set(self, key: str, value: Any, nx: bool = False, **_kept: Any) -> None:
        if not (nx and key in self):
            self[key] = value

    def hexists(self, _key: str, _field: str) -> bool:
        return self.sent


def _key(*parts: str) -> str:
    return ":".join(parts)


def _agent() -> Any:
    from scripts.swarm.store import MASTER, AgentRecord

    seat, target = f"{MASTER}@{SLUG}", {"host_id": THERE}
    return AgentRecord(NAME, MASTER, MASTER, seat=seat, state="working", pane_id=PANE, runtime_target=target)


def _store() -> Any:
    store: Any = MagicMock(redis=_Keys())
    store.key.side_effect = _key
    store.config.return_value = SimpleNamespace(state="running")
    store.execution_registry.get.return_value = _agent()
    store.seats.occupant.return_value = SimpleNamespace(occupant=NAME)
    store.claimant.return_value = None
    return store


def _passes(names: list[str], minutes: tuple[int, ...], sent: bool = False) -> list[tuple[bool, int]]:
    """Whether each pass, ``minutes`` after the first, keeps the seat and how many orders its hive has by then, while
    that hive reports the processes ``names`` and no pane."""
    from scripts.gates import quiet
    from scripts.hive import orders, reports
    from scripts.swarm import lost_pane, operator_grace

    store, order = _store(), MagicMock(return_value=None)
    store.redis.sent = sent
    with ExitStack() as patched:
        for swapped in (
            patch.dict("os.environ", {"AGENTIHOOKS_MASTER_DOWN_MINUTES": "5", "SWARM_HIVE_ID": HERE}),
            patch.object(reports.Reports, "read", return_value={"names": names, "pane_ids": []}),
            patch.object(orders.Orders, "command_ack", return_value=None),
            patch.object(orders.Orders, "command", order),
            patch.object(quiet, "declared_wait", return_value=False),
            patch.object(operator_grace, "keeps", return_value=False),
        ):
            patched.enter_context(swapped)
        found = [lost_pane.away(store, SLUG, _agent(), NOW + minute * MINUTE_MS) for minute in minutes]
        kept = [(actions is not None, bool(actions)) for actions in found]
        return [(seat, sum(ordered for _, ordered in kept[: at + 1])) for at, (seat, _) in enumerate(kept)]


def _taken(calls: tuple[str, ...]) -> bool:
    """Whether the hive of the master reopens it for a resume order while its tool ``calls`` are open."""
    from scripts.gates import quiet
    from scripts.hive import orders
    from scripts.swarm import dead_resume, lost_pane, master_lock, operator_grace, reaper
    from scripts.swarm.health import activity

    order = orders.CommandOrder("probe", "resume", SLUG, NAME, pane_id=PANE)
    consumer = orders.Consumer(MagicMock(), THERE, MagicMock())
    consumer.store = _store()
    with ExitStack() as patched:
        for swapped in (
            patch.object(master_lock, "held", return_value=nullcontext("")),
            patch.object(reaper, "scratch_homes", return_value=[]),
            patch.object(activity, "open_calls", return_value=list(calls)),
            patch.object(quiet, "declared_wait", return_value=False),
            patch.object(operator_grace, "keeps", return_value=False),
            patch.object(lost_pane, "_carrying", return_value=1),
            patch.object(lost_pane, "orphan", return_value=SimpleNamespace(pid=1, start_time=1)),
            patch.object(lost_pane, "ended", return_value=True),
            patch.object(dead_resume, "resumable", return_value=True),
            patch.object(orders.Consumer, "_reopen", return_value=orders.Ack(orders.DONE, {})),
        ):
            patched.enter_context(swapped)
        return consumer.resume(order).status == orders.DONE


def resumed() -> bool:
    """Whether a master of another hive is held five minutes without its pane and then reopened by that hive."""
    held = _passes([NAME], (0, 4, 5)) == [(True, 0), (True, 0), (True, 1)]
    reopening = _passes(["probe-other"], (0,), sent=True) == [(True, 0)]
    freed = _passes(["probe-other"], (0,)) == [(False, 0)]
    return held and reopening and freed and _taken(()) and not _taken(("toolu_1",))
