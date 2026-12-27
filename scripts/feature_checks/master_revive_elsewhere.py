"""Live check that a master revive a slave asks on a host that does not lead the swarm waits as one request for the host
that does, whose pass spends one respawn on it, and that a reap pass cut by its deadline judges a finished agent first
and the agents it left over first in the next, asked of the installed code over a stand in store."""

from collections.abc import Callable
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, patch

SLUG = "probe"
FRONT, SLAVE_NAME = f"master@{SLUG}", "probe-slave"
LEADER, FOLLOWER = "probe-leader", "probe-follower"
NOW = 1_800_000_000_000
JUDGED_S, PASS_S = 10.0, 15.0
FINISHED, FIRST, SECOND, THIRD = "probe-planner", "probe-1", "probe-2", "probe-3"


class _Keys(dict[str, Any]):
    """The keys of one swarm, where one never written reads as empty."""

    def hset(self, key: str, field: str, value: str) -> None:
        self.setdefault(key, {})[field] = value

    def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.get(key, {}))

    def hdel(self, key: str, *fields: str) -> None:
        for field in fields:
            self.get(key, {}).pop(field, None)

    def hget(self, key: str, field: str) -> Any:
        return self.get(key, {}).get(field)

    def lrange(self, *_asked: Any) -> list[str]:
        return []

    def run_step(self, body: Callable[[Any], Any], _keys: Any) -> Any:
        return body(self)


def _key(*parts: str) -> str:
    return ":".join(parts)


def _store(agents: list[Any], config: Any = None) -> Any:
    store: Any = MagicMock(redis=_Keys())
    store.key.side_effect = _key
    store.agents.return_value = agents
    store.config.return_value = config
    return store


def _nothing(*_given: Any) -> Any:
    return []


def _handed_over() -> bool:
    """Whether two revives asked beside the leader leave one request and no respawn, and its two passes one respawn from
    the shared budget and no request."""
    from scripts.swarm import commands, seat_launch
    from scripts.swarm.health import night_watch
    from scripts.swarm.store import SLAVE, AgentRecord
    from scripts.swarm_v2 import master_fence, masters, revive_requests, slave_seats
    from scripts.tick.steps import masters as master_steps

    config: Any = SimpleNamespace(state="running")
    store = _store([AgentRecord(SLAVE_NAME, SLAVE, SLAVE, seat=f"slave@{SLUG}", state="working")], config)
    keys: _Keys = store.redis
    keys[_key(SLUG, "controller-host")] = LEADER
    runtime: Any = MagicMock()
    runtime.live_names.return_value = {SLAVE_NAME}

    def swapped(_client: Any, key: str, _expected: str, value: str) -> bool:
        keys[key] = value
        return True

    def waiting() -> list[str]:
        return list(keys.hgetall(_key(SLUG, revive_requests.KEY)))

    with (
        patch.object(commands, "hive_id", return_value=FOLLOWER),
        patch.object(master_fence, "retiring", return_value=set[str]()),
        patch.object(masters, "held", return_value={}),
        patch.object(night_watch, "swapped", swapped),
        patch.object(seat_launch, "reserved", return_value=set[str]()),
        patch.object(slave_seats, "_watch_masters", _nothing),
        patch.object(slave_seats, "_retire_orphans", _nothing),
        patch.object(master_steps, "revive_master", _nothing),
        patch.object(master_steps, "respawn_seat", return_value=["respawned"]) as respawn,
    ):
        answers = [slave_seats.revive_command(store, SLUG, SLAVE_NAME, None, NOW + at, runtime) for at in (0, 1)]
        asked = waiting() == [FRONT] and not respawn.called
        for at in (2, 3):
            slave_seats.run(SLUG, config, store, runtime, {}, NOW + at)
        spent = cast(Any, night_watch).read(store, SLUG).get("respawns")
    handed = [slave_seats.REVIVE_HANDED.format(master=FRONT, host=LEADER)]
    seats = [call.args[3] for call in respawn.call_args_list]
    return answers == [handed, handed] and asked and seats == ["master"] and spent == [NOW + 2] and not waiting()


def _judged() -> list[list[str]]:
    """The agents each of two reap passes judged, in order, where a pass has the time for two of the four."""
    from scripts.hub import owned_leases, reconciler
    from scripts.swarm import agent_reads, tick
    from scripts.swarm.store import AgentRecord
    from scripts.tick.deadline import Deadline
    from scripts.tick.steps import agents as agent_steps

    agents = [AgentRecord(name, "eng", name, state="working") for name in (FIRST, SECOND, THIRD)]
    agents.append(AgentRecord(FINISHED, "plan", FINISHED, state="finished"))
    judged: list[str] = []

    def live(_runtime: Any) -> set[str]:
        return {agent.name for agent in agents}

    def clock() -> float:
        return len(judged) * JUDGED_S

    def judge(_judging: Any, agent: AgentRecord) -> list[str]:
        judged.append(agent.name)
        return []

    def reap() -> list[str]:
        before = len(judged)
        deadline = Deadline(clock() + PASS_S, clock)
        cast(Any, agent_steps)._reap(SLUG, _store(agents), None, None, {}, NOW, deadline)
        return judged[before:]

    with (
        patch.object(agent_steps, "_LEFT", dict[str, set[str]]()),
        patch.object(agent_reads, "load", _nothing),
        patch.object(owned_leases, "renew", _nothing),
        patch.object(reconciler, "retry_stops", _nothing),
        patch.object(reconciler, "hub_started", _nothing),
        patch.object(reconciler, "admitted_agents", _nothing),
        patch.object(tick, "_live_names", live),
        patch.object(tick, "_reap_agent", judge),
    ):
        return [reap(), reap()]


def served() -> bool:
    """Whether the leader serves the revive of a slave on another host once, and the reap keeps its order."""
    return _handed_over() and _judged() == [[FINISHED, FIRST], [FINISHED, SECOND]]
