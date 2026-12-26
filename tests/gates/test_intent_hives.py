"""The intent verdict from the tick in the controller's home to the gate in the home of a hive, over one shared store."""

import io
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.gates import entry, intent, log, quiet
from scripts.gates.progress import Progress
from scripts.hive.orders import Consumer
from scripts.swarm import commands
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.tick.steps import host
from tests.gates.test_intent import PR, Ledger, Mail
from tests.store_double import StoreDouble, StoreServer

pytestmark = pytest.mark.unit
SLUG, ME, NEXT, HIVE, CONTROLLER = "demo", "engineer@100001-0001", "engineer@100001-0002", "hive-a", "controller"
URL, OTHER = "https://github.com/o/r/pull/9", "https://github.com/o/r/pull/10"
MERGE = f"gh pr merge {URL} --squash"
MIN = 60_000
TASK: dict[str, Any] = {
    "id": "t1",
    "phase": "p1",
    "title": "Carry it",
    "description": "Carry the verdict.",
    "state": "pr",
    "pr_url": URL,
    "claimed_by": ME,
}
PHASE = {"id": "p1", "title": "Gates", "description": "Judge the same everywhere."}


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> SimpleNamespace:
    """``acting`` moves this process to the controller or the hive, each with its own home and store client."""
    server = StoreServer()
    stores: dict[str, Any] = {name: RedisStore(StoreDouble(server)) for name in (CONTROLLER, HIVE)}
    stores[CONTROLLER].create(SwarmConfig(SLUG, ".", 1, 0))
    now = int(time.time() * 1000)
    agent = AgentRecord(ME, "eng", "t1", execution_id="run-1", hive=HIVE, started_at=now)
    found = SimpleNamespace(acting=CONTROLLER, stores=stores, listed=[agent], now=now, mode="coach", heads={URL: "aaa"})
    found.head_reads = []
    monkeypatch.setattr(RedisStore, "agents", lambda self, slug: found.listed)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / found.acting)
    monkeypatch.setattr(commands, "hive_id", lambda: found.acting)
    monkeypatch.setattr(entry.modes, "swarm_gates", lambda swarm, environ: {"intent": found.mode})
    monkeypatch.setattr(intent, "pr_head", lambda url: found.head_reads.append(url) or found.heads.get(url))
    monkeypatch.setattr(intent, "pr_merged", lambda url: False)
    monkeypatch.setattr(intent, "stamp_body", lambda *given: True)

    def doc(**changes: Any) -> dict[str, Any]:
        return {"overview": "Gates in code.", "phases": [PHASE], "tasks": [{**TASK, **changes}]}

    def tick(verdict: str = "fail", at: int = now, **changes: Any) -> None:
        """One intent step of the tick, its classifier answering ``verdict`` on the head GitHub shows."""
        found.acting = CONTROLLER

        def judge(*given: Any) -> None:
            intent.Check(
                SLUG,
                found.mode,
                at,
                Ledger(),
                Mail(),
                lambda url: {**PR, "head": found.heads[url]},
                lambda state: (verdict, "missing behaviour"),
            ).run(given[3])

        cli = SimpleNamespace(_intent_pass=judge, now_ms=lambda: at)
        state = {
            "inbox": None,
            "store": stores[CONTROLLER],
            "slug": SLUG,
            "ledger": None,
            host.JUDGING: {"doc": doc(**changes), "config": None},
        }
        host._intent_check(cli, state.__getitem__)  # pyright: ignore[reportPrivateUsage]

    def beat() -> None:
        found.acting = HIVE
        Consumer(stores[HIVE].redis, HIVE, Mock()).sync_workspaces(45)

    def call(command: str = MERGE, name: str = ME, task: str = "t1", where: str = HIVE) -> int:
        found.acting = where
        env = {**os.environ, "AGENTIHOOKS_SWARM": SLUG, "AGENTIHOOKS_AGENT_NAME": name, "AGENTIHOOKS_SWARM_TASK": task}
        given = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}})
        return entry.main(["intent"], io.StringIO(given), env)

    found.doc, found.tick, found.beat, found.call = doc, tick, beat, call
    return found


def observed() -> list[dict[str, Any]]:
    """The rows of the acting machine's gate log that name a refusal not made."""
    return [row for row in log.recent(SLUG) if row["kind"] == "observe"]


@pytest.mark.feature("intent-verdict-reaches-hives")
@pytest.mark.parametrize(
    "command",
    [
        MERGE,
        "gh pr merge 9",
        f"agentihooks swarm {SLUG} merge queue {URL}",
        f"agentihooks swarm {SLUG} ready handoff.md",
        f"agentihooks swarm {SLUG} done --pr {URL}",
    ],
)
def test_the_hive_records_the_call_a_fail_of_the_tick_would_refuse_and_lets_it_through(
    rig: SimpleNamespace, command: str
) -> None:
    rig.acting = HIVE
    intent.stamp(SLUG, "t1", URL, rig.doc(), "coach", rig.now - 10 * MIN)
    rig.tick()
    rig.beat()
    assert rig.call(command) == 0
    [row] = observed()
    assert (row["gate"], row["agent"], row["task"], row["tool"]) == ("intent", ME, "t1", "Bash")
    assert row["reason"].startswith(f"the tick's verdict would refuse {URL} at aaa: ")
    assert "missing behaviour" in row["reason"]


@pytest.mark.feature("intent-verdict-reaches-hives")
def test_an_enforcing_swarm_records_on_a_hive_too(rig: SimpleNamespace) -> None:
    rig.mode = "enforce"
    rig.tick()
    rig.beat()
    assert rig.call() == 0
    assert len(observed()) == 1


@pytest.mark.feature("intent-verdict-reaches-hives")
def test_a_fail_belongs_to_its_head_its_pull_request_and_its_task(rig: SimpleNamespace) -> None:
    rig.tick()
    rig.beat()
    assert rig.call(f"gh pr merge {OTHER}") == 0
    assert rig.call(task="t2") == 0
    rig.heads[URL] = "bbb"
    assert rig.call() == 0
    assert observed() == []
    rig.heads[URL] = "aaa"
    assert rig.call() == 0
    assert len(observed()) == 1


@pytest.mark.feature("intent-verdict-reaches-hives")
def test_the_hive_follows_the_tick_from_a_fail_to_a_pass(rig: SimpleNamespace) -> None:
    rig.tick()
    rig.beat()
    rig.heads[URL] = "bbb"
    rig.tick("pass", rig.now + MIN)
    rig.beat()
    rig.heads[URL] = "aaa"
    assert rig.call() == 0
    assert observed() == []


@pytest.mark.feature("intent-verdict-reaches-hives")
def test_a_fail_the_tick_no_longer_refuses_on_is_not_recorded(rig: SimpleNamespace) -> None:
    for turn, head in enumerate(("aaa", "bbb", "ccc")):
        rig.heads[URL] = head
        rig.tick(at=rig.now + turn * MIN)
    rig.beat()
    assert rig.call() == 0
    assert observed() == []


@pytest.mark.feature("intent-verdict-reaches-hives")
def test_a_late_pass_of_an_older_tick_never_replaces_the_newer_verdict(rig: SimpleNamespace) -> None:
    rig.tick()
    rig.heads[URL] = "bbb"
    rig.tick("pass", rig.now - MIN)
    rig.heads[URL] = "aaa"
    rig.beat()
    assert rig.call() == 0
    assert len(observed()) == 1


@pytest.mark.feature("intent-verdict-reaches-hives")
def test_a_late_beat_never_replaces_the_newer_copy(rig: SimpleNamespace) -> None:
    rig.tick("pass")
    redis = rig.stores[CONTROLLER].redis
    key = Progress(redis, SLUG).key(ME)
    older = redis.hget(key, "intent")
    rig.heads[URL] = "bbb"
    rig.tick(at=rig.now + MIN)
    rig.beat()
    redis.hset(key, "intent", older)
    rig.beat()
    assert rig.call() == 0
    assert len(observed()) == 1


@pytest.mark.feature("intent-verdict-reaches-hives")
def test_a_copy_no_beat_renews_records_nothing(rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    rig.tick()
    rig.beat()
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 190)
    assert rig.call() == 0
    assert observed() == []
    monkeypatch.setattr(time, "time", lambda: real() + 170)
    assert rig.call() == 0
    assert len(observed()) == 1


@pytest.mark.feature("intent-verdict-reaches-hives")
def test_the_next_agent_of_the_task_gets_the_verdict_of_the_one_before(rig: SimpleNamespace) -> None:
    rig.tick()
    rig.listed[:] = [AgentRecord(NEXT, "eng", "t1", execution_id="run-2", hive=HIVE, started_at=rig.now)]
    rig.tick(at=rig.now + MIN, claimed_by=NEXT)
    rig.beat()
    assert rig.call(name=NEXT) == 0
    assert [row["agent"] for row in observed()] == [NEXT]


@pytest.mark.feature("intent-verdict-reaches-hives")
def test_an_unchanged_verdict_is_written_to_the_store_once(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.tick()
    writes = Mock()
    monkeypatch.setattr(Progress, "judged", writes)
    rig.tick(at=rig.now + MIN)
    assert writes.call_count == 0


@pytest.mark.feature("intent-verdict-reaches-hives")
def test_a_call_that_merges_nothing_never_asks_github(rig: SimpleNamespace) -> None:
    rig.tick()
    rig.beat()
    rig.head_reads.clear()
    assert rig.call("git status") == 0
    assert rig.call("echo merge done ready") == 0
    assert (rig.head_reads, observed()) == ([], [])


@pytest.mark.feature("intent-verdict-reaches-hives")
def test_the_machine_of_the_tick_refuses_on_its_own_record_and_writes_no_second_row(rig: SimpleNamespace) -> None:
    rig.tick()
    quiet.deliver(rig.stores[CONTROLLER].redis, SLUG, {ME: "t1"}, rig.now)
    assert rig.call(where=CONTROLLER) == 2
    for turn, head in enumerate(("bbb", "ccc"), 1):
        rig.heads[URL] = head
        rig.tick(at=rig.now + turn * MIN)
    quiet.deliver(rig.stores[CONTROLLER].redis, SLUG, {ME: "t1"}, rig.now)
    assert rig.call(where=CONTROLLER) == 0
    assert [row for row in observed() if row["tool"]] == []


@pytest.mark.feature("intent-verdict-reaches-hives")
def test_a_split_pull_request_on_a_hive_is_judged_by_the_verdict_of_the_tick(rig: SimpleNamespace) -> None:
    halves = {"split": ["1-2", "3-4"], "split_pulls": [URL]}
    rig.acting = HIVE
    intent.stamp(SLUG, "t1", URL, rig.doc(**halves), "coach", rig.now - 10 * MIN)
    assert rig.call() == 2
    rig.tick("pass", **halves)
    rig.beat()
    assert rig.call() == 0
    rig.heads[URL] = "bbb"
    assert rig.call() == 2


@pytest.mark.feature("intent-verdict-reaches-hives")
def test_both_halves_of_a_split_task_keep_their_own_verdict_on_the_hive(rig: SimpleNamespace) -> None:
    halves = {"split": ["1-2", "3-4"], "split_pulls": [URL, OTHER]}
    rig.heads[OTHER] = "ccc"
    rig.acting = HIVE
    intent.stamp(SLUG, "t1", OTHER, rig.doc(**halves), "coach", rig.now - 10 * MIN)
    rig.tick("pass", **halves)
    rig.tick("fail", rig.now + MIN, **{**halves, "pr_url": OTHER})
    rig.beat()
    assert rig.call() == 0
    assert rig.call(f"gh pr merge {OTHER}") == 2
    assert "missing behaviour" in log.recent(SLUG)[-1]["reason"]
