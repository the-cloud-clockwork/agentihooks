import json
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm import cli, lease, master_drill, master_tick_launch, tick
from scripts.swarm.store import SwarmError
from tests.swarm import test_master_drill as master_drills
from tests.swarm import test_night_watch_drill as watch_drills
from tests.swarm.client_class import client_class

MASTER_TICK_SPAWN = True
pytestmark = pytest.mark.unit
master_rig = master_drills.rig
watch_rig = watch_drills.rig


def ended_children(monkeypatch: pytest.MonkeyPatch, home: Any, store: Any) -> list[dict[str, Any]]:
    asked: list[dict[str, Any]] = []

    def spawn(argv: list[str], **kwargs: Any) -> SimpleNamespace:
        reserved = master_tick_launch.key(store, argv[4])
        asked.append(json.loads(store.redis.get(reserved)))
        store.redis.delete(reserved)
        return SimpleNamespace(pid=4321)

    process = master_tick_launch.subprocess
    monkeypatch.setattr(master_tick_launch, "SWARM_HOME", home)
    monkeypatch.setattr(
        master_tick_launch, "subprocess", SimpleNamespace(Popen=spawn, DEVNULL=process.DEVNULL, STDOUT=process.STDOUT)
    )
    return asked


def late_children(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    children: list[Any] = []

    def start(slug: str, config: Any, store: Any, runtime: Any, at: int, forced: bool = False) -> list[str]:
        reserved = master_tick_launch.key(store, slug)
        store.redis.set(reserved, "reserved")
        children.append(lambda: (tick._master(slug, config, store, runtime, at, forced), store.redis.delete(reserved)))
        return ["started detached master launch 1"]

    waited = SimpleNamespace(monotonic=lambda: 0.0, sleep=lambda seconds: children.pop()())
    monkeypatch.setattr(master_tick_launch, "start", start)
    monkeypatch.setattr(master_tick_launch, "time", waited)
    return children


@pytest.mark.feature("master-drill")
def test_the_drill_waits_for_the_detached_launch_of_a_pass_before_it_looks_for_the_successor(
    master_rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    children = late_children(monkeypatch)
    record = master_drill.run(master_drills.drill(master_rig))
    found = master_drills.successor(master_rig)
    assert (record["seated_minute"], record["successor"], record["recovered"]) == (10, found.name, True)
    assert children == []


@pytest.mark.feature("swarm-night-watch-drill")
def test_the_drill_waits_for_the_detached_launch_of_its_pass_before_it_reads_the_seat(
    watch_rig: dict[str, Any], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    children = late_children(monkeypatch)
    watch_drills.drill(watch_rig["store"], watch_drills.SCRATCH)
    stored = json.loads(capsys.readouterr().out)
    assert stored["recovered"] is True and watch_rig["started"] == [(watch_drills.SCRATCH, watch_drills.NOW)]
    assert children == []


@pytest.mark.feature("master-drill")
def test_the_master_drill_command_starts_its_detached_launch_on_the_epoch_of_the_lease_it_holds(
    master_rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    slug, store = master_drills.SCRATCH, master_rig.store
    asked = ended_children(monkeypatch, tmp_path / "swarm-home", store)
    monkeypatch.setattr("scripts.swarm.ledger_client.LedgerClient", client_class(master_rig.ledger))
    monkeypatch.setattr("scripts.swarm_v2.runtime.routed.routed", lambda **kwargs: master_rig.runtime)
    monkeypatch.setattr(cli, "now_ms", lambda: master_drills.NOW)
    args = cli.build_parser().parse_args([slug, "master-drill"])
    args.handler(store, args)
    held = lease.current(store, slug)
    assert held is not None and asked
    assert {(launch["epoch"], launch["forced"], launch["deployment"]) for launch in asked} == {
        (held.epoch, True, "local")
    }


@pytest.mark.feature("swarm-night-watch-drill")
def test_the_night_watch_drill_command_starts_its_detached_launch_on_the_epoch_of_the_lease_it_holds(
    watch_rig: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    slug, store = watch_drills.SCRATCH, watch_rig["store"]
    asked = ended_children(monkeypatch, tmp_path / "swarm-home", store)
    watch_drills.drill(store, slug)
    held = lease.current(store, slug)
    assert held is not None and asked
    assert {(launch["epoch"], launch["forced"], launch["deployment"]) for launch in asked} == {
        (held.epoch, True, "local")
    }


@pytest.mark.feature("swarm-night-watch-drill")
def test_a_drill_of_a_swarm_another_hive_leads_is_refused_before_any_pass(
    watch_rig: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    slug, store = watch_drills.SCRATCH, watch_rig["store"]
    asked = ended_children(monkeypatch, tmp_path / "swarm-home", store)
    assert lease.acquire(store, slug, "another-hive") is not None
    with pytest.raises(SwarmError, match="another hive leads"):
        watch_drills.drill(store, slug)
    assert asked == [] and watch_rig["ledger"].alerts == []
