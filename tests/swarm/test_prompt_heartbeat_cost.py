import json
import os
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Iterator
from pathlib import Path
from types import FrameType
from typing import Any

import pytest

from hooks import hook_manager
from hooks.context import swarm_heartbeat
from scripts.events import config as bus_config
from scripts.events import state
from scripts.events.config import BusConfig
from scripts.events.factory import open_bus
from scripts.hive import hive_state, scope
from scripts.inbox.record_client import StoreClient
from scripts.swarm import hook_redis, idle, name_state, typed_time
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from tests.events.nats_server import running
from tests.inbox.records_backend import opened

SLUG = "heartbeat-cost"
TARGET = "master@323133-1111"


@pytest.fixture
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with running(tmp_path_factory.mktemp("heartbeat-cost") / "nats") as found:
        yield found


def seed(
    monkeypatch: pytest.MonkeyPatch, client: Any, bus: Any, peers: int, aliased: bool, hive: bool, case: str
) -> str:
    names = bus.state(f"heartbeat-names-{case}")
    members = bus.state(f"heartbeat-members-{case}")
    credentials = bus.state(f"heartbeat-credentials-{case}")
    monkeypatch.setenv(state.BACKEND_ENV, "bus")
    monkeypatch.setattr(name_state, "_OPENED", {name_state.BUCKET: names})
    monkeypatch.setattr(hive_state, "_OPENED", {hive_state.RECORDS: members, hive_state.CREDENTIALS: credentials})
    identities = [f"peer-{number}" for number in range(peers)]
    members.create(hive_state.INDEX, json.dumps(identities).encode())
    for identity in identities:
        credentials.create(f"member.{identity}", json.dumps({"id": identity, "joined_at": 1}).encode())
    name = "heartbeat-fixture" if aliased else TARGET
    if aliased:
        names.create(name_state.state_key("alias", name), json.dumps(TARGET).encode())
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "hosted")
    monkeypatch.setenv("AGENTIHOOKS_SWARM", SLUG)
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", name)
    monkeypatch.setenv("HERDR_PANE_ID", "heartbeat-fixture")
    if hive:
        monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", identities[0])
        monkeypatch.setenv("AGENTIHOOKS_HIVE_URL", "http://isolated.invalid")
    else:
        monkeypatch.delenv("AGENTIHOOKS_HIVE_ID", raising=False)
        monkeypatch.delenv("AGENTIHOOKS_HIVE_URL", raising=False)
        monkeypatch.delenv("AGENTIHOOKS_HIVE_REDIS_URL", raising=False)
    store = RedisStore(client)
    store.create(SwarmConfig(SLUG, "/repo", max_eng=1, max_ci=0))
    store.put_agent(SLUG, AgentRecord(TARGET, "master", "heartbeat", state="working", harness="claude"))
    client.hset(store.key(SLUG, "hosts"), TARGET, "")
    return name


class Profile:
    def __init__(self) -> None:
        self.started: dict[int, tuple[str, float, float]] = {}
        self.rows: dict[str, list[float]] = defaultdict(lambda: [0, 0, 0])

    def trace(self, frame: FrameType, event: str, argument: Any) -> None:
        module = frame.f_globals.get("__name__", "")
        if not module.startswith(("hooks.", "scripts.")):
            return
        if event == "call":
            self.started[id(frame)] = (f"{module}.{frame.f_code.co_qualname}", time.perf_counter(), time.thread_time())
        elif event == "return" and (began := self.started.pop(id(frame), None)):
            name, wall, cpu = began
            row = self.rows[name]
            row[0] += 1
            row[1] += time.perf_counter() - wall
            row[2] += time.thread_time() - cpu


@pytest.mark.feature("prompt-heartbeat-attribution")
@pytest.mark.parametrize("hive", [False, True], ids=["root", "hive"])
@pytest.mark.parametrize("aliased", [False, True], ids=["canonical", "alias"])
@pytest.mark.parametrize("peers", [1, 4, 6, 24])
@pytest.mark.parametrize("pending", [False, True], ids=["ordinary", "keep-going"])
def test_claimed_prompt_heartbeat_records_its_cost_and_keeps_the_guard_values(
    monkeypatch: pytest.MonkeyPatch, url: str, peers: int, aliased: bool, hive: bool, pending: bool, tmp_path: Path
) -> None:
    case = f"{peers}-{'alias' if aliased else 'canonical'}-{'hive' if hive else 'root'}-{'keep' if pending else 'ordinary'}"
    monkeypatch.setenv(bus_config.BACKEND_ENV, "nats")
    monkeypatch.setenv(bus_config.URL_ENV, url)
    with opened(url, f"heartbeat-{case}") as client:
        bus = open_bus(BusConfig(backend="nats", url=url))
        try:
            name = seed(monkeypatch, client, bus, peers, aliased, hive, case)
            monkeypatch.setattr(hook_redis, "client", lambda environ=None: client)
            at = time.time_ns() // 1_000_000
            typed_time.keep(SLUG, name, at)
            if pending:
                typed_time.keep_word(SLUG, name, (at, idle.KEEP))
            swarm_heartbeat.keep_typed("keep going", now_ms=at, typed=True)
            counts: Counter[str] = Counter()
            one = StoreClient._one

            def counted(self: Any, call: Any) -> Any:
                counts[call[0]] += 1
                return one(self, call)

            errors: list[dict[str, Any]] = []
            original_log = hook_manager.log

            def logged(message: str, data: Any = None) -> None:
                if message == "swarm heartbeat failed":
                    errors.append(data)
                original_log(message, data)

            monkeypatch.setattr(hook_manager, "log", logged)
            monkeypatch.setattr(StoreClient, "_one", counted)
            profile = Profile()
            previous = sys.getprofile()
            wall, cpu = time.perf_counter(), time.thread_time()
            try:
                sys.setprofile(profile.trace)
                hook_manager._swarm_heartbeat("working", "keep going", session="heartbeat-fixture", typed=True)
            finally:
                sys.setprofile(previous)
            report = {
                "case": case,
                "wall_s": time.perf_counter() - wall,
                "cpu_s": time.thread_time() - cpu,
                "commands": dict(counts),
                "errors": errors,
                "functions": {
                    key: {"calls": int(value[0]), "wall_s": value[1], "cpu_s": value[2]}
                    for key, value in sorted(profile.rows.items(), key=lambda item: item[1][1], reverse=True)
                },
            }
            reports = Path(os.environ.get("PROOF_REPORT_DIR", str(tmp_path))) / "heartbeat-cost"
            reports.mkdir(parents=True, exist_ok=True)
            (reports / f"{case}.json").write_text(json.dumps(report, indent=2) + "\n")
            print(json.dumps({key: value for key, value in report.items() if key != "functions"}, sort_keys=True))
            assert not errors, errors
            prefix = f"{scope.root('peer-0' if hive else '')}:swarm"
            heartbeat = json.loads(client.get(idle.key(SLUG, "heartbeat", TARGET, prefix)))
            assert heartbeat["state"] == idle.WORKING
            assert heartbeat["at"] >= at
            assert int(client.get(idle.key(SLUG, "turn", TARGET, prefix))) == 1
            assert int(client.get(idle.key(SLUG, "turn-at", TARGET, prefix))) == at
            assert int(client.get(idle.key(SLUG, "prompt", TARGET, prefix))) == at
            expected_word = (at, idle.KEEP) if pending else idle.NO_WORD
            assert idle.said(client.get(idle.key(SLUG, "word", TARGET, prefix))) == expected_word
            if not hive:
                credentials = hive_state._OPENED[hive_state.CREDENTIALS]
                credentials.create("member.new-peer", json.dumps({"id": "new-peer", "joined_at": 1}).encode())
                members = hive_state._OPENED[hive_state.RECORDS]
                hive_state.amend(members, hive_state.INDEX, lambda current: [*current, "new-peer"])
                client.hset(RedisStore(client).key(SLUG, "hosts"), TARGET, "new-peer")
                hook_manager._swarm_heartbeat("working", "another prompt", session="heartbeat-fixture", typed=False)
                moved_prefix = f"{scope.root('new-peer')}:swarm"
                moved = json.loads(client.get(idle.key(SLUG, "heartbeat", TARGET, moved_prefix)))
                assert moved["state"] == idle.WORKING
                assert int(client.get(idle.key(SLUG, "turn", TARGET, moved_prefix))) == 1
            inventory = profile.rows.get("scripts.hive.auth.members", [0, 0, 0])
            assert inventory[0] <= (0 if hive else 1), report
        finally:
            bus.close()
