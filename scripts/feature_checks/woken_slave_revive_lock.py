"""Live check that a master revive refused by a running tick pass waits as one request that the next pass spends one
respawn on, and that bringing the last master back by hand holds the master launch lock while it opens and is refused
while another starter holds it, asked of the installed code over a stand in store."""

from collections.abc import Generator
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, patch

from scripts.feature_checks import master_revive_elsewhere

SLUG = "probe"
FRONT, SLAVE_NAME, LAST_NAME = f"master@{SLUG}", "probe-slave", "probe-master"
NOW = 1_800_000_000_000
REFUSED = "another starter holds the lock"


def _nothing(*_given: Any) -> Any:
    return []


def _kept() -> bool:
    """Whether a revive the running pass refuses leaves one request and no respawn, and two passes one respawn."""
    from scripts.swarm import lease, seat_launch
    from scripts.swarm.health import night_watch
    from scripts.swarm.store import SLAVE, AgentRecord
    from scripts.swarm_v2 import master_fence, masters, revive_requests, slave_seats
    from scripts.tick.steps import masters as master_steps

    config: Any = SimpleNamespace(state="running")
    slave = AgentRecord(SLAVE_NAME, SLAVE, SLAVE, seat=f"slave@{SLUG}", state="working")
    store: Any = cast(Any, master_revive_elsewhere)._store([slave], config)
    runtime: Any = MagicMock()
    runtime.live_names.return_value = {SLAVE_NAME}

    def swapped(_client: Any, key: str, _expected: str, value: str) -> bool:
        store.redis[key] = value
        return True

    def waiting() -> list[str]:
        return list(store.redis.hgetall(store.key(SLUG, revive_requests.KEY)))

    with (
        patch.object(lease, "led_elsewhere", return_value=""),
        patch.object(master_fence, "retiring", return_value=set[str]()),
        patch.object(masters, "held", return_value={}),
        patch.object(night_watch, "swapped", swapped),
        patch.object(seat_launch, "reserved", return_value=set[str]()),
        patch.object(slave_seats, "_watch_masters", _nothing),
        patch.object(slave_seats, "_retire_orphans", _nothing),
        patch.object(master_steps, "revive_master", _nothing),
        patch.object(master_steps, "respawn_seat", return_value=["respawned"]) as respawn,
    ):
        slave_seats.revive_command(store, SLUG, SLAVE_NAME, None, NOW, runtime)
        asked = waiting() == [FRONT] and not respawn.called
        for at in (1, 2):
            slave_seats.run(SLUG, config, store, runtime, {}, NOW + at)
    return asked and respawn.call_count == 1 and not waiting()


def _hand_start(refusal: str) -> list[str]:
    """What bringing the last master back does, in order, where the launch lock answers ``refusal``."""
    from scripts.swarm import master_launch, master_lock, master_move
    from scripts.swarm.store import MASTER, AgentRecord, SwarmError

    done: list[str] = []
    last = master_launch.Previous(AgentRecord(LAST_NAME, MASTER, MASTER, seat=FRONT), NOW)

    @contextmanager
    def held(*_given: Any) -> Generator[str]:
        done.append("locked")
        yield refusal
        done.append("released")

    def resume(*_given: Any) -> Any:
        done.append("resumed")
        return master_launch.Launched(LAST_NAME, "", FRONT, master_launch.LAST)

    runtime: Any = MagicMock()
    runtime.live_names.return_value = set[str]()
    with (
        patch.object(master_lock, "held", held),
        patch.object(master_move, "restored", return_value=nullcontext()),
        patch.object(master_launch, "_previous", return_value=last),
        patch.object(master_launch, "_why", return_value=""),
        patch.object(master_launch, "_front_doors", _nothing),
        patch.object(master_launch, "_starting_leads", _nothing),
        patch.object(master_launch, "_on_master_hive", _nothing),
        patch.object(master_launch, "_resume", resume),
    ):
        try:
            master_launch.up(MagicMock(), SLUG, runtime, NOW, master_launch.LAST, str, _nothing)
        except SwarmError as error:
            done.append(str(error))
    return done


def kept_and_locked() -> bool:
    """Whether a refused revive is kept for the next pass and the hand start takes the launch lock."""
    opened, refused = _hand_start(""), _hand_start(REFUSED)
    return _kept() and opened == ["locked", "resumed", "released"] and refused == ["locked", REFUSED]
