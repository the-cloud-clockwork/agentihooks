"""A beat of a hive reads the join reports of its running agents, however many launches ended before."""

import json
from pathlib import Path
from typing import Any

import pytest

from scripts.hive import join_report
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from tests.events.nats_server import running
from tests.hive.test_join_report import passing
from tests.inbox.records_backend import opened

ENDED, MESSAGES = 1200, 120
HIVE, SLUG = "worker", "sw"


def _agents(store: RedisStore) -> list[AgentRecord]:
    store.create(SwarmConfig(SLUG, "repo", 8, 0))
    found: list[AgentRecord] = []
    for seat in range(1, 4):
        agent = AgentRecord(store.next_name(SLUG, "eng"), "eng", "task", hive=HIVE, seat=f"eng-{seat}@{SLUG}")
        found.append(store.start_execution(SLUG, agent))
        store.put_agent(SLUG, found[-1])
    return found


def _ended(number: int, at: int) -> dict[str, Any]:
    return join_report.graded(
        {
            "agent": f"engineer@{number}",
            "slug": SLUG,
            "task": "task",
            "execution_id": f"exe-{number:020x}",
            "generation": 1,
            "session_id": f"session {number}",
            "started_at": at,
            "heartbeat_at": at,
            "ended_at": at,
            "exit_reason": "logout",
            "status": "ended",
            "checks": passing(),
            "context": {"home": f"/home/worker/.agentihooks/homes/{number}"},
        }
    )


@pytest.mark.feature("hive-beat-reads-open-join-reports")
def test_a_beat_receives_no_message_per_ended_join_report(tmp_path: Path) -> None:
    with running(tmp_path / "nats") as url, opened(url, "joins") as client:
        store = RedisStore(client)
        at = client.store.records.now_ms()
        agents = _agents(store)
        rows = [_ended(number, at - number * 1000) for number in range(ENDED)]
        client.hset(join_report.key(HIVE), mapping={row["execution_id"]: json.dumps(row) for row in rows})
        for agent in agents:
            join_report.start(client, SLUG, agent, f"session {agent.name}", passing(), {}, at)
        join_report.heartbeat(client, HIVE, at + 1)
        received = client.store.records.bus._nc.stats
        before = received["in_msgs"]
        join_report.heartbeat(client, HIVE, at + 2)
        assert received["in_msgs"] - before < MESSAGES
        assert {report["agent"] for report in join_report.live(client, HIVE)} == {agent.name for agent in agents}
        recent = AgentRecord(
            rows[1]["agent"], "eng", "task", hive=HIVE, execution_id=rows[1]["execution_id"], generation=1
        )
        assert join_report.read(client, recent) == rows[1]
