"""The scale preview and the plain swarm status name each hive as the page does, and JSON output keeps its id."""

import json
import time
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.hive import registry
from scripts.hub import exit_holds
from scripts.swarm import capacity, cli, commands, master_refusals, status, tick
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from tests.swarm.test_tick import FakeLedger

pytestmark = pytest.mark.unit

CODED = "06db8fa06259f56a"
PLAIN = "0e6c139894bc3d24"
IDS = (CODED, PLAIN, "root")
NO_READING = "missing telemetry: no fresh headroom reading"
HOST = f"hive admission room across root, {CODED}, {PLAIN}"
HOST_LINE = "host room 6: hive admission room across hive-k7m2, hive-jr63, unnamed hive"
ADMISSION = [
    f"hive-jr63  admission room 0  {NO_READING}",
    f"unnamed hive  admission room 0  {NO_READING}",
    f"hive-k7m2  admission room 0  {NO_READING}",
    f"binding limit hive admission, room 0: hive-jr63 {NO_READING}; unnamed hive {NO_READING}; hive-k7m2 {NO_READING}",
]


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> RedisStore:
    """A swarm whose stored host room names three live hives, two with a name and one without."""
    from tests.store_double import StoreDouble

    client: Any = StoreDouble()
    held = RedisStore(client)
    held.create(SwarmConfig("sw", "/repo", max_eng=4, max_ci=0, max_plan=0))
    decision = {
        "configured": {"eng": 4},
        "effective": {"eng": 4},
        "reason": "accounts are open",
        "accounts": [],
        "at": 0,
        "host": {"room": 6, "reason": HOST, "limit": "hive admission", "held": False, "granted_at": 1},
    }
    client.set(held.key("sw", "quota-capacity"), json.dumps(decision))
    registry.update(client, CODED, ["name=hive-jr63"])
    registry.update(client, PLAIN, ["ephemeral=no"])
    registry.update(client, "root", ["name=hive-k7m2"])
    now = int(time.time() * 1000)
    for hive in IDS:
        registry.beat(client, hive, {"heartbeat_at": now, "beat_at": now})

    def no_accounts(env: dict[str, str], now: float, refresh: bool = True) -> list[Any]:
        return []

    monkeypatch.setattr(capacity, "accounts", no_accounts)
    monkeypatch.setattr(cli, "LedgerClient", lambda: FakeLedger([]))
    monkeypatch.setattr(commands, "hive_id", lambda: "")
    return held


def preview(store: RedisStore, capsys: pytest.CaptureFixture[str], as_json: bool) -> str:
    asked: Any = SimpleNamespace(slug="sw", fixture=None, json=as_json)
    cli.cmd_autoscale(store, asked)
    return capsys.readouterr().out


@pytest.mark.feature("hive-names-on-page")
def test_the_scale_preview_names_each_hive_in_its_room_its_lines_and_its_binding_limit(
    store: RedisStore, capsys: pytest.CaptureFixture[str]
) -> None:
    out = preview(store, capsys, as_json=False)
    assert HOST_LINE in out.splitlines()
    assert out.splitlines()[-4:] == ADMISSION
    assert not [hive for hive in IDS if hive in out]


@pytest.mark.feature("hive-names-on-page")
def test_the_scale_preview_in_json_keeps_the_id_of_each_hive(
    store: RedisStore, capsys: pytest.CaptureFixture[str]
) -> None:
    shown = json.loads(preview(store, capsys, as_json=True))
    assert [row["hive"] for row in shown["hive_admission"]] == list(IDS)
    assert shown["host"]["reason"] == HOST


@pytest.mark.feature("hive-names-on-page")
def test_the_status_names_each_hive_in_its_lines_and_its_agent_rows(
    store: RedisStore, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    agents = [
        store.start_execution(
            "sw", AgentRecord(store.next_name("sw", "eng", slot), "eng", f"t{slot}", seat=f"eng-{slot}@sw", hive=hive)
        )
        for slot, hive in enumerate((*IDS, ""), start=1)
    ]

    def live(runtime: Any) -> set[str]:
        return {agent.name for agent in agents}

    monkeypatch.setattr(status.HerdrRuntime, "live_names", live)
    exit_holds.note(store, "sw", agents[2], "open redis outage", int(time.time() * 1000))
    refusal = f"no hive has room: {CODED} cpu: load high; root ram: low"
    master_refusals.record(store, "sw", "master@sw", refusal, int(time.time() * 1000))
    store.redis.set(store.key("sw", tick.SPAWN_HOLD), f"host room 6, 6 spawned since it was granted: {HOST}")
    cli.cmd_status(store, SimpleNamespace(slug="sw", json=False))
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert [line for line in lines if line.endswith("no hive has room: hive-jr63 cpu: load high; hive-k7m2 ram: low")]
    assert f"host room 6, 6 spawned since it was granted: {HOST_LINE.removeprefix('host room 6: ')}" in lines
    assert HOST_LINE in lines
    assert [line for line in lines if line in ADMISSION] == ADMISSION
    assert [line for line in lines if line.startswith("exit held") and "  hive-k7m2  open redis outage  " in line]
    start = next(number for number, line in enumerate(lines) if line.startswith("Agent\t"))
    head, *rows = [line.split("\t") for line in lines[start : start + 5]]
    column = head.index("Hive")
    assert {row[0]: row[column] for row in rows} == dict(
        zip([agent.name for agent in agents], ["hive-jr63", "unnamed hive", "hive-k7m2", "-"], strict=True)
    )
    assert not [hive for hive in IDS if hive in out]
