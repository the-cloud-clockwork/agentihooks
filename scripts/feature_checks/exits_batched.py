"""Live check that the installed exits sweep makes as many store requests over eight live agents, each with open mail at its
seat, as over one."""

import json
from typing import Any
from unittest.mock import MagicMock, Mock, patch

SWARM, OLD, NOTICE = "probe", "old", "notice"


def _agents(count: int) -> dict[str, Any]:
    """The live agent of each of that many seats."""
    from scripts.swarm import naming
    from scripts.swarm.store import AgentRecord

    names = [naming.build("engineer", "abc123", number) for number in range(1, count + 1)]
    seats = [f"{naming.seat_label('eng', number)}@{SWARM}" for number in range(1, count + 1)]
    return {
        seat: AgentRecord(name, "eng", "now", execution_id=name, seat=seat, hive=SWARM)
        for name, seat in zip(names, seats, strict=True)
    }


class _Store:
    """The answers of a store whose every seat holds a message its live agent took for an earlier task and a notice the
    swarm sent that agent."""

    def __init__(self, agents: dict[str, Any]) -> None:
        self.agents = agents
        self.rows: set[str] = set()

    def answer(self, command: str, key: str) -> Any:
        last = key.rpartition(":")[2]
        kind, _, seat = last.partition("/")
        if command == "smembers":
            return set(self.agents) if key.endswith(":swept") else set[str]()
        if command == "hgetall":
            self.rows.add(last)
            if last in self.agents:
                return {"occupant": self.agents[last].name, "generation": "1"}
            return self._message(kind, seat) if seat else {}
        if command == "lrange":
            [name] = [agent.name for held, agent in self.agents.items() if held in key.replace("/", ":").split(":")]
            return [json.dumps({"by": name, "state": "read", "occupant": name, "at": 0})]
        if command == "zrange":
            return [f"{OLD}/{last}", f"{NOTICE}/{last}"] if last in self.agents else []
        return 1 if command == "sismember" else 2 * (last in self.agents)

    def _message(self, kind: str, seat: str) -> dict[str, str]:
        about = {"ref": f"{SWARM}:overrun:now"} if kind == NOTICE else {"task": "earlier"}
        sender = "swarm" if kind == NOTICE else "operator"
        row = {"id": f"{kind}/{seat}", "sender": sender, "address": seat, "text": "probe", "state": "read"}
        return {**row, **about, "created_at": "1", "updated_at": "1"}

    def fields(self, key: str, names: list[str]) -> list[str | None]:
        rows = {agent.name: json.dumps(agent.row()) for agent in self.agents.values()}
        return [rows.get(name) for name in names]


def _requests(count: int) -> int:
    """The requests of a sweep over that many busy seats, less than 0 when it read only some of their mail."""
    from scripts.hive import scope
    from scripts.inbox import exits
    from scripts.inbox.store import InboxStore
    from scripts.swarm import name_state
    from scripts.swarm.store import RedisStore

    def pipeline(**options: Any) -> Any:
        pipe: Any = MagicMock()

        def answers() -> list[Any]:
            return [held.answer(command, args[0]) for command, args, _ in pipe.method_calls[:-1]]

        pipe.__enter__.return_value = pipe
        pipe.configure_mock(**{"execute.side_effect": answers})
        return pipe

    def smembers(key: str) -> set[str]:
        found: set[str] = held.answer("smembers", key)
        return found

    def unset(keys: list[str]) -> list[None]:
        return [None] * len(keys)

    held = _Store(_agents(count))
    client: Any = MagicMock()
    client.configure_mock(
        **{
            "pipeline.side_effect": pipeline,
            "smembers.side_effect": smembers,
            "hmget.side_effect": held.fields,
            "mget.side_effect": unset,
        }
    )
    names: Any = Mock(watch_key=SWARM, get_many=Mock(side_effect=unset), get=Mock(return_value=None))
    store: Any = RedisStore(client)
    sweeps: Any = exits
    with (
        patch.object(scope, "member", return_value=SWARM),
        patch.object(name_state, "shared_store", return_value=names),
        patch.object(store, "agents", return_value=list(held.agents.values())) as listed,
    ):
        sweeps.sweep(InboxStore(client), SWARM, store, dict[str, Any])
    mail = {f"{kind}/{seat}" for kind in (OLD, NOTICE) for seat in held.agents}
    whole = held.rows >= mail | set(held.agents)
    return len(client.mock_calls) + len(names.mock_calls) + listed.call_count if whole else -count


def batched_reads() -> bool:
    return _requests(8) == _requests(1)
