"""Live check that the installed hooks around a tool call and the stop check read the agent rows they need by name, played
over a swarm of two agents held in memory that notes each read of the whole list."""

import os
from collections.abc import Iterable
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import MagicMock, Mock, patch

if TYPE_CHECKING:
    from scripts.swarm.store import AgentRecord

SLUG, HIVE, SESSION, ACCOUNT = "probe", "hive", "session", "held"
WORKER, MASTER = "engineer@abcdef-0001", "master@abcdef-0001"
SEAT = f"master@{SLUG}"


class _Swarm:
    """The rows of one swarm, which counts the reads of the whole list."""

    def __init__(self, *rows: "AgentRecord") -> None:
        self.rows = rows
        self.redis = MagicMock()
        self.redis.hget.return_value = None
        self.whole = 0

    def slugs(self) -> list[str]:
        return [SLUG]

    def agents(self, slug: str) -> "list[AgentRecord]":
        self.whole += 1
        return [*self.rows]

    def agents_named(self, slug: str, names: Iterable[str]) -> "list[AgentRecord]":
        wanted = {*names}
        return [row for row in self.rows if row.name in wanted]


def by_name() -> bool:
    """Whether the hook after a tool retries the report of its own agent, the hook before one closes the account of the
    live master and the stop check finds the agent that stops, with the whole list never read."""
    from scripts.swarm.store import AgentRecord

    worker = AgentRecord(WORKER, "eng", "task", hive=HIVE, harness="claude", state="finished")
    master = AgentRecord(MASTER, "master", "master", seat=SEAT, harness="claude", account=ACCOUNT)
    swarm = _Swarm(worker, master)
    answers = [_after_a_tool(swarm) == worker, _before_a_tool(swarm) == frozenset({ACCOUNT}), _stopped(swarm) == worker]
    return all(answers) and swarm.whole == 0


def _after_a_tool(swarm: _Swarm) -> object:
    """The agent whose join report the hook after a tool hands to the ledger retry."""
    from hooks.context import hive_join
    from scripts.hive import join_report
    from scripts.swarm import store as stores

    named = {"AGENTIHOOKS_SWARM": SLUG, "AGENTIHOOKS_AGENT_NAME": WORKER, "AGENTIHOOKS_HIVE_ID": HIVE}
    retried = Mock()
    with (
        patch.dict(os.environ, named),
        patch.object(stores, "connect", return_value=swarm),
        patch.object(join_report, "read", return_value={"session_id": SESSION}),
        patch.object(join_report, "retry_ledger", retried),
    ):
        cast(Any, hive_join).run({"session_id": SESSION}, "tool")
    return retried.call_args.args[1] if retried.called else None


def _before_a_tool(swarm: _Swarm) -> frozenset[str]:
    """The accounts the hook before a tool closes to workers."""
    from scripts.inbox.seats import Occupancy
    from scripts.routing import master_account, reservation
    from scripts.swarm import store as stores
    from scripts.swarm_v2 import masters

    def occupants(addresses: Iterable[str]) -> dict[str, Occupancy]:
        return {address: Occupancy(MASTER, 1) for address in addresses}

    def held(redis: Any, slug: str, agents: "list[AgentRecord]") -> dict[str, str]:
        return {agent.seat: agent.name for agent in agents if agent.seat}

    registry = SimpleNamespace(swarm_seats=Mock(return_value=[SEAT]), occupants=occupants)
    with (
        patch.object(stores, "connect", return_value=swarm),
        patch.object(masters, "SeatRegistry", return_value=registry),
        patch.object(masters, "held", held),
        patch.object(master_account, "load_logins", return_value=()),
    ):
        gate = reservation.slot_gate("claude", {})
    return gate.accounts if gate.answered else frozenset()


def _stopped(swarm: Any) -> object:
    """The agent the stop check blocks, None unless it also sees that agent parked and with no handoff of its task."""
    from scripts.gates import claim_stop
    from scripts.gates.base import Who
    from scripts.swarm import cli

    who, blocked = Who(WORKER, SLUG, "eng", "another"), Mock()
    with patch.object(cli, "block_agent", blocked):
        claim_stop.block_task(swarm, None, who, "why")
    told = claim_stop.parked_by(swarm, who, {"parked_on": "t"}) and not claim_stop.accepted_handoff(swarm, who)
    return blocked.call_args.args[2] if told else None
