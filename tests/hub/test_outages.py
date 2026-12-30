"""Watching when a hive's machine, or the hub's own, booted again after a power loss, and the one item each outage
leaves at the master seat of every swarm the hub serves."""

import json
from types import SimpleNamespace
from typing import Any, cast

import pytest

from scripts.events.config import BusConfig
from scripts.events.memory import open_bus
from scripts.hive import presence, registry
from scripts.hub import outages as outages_module
from scripts.hub.outages import Outages
from scripts.inbox.store import InboxStore
from scripts.swarm.store import RedisStore, SwarmConfig

pytestmark = pytest.mark.unit

T0 = 1_000_000
MACHINE_FIELDS = presence.machine_fields


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch):
    from tests.store_double import StoreDouble

    monkeypatch.setattr(outages_module.boot_clock, "read", lambda: None)
    monkeypatch.setattr(outages_module.boot_clock, "boot_id", lambda: "")
    store = RedisStore(StoreDouble())
    store.create(SwarmConfig("rig", "/repo", 1, 1))
    bus = cast(Any, open_bus(BusConfig(scoped=True)))
    now = [T0]
    for hive_id in ("hive-a", "hive-b", "hive-c"):
        registry.update(store.redis, hive_id, ["ui=no"])
    return SimpleNamespace(store=store, bus=bus, now=now, outages=Outages(bus, lambda: now[0], store=store))


def _presence(
    rig, hive_id: str, machine: str, boot_s: int, heartbeat_ms: int, boot_id: str = "", slug: str = "rig"
) -> None:
    state = rig.bus.for_swarm(slug).state(presence.BUCKET)
    value = json.dumps(
        {
            "heartbeat_ms": heartbeat_ms,
            "expires_ms": heartbeat_ms + presence.TTL_MS,
            "machine": machine,
            "booted_s": boot_s,
        }
        | ({"boot_id": boot_id} if boot_id else {})
    ).encode()
    entry = state.get(hive_id)
    if entry is None:
        state.create(hive_id, value)
    else:
        state.update(hive_id, value, entry.revision)


def _items(rig, slug: str = "rig"):
    return InboxStore(rig.store.redis).inbox(f"master@{slug}")


def _tick(rig, by: int = outages_module.POLL_MS) -> None:
    rig.now[0] += by
    rig.outages.poll()


def _boots(rig) -> dict[str, dict[str, Any]]:
    entry = rig.bus.state(outages_module.BUCKET).get(outages_module.INDEX)
    return json.loads(entry.value)["boots"] if entry else {}


def _silent(rig, monkeypatch: pytest.MonkeyPatch, *slugs: str) -> None:
    answered = rig.bus.for_swarm

    def for_swarm(slug: str) -> Any:
        if slug in slugs:
            raise TimeoutError("no answer in time")
        return answered(slug)

    monkeypatch.setattr(rig.bus, "for_swarm", for_swarm)


@pytest.mark.feature("outage-leaves-one-item-for-the-master")
def test_the_index_names_the_machine_and_boot_of_every_hive_that_beats_into_its_swarms_scope(rig, monkeypatch):
    monkeypatch.setattr(presence, "machine_fields", MACHINE_FIELDS)
    for hive_id, node in (("hive-a", "node-1"), ("hive-b", "node-2")):
        monkeypatch.setattr(outages_module.boot_clock, "read", lambda node=node: (node, 500))
        monkeypatch.setattr(outages_module.boot_clock, "boot_id", lambda node=node: f"boot-of-{node}")
        presence.beat(rig.bus.for_swarm("rig"), hive_id, T0 - 1_000)
    monkeypatch.setattr(outages_module.boot_clock, "read", lambda: None)
    rig.outages.poll()
    assert _boots(rig) == {
        "hive-a": {"machine": "node-1", "booted_s": 500, "boot_id": "boot-of-node-1"},
        "hive-b": {"machine": "node-2", "booted_s": 500, "boot_id": "boot-of-node-2"},
    }


@pytest.mark.feature("outage-leaves-one-item-for-the-master")
@pytest.mark.parametrize("newest", ["other", "rig"])
def test_a_hive_of_two_swarms_is_judged_by_its_newest_beat(rig, newest):
    rig.store.create(SwarmConfig("other", "/repo", 1, 1))
    older = "rig" if newest == "other" else "other"
    _presence(rig, "hive-a", "node-old", 100, T0 - 50_000, slug=older)
    _presence(rig, "hive-a", "node-new", 500, T0 - 1_000, slug=newest)
    rig.outages.poll()
    assert _boots(rig) == {"hive-a": {"machine": "node-new", "booted_s": 500, "boot_id": ""}}


@pytest.mark.feature("outage-leaves-one-item-for-the-master")
@pytest.mark.parametrize("silent", ["a-swarm", "z-swarm"])
def test_a_swarm_that_does_not_answer_is_left_out_with_its_reason_and_the_others_are_read(
    rig, monkeypatch, capsys, silent
):
    rig.store.create(SwarmConfig(silent, "/repo", 1, 1))
    _presence(rig, "hive-a", "node-1", 500, T0 - 1_000)
    _silent(rig, monkeypatch, silent)
    rig.outages.poll()
    assert _boots(rig)["hive-a"]["machine"] == "node-1"
    said = f"hub: outages read no beats of swarm {silent}; TimeoutError: no answer in time"
    assert said in capsys.readouterr().err


@pytest.mark.feature("outage-leaves-one-item-for-the-master")
def test_a_hive_of_a_swarm_that_is_being_restored_is_still_seen(rig):
    from scripts.swarm import restore_parts

    rig.store.redis.set(rig.store.key("rig", restore_parts.UNFINISHED), "")
    assert restore_parts.refusal(rig.store, "rig")
    _presence(rig, "hive-a", "node-1", 500, T0 - 1_000)
    rig.outages.poll()
    assert _boots(rig)["hive-a"]["machine"] == "node-1"


@pytest.mark.feature("outage-leaves-one-item-for-the-master")
def test_while_no_swarm_answers_the_poll_fails_and_an_open_outage_waits(rig, monkeypatch):
    _presence(rig, "hive-a", "node-1", 500, T0 - 1_000)
    _presence(rig, "hive-b", "node-1", 500, T0 - 1_000)
    rig.outages.poll()
    _presence(rig, "hive-a", "node-1", 900, T0 + 10_000)
    _tick(rig)
    before = rig.bus.state(outages_module.BUCKET).get(outages_module.INDEX)
    with monkeypatch.context() as patched:
        _silent(rig, patched, "rig")
        rig.now[0] = 900_000 + outages_module.WORK_AFTER_S * 1000
        with pytest.raises(TimeoutError, match="no answer in time"):
            rig.outages.poll()
    assert rig.bus.state(outages_module.BUCKET).get(outages_module.INDEX) == before
    assert _items(rig) == []
    _presence(rig, "hive-b", "node-1", 900, rig.now[0])
    _tick(rig)
    items = _items(rig)
    assert len(items) == 1 and items[0].fyi is True


@pytest.mark.feature("outage-leaves-one-item-for-the-master")
def test_a_first_poll_only_seeds_the_baseline_and_sends_nothing(rig):
    _presence(rig, "hive-a", "node-1", 500, T0 - 1_000)
    rig.outages.poll()
    assert _items(rig) == []


@pytest.mark.feature("outage-leaves-one-item-for-the-master")
def test_a_reboot_of_one_machine_opens_one_outage_and_closes_fyi_once_its_hive_beats_again(rig):
    _presence(rig, "hive-a", "node-1", 500, T0 - 1_000)
    rig.outages.poll()
    _presence(rig, "hive-a", "node-1", 900, T0 + 50_000)
    _tick(rig)
    items = _items(rig)
    assert len(items) == 1
    assert items[0].fyi is True
    assert "node-1" in items[0].text and "hive-a" in items[0].text
    assert "booted at" in items[0].text
    assert "beat again 150 seconds after its machine booted" in items[0].text
    assert outages_module.NO_REPAIR in items[0].text


@pytest.mark.feature("outage-leaves-one-item-for-the-master")
def test_two_machines_within_the_grouping_window_are_one_outage_and_one_item(rig):
    _presence(rig, "hive-a", "node-1", 500, T0 - 1_000)
    _presence(rig, "hive-b", "node-1", 500, T0 - 1_000)
    _presence(rig, "hive-c", "node-2", 500, T0 - 1_000)
    rig.outages.poll()

    _presence(rig, "hive-a", "node-1", 900, T0 + 10_000)
    _tick(rig)
    assert _items(rig) == []

    _presence(rig, "hive-c", "node-2", 900 + 300, T0 + 40_000)
    _tick(rig)
    assert _items(rig) == []

    _presence(rig, "hive-b", "node-1", 900, T0 + 60_000)
    _tick(rig)
    items = _items(rig)
    assert len(items) == 1
    assert items[0].fyi is True
    for name in ("node-1", "node-2", "hive-a", "hive-b", "hive-c"):
        assert name in items[0].text


@pytest.mark.feature("outage-leaves-one-item-for-the-master")
def test_a_hive_not_back_600_seconds_after_the_newest_boot_makes_it_a_work_item(rig):
    _presence(rig, "hive-a", "node-1", 500, T0 - 1_000)
    _presence(rig, "hive-b", "node-1", 500, T0 - 1_000)
    rig.outages.poll()

    _presence(rig, "hive-a", "node-1", 900, T0 + 10_000)
    _tick(rig)
    assert _items(rig) == []

    rig.now[0] = 900_000 + outages_module.WORK_AFTER_S * 1000
    rig.outages.poll()
    items = _items(rig)
    assert len(items) == 1
    assert items[0].fyi is False
    assert "hive-b" in items[0].text
    assert "is not back" in items[0].text


@pytest.mark.feature("outage-leaves-one-item-for-the-master")
def test_a_second_pass_a_restarted_hub_and_a_second_hub_send_nothing_again(rig):
    _presence(rig, "hive-a", "node-1", 500, T0 - 1_000)
    rig.outages.poll()
    _presence(rig, "hive-a", "node-1", 900, T0 + 10_000)
    _tick(rig)
    assert len(_items(rig)) == 1

    _tick(rig)
    assert len(_items(rig)) == 1

    second_hub = Outages(rig.bus, lambda: rig.now[0], store=rig.store)
    second_hub.poll()
    assert len(_items(rig)) == 1


@pytest.mark.feature("outage-leaves-one-item-for-the-master")
def test_a_hive_drained_before_the_outage_does_not_make_it_work(rig):
    _presence(rig, "hive-a", "node-1", 500, T0 - 1_000)
    _presence(rig, "hive-b", "node-1", 500, T0 - 1_000)
    registry.update(rig.store.redis, "hive-b", ["draining=yes"])
    rig.outages.poll()

    _presence(rig, "hive-a", "node-1", 900, T0 + 10_000)
    _tick(rig)
    items = _items(rig)
    assert len(items) == 1
    assert items[0].fyi is True
    assert "hive-b" not in items[0].text


@pytest.mark.feature("outage-leaves-one-item-for-the-master")
def test_a_hive_drained_mid_outage_drops_out_of_it(rig):
    _presence(rig, "hive-a", "node-1", 500, T0 - 1_000)
    _presence(rig, "hive-b", "node-1", 500, T0 - 1_000)
    rig.outages.poll()

    _presence(rig, "hive-a", "node-1", 900, T0 + 10_000)
    _tick(rig)
    assert _items(rig) == []

    registry.update(rig.store.redis, "hive-b", ["draining=yes"])
    _tick(rig)
    items = _items(rig)
    assert len(items) == 1
    assert items[0].fyi is True
    assert "hive-b" not in items[0].text


@pytest.mark.feature("outage-leaves-one-item-for-the-master")
def test_the_hubs_own_machine_rebooting_opens_an_outage_too(rig, monkeypatch):
    monkeypatch.setattr(outages_module.boot_clock, "read", lambda: ("hub-node", 500))
    rig.outages.poll()
    monkeypatch.setattr(outages_module.boot_clock, "read", lambda: ("hub-node", 900))
    _tick(rig)
    items = _items(rig)
    assert len(items) == 1
    assert items[0].fyi is True
    assert "hub-node" in items[0].text


@pytest.mark.feature("outage-leaves-one-item-for-the-master")
def test_the_workstations_hive_coming_back_alone_sends_an_fyi_item_like_any_one_machine_outage(rig):
    _presence(rig, "hive-a", "workstation", 500, T0 - 1_000)
    rig.outages.poll()
    _presence(rig, "hive-a", "workstation", 900, T0 + 5_000)
    _tick(rig)
    items = _items(rig)
    assert len(items) == 1
    assert items[0].fyi is True


@pytest.mark.feature("outage-leaves-one-item-for-the-master")
def test_the_keepers_fresh_repair_lines_are_quoted_in_the_item(rig, monkeypatch):
    from datetime import UTC, datetime

    new_boot_s = 900
    fresh_at = datetime.fromtimestamp(new_boot_s + 5, tz=UTC).isoformat()
    stale_at = datetime.fromtimestamp(new_boot_s - 100, tz=UTC).isoformat()
    lines = [
        {"at": fresh_at, "stream": "events", "step": "led", "details": "node-1"},
        {"at": stale_at, "stream": "old", "step": "stopped"},
    ]
    monkeypatch.setattr(outages_module, "read_keeper", lambda store: json.dumps(lines).encode())
    _presence(rig, "hive-a", "node-1", 500, T0 - 1_000)
    rig.outages.poll()
    _presence(rig, "hive-a", "node-1", new_boot_s, T0 + 5_000)
    _tick(rig)
    text = _items(rig)[0].text
    assert "Stream keeper: events led (node-1)." in text
    assert "old" not in text


@pytest.mark.feature("outage-leaves-one-item-for-the-master")
def test_the_keepers_absent_repair_lines_are_said_in_one_sentence(rig, monkeypatch):
    monkeypatch.setattr(outages_module, "read_keeper", lambda store: None)
    _presence(rig, "hive-a", "node-1", 500, T0 - 1_000)
    rig.outages.poll()
    _presence(rig, "hive-a", "node-1", 900, T0 + 5_000)
    _tick(rig)
    assert outages_module.NO_REPAIR in _items(rig)[0].text


@pytest.mark.feature("outage-leaves-one-item-for-the-master")
def test_a_failed_read_of_the_keepers_lines_never_fails_the_reactor(rig, monkeypatch):
    def failing(store):
        raise AttributeError("no records store on this double")

    monkeypatch.setattr(outages_module, "read_keeper", failing)
    _presence(rig, "hive-a", "node-1", 500, T0 - 1_000)
    rig.outages.poll()
    _presence(rig, "hive-a", "node-1", 900, T0 + 5_000)
    _tick(rig)
    assert outages_module.NO_REPAIR in _items(rig)[0].text


@pytest.mark.feature("outage-leaves-one-item-for-the-master")
def test_a_clock_set_back_sends_nothing(rig):
    _presence(rig, "hive-a", "node-1", 500, T0 - 1_000)
    rig.outages.poll()
    _presence(rig, "hive-a", "node-1", 900, T0 + 5_000)
    rig.now[0] = T0 - 500_000
    rig.outages.poll()
    assert _items(rig) == []


@pytest.mark.feature("outage-leaves-one-item-for-the-master")
def test_a_boot_second_that_decreases_is_ignored_even_once_the_poll_is_due(rig):
    _presence(rig, "hive-a", "node-1", 900, T0 - 1_000)
    rig.outages.poll()
    _presence(rig, "hive-a", "node-1", 500, T0 + 5_000)
    _tick(rig)
    assert _items(rig) == []


@pytest.mark.feature("outage-leaves-one-item-for-the-master")
def test_a_boot_second_that_a_step_of_the_clock_moved_is_the_same_boot_and_no_outage(rig):
    _presence(rig, "hive-a", "node-1", 500, T0 - 1_000, "boot-1")
    rig.outages.poll()
    _presence(rig, "hive-a", "node-1", 4_100, T0 + 5_000, "boot-1")
    _tick(rig)
    _tick(rig, outages_module.WORK_AFTER_S * 1000)
    assert _items(rig) == []


@pytest.mark.feature("outage-leaves-one-item-for-the-master")
def test_a_boot_the_kernel_names_anew_is_an_outage_though_its_clock_reads_an_earlier_second(rig):
    _presence(rig, "hive-a", "node-1", 900, T0 - 1_000, "boot-1")
    rig.outages.poll()
    _presence(rig, "hive-a", "node-1", 500, T0 + 5_000, "boot-2")
    _tick(rig)
    items = _items(rig)
    assert len(items) == 1 and "node-1" in items[0].text


@pytest.mark.feature("outage-leaves-one-item-for-the-master")
def test_a_hive_that_names_its_boot_for_the_first_time_opens_no_outage(rig):
    _presence(rig, "hive-a", "node-1", 500, T0 - 1_000)
    rig.outages.poll()
    _presence(rig, "hive-a", "node-1", 500, T0 + 5_000, "boot-1")
    _tick(rig)
    _presence(rig, "hive-a", "node-1", 800, T0 + 40_000, "boot-1")
    _tick(rig)
    assert _items(rig) == []


@pytest.mark.feature("outage-leaves-one-item-for-the-master")
def test_the_hubs_own_boot_is_told_apart_by_the_name_the_kernel_gave_it(rig, monkeypatch):
    monkeypatch.setattr(outages_module.boot_clock, "read", lambda: ("hub-node", 500))
    monkeypatch.setattr(outages_module.boot_clock, "boot_id", lambda: "boot-1")
    rig.outages.poll()
    monkeypatch.setattr(outages_module.boot_clock, "read", lambda: ("hub-node", 900))
    _tick(rig)
    assert _items(rig) == []
    monkeypatch.setattr(outages_module.boot_clock, "boot_id", lambda: "boot-2")
    _tick(rig)
    assert len(_items(rig)) == 1


@pytest.mark.feature("outage-leaves-one-item-for-the-master")
def test_a_hive_that_moved_to_another_machine_opens_no_outage_and_a_boot_of_that_machine_does(rig):
    _presence(rig, "hive-a", "node-1", 500, T0 - 1_000, "boot-1")
    rig.outages.poll()
    _presence(rig, "hive-a", "node-2", 900, T0 + 5_000, "boot-9")
    _tick(rig)
    assert _items(rig) == []
    _presence(rig, "hive-a", "node-2", 950, T0 + 40_000, "boot-10")
    _tick(rig)
    items = _items(rig)
    assert len(items) == 1 and "node-2" in items[0].text and "node-1" not in items[0].text
