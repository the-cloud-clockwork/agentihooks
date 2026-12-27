"""Status read by a hive member measures the quiet time of its own agents only, and the controller's reading keeps all."""

import time
from typing import Any
from unittest.mock import patch

import pytest

from scripts.feature_checks import status_quiet_member
from scripts.gates.progress import Progress
from scripts.hive import auth, scope
from scripts.swarm import fresh_proof
from scripts.swarm.status import findings
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from tests.store_double import StoreDouble

pytestmark = pytest.mark.unit

SLUG, OWN, OTHER = "sw", "m1", "m2"
MINUTE_MS = 60_000


def as_member(patched: pytest.MonkeyPatch, member: str) -> None:
    patched.setenv("AGENTIHOOKS_DEPLOYMENT", "compose")
    patched.setenv("AGENTIHOOKS_HIVE_ID", member)
    patched.setenv("AGENTIHOOKS_HIVE_REDIS_URL", "rediss://hive.example:6380/0")


class Swarm:
    """Two joined hives and the agents placed on them, each with its claimed task."""

    def __init__(self) -> None:
        self.store = RedisStore(StoreDouble())
        self.store.create(SwarmConfig(SLUG, "/repo", 3, 0))
        self.tasks: list[dict[str, Any]] = []
        for member in (OWN, OTHER):
            self.store.redis.hset(f"{auth.PREFIX}:member:{member}", mapping={"name": member, "ledger": "digest"})
            self.store.redis.sadd(auth.INDEX, member)

    def agent(self, task: str, hive: str, age: int, pushed: int | None = None) -> None:
        """An agent started ``age`` minutes ago whose hive recorded a push ``pushed`` minutes ago, or none."""
        now, name = int(time.time() * 1000), self.store.next_name(SLUG, "eng")
        began, seat = now - age * MINUTE_MS, f"eng-{len(self.tasks) + 1}@{SLUG}"
        self.store.start_execution(SLUG, AgentRecord(name, "eng", task, seat=seat, hive=hive, started_at=began))
        self.tasks.append({"id": task, "title": task, "state": "claimed", "claimed_by": name})
        if pushed is not None:
            with pytest.MonkeyPatch.context() as patched:
                as_member(patched, hive)
                Progress(self.store.redis, SLUG).outcome(name, "push", now - pushed * MINUTE_MS)

    def stale(self) -> dict[str, str]:
        """The task of each stale claim status names, with the line status prints for it."""
        found = findings(self.store, SLUG, self.store.config(SLUG), self.tasks, [])
        return {row["subject"]: row["summary"] for row in found if row["kind"] == "stale claim"}


@pytest.fixture
def swarm() -> Swarm:
    made = Swarm()
    made.agent("own-quiet", OWN, age=90, pushed=40)
    made.agent("own-pushed", OWN, age=90, pushed=5)
    made.agent("other-pushed", OTHER, age=46, pushed=5)
    made.agent("other-quiet", OTHER, age=50)
    made.agent("no-hive-pushed", "", age=46, pushed=5)
    made.agent("no-hive-quiet", "", age=50)
    return made


@pytest.mark.feature("status-quiet-member")
def test_a_member_names_no_stale_claim_for_an_agent_of_another_hive(
    swarm: Swarm, monkeypatch: pytest.MonkeyPatch
) -> None:
    as_member(monkeypatch, OWN)
    assert list(swarm.stale()) == ["own-quiet"]


@pytest.mark.feature("status-quiet-member")
def test_a_member_measures_its_own_agent_from_its_last_push(swarm: Swarm, monkeypatch: pytest.MonkeyPatch) -> None:
    as_member(monkeypatch, OWN)
    assert "no progress for 40 minutes" in swarm.stale()["own-quiet"]


@pytest.mark.feature("status-quiet-member")
def test_the_controller_still_counts_the_quiet_agents_of_every_hive(swarm: Swarm) -> None:
    assert sorted(swarm.stale()) == ["no-hive-quiet", "other-quiet", "own-quiet"]


@pytest.mark.feature("status-quiet-member")
def test_the_live_check_fails_once_a_member_measures_agents_it_finds_no_marks_of() -> None:
    assert fresh_proof.CHECKS["status-quiet-member"] is status_quiet_member.own_only
    assert status_quiet_member.own_only()
    with patch.object(scope, "found_here", lambda redis, slug, agents: agents):
        assert not status_quiet_member.own_only()
