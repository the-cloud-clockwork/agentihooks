import json
from contextlib import closing
from dataclasses import replace
from typing import Any, cast
from unittest.mock import Mock, patch

from scripts import seat_priority as p
from scripts.events.bus import Bus
from scripts.events.config import BusConfig
from scripts.events.memory import open_bus
from scripts.feature_checks import preempt_spares_pushed_work
from scripts.hive import account_slots, admission, names, registry
from scripts.hub import seat_recovery
from scripts.inbox import bus as inbox_bus
from scripts.inbox import record_bell
from scripts.inbox.store import InboxStore
from scripts.swarm import fresh_proof, local_slots, naming
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig


def _identity(slug: str, kind: str, number: int) -> p.Request:
    name = naming.build(kind, "a1b2c3", number)
    return p.Request(f"{slug}/{name}", naming.LANES[kind], kind)


def _store(register: bool = True) -> tuple[RedisStore, str, str]:
    lab = cast(Any, fresh_proof)
    store = RedisStore(lab._lab_client(lab._LabRecords()))
    slug = str(
        cast(Any, naming).proof_slug(
            {
                "AGENTIHOOKS_AGENT_NAME": naming.build("engineer", "a1b2c3", 1),
                "AGENTIHOOKS_SWARM_TASK": "seat-priority",
            }
        )
    )
    store.create(SwarmConfig(slug, "/probe", 4, 2))
    hive = names.fresh(set())
    if register:
        registry.register(store.redis, hive, hive, ["/probe"])
        registry.beat(store.redis, hive, {"max_agents": 2})
    return store, slug, hive


def _class_order() -> bool:
    _, slug, hive = _store()
    kinds = ("master", "expert", "slave", "engineer")
    resources = (f"hive:{hive}", f"slots:{hive}", f"swarm:{slug}", "account:claude:probe")
    for resource in resources:
        for index, kind in enumerate(kinds):
            request = _identity(slug, kind, 1)
            if p.decide(request, p.Room(resource, 0, 0)).allowed:
                return False
            for other, waiting in enumerate(kinds):
                wait = p.Wait(_identity(slug, waiting, 2), 1, "no place")
                allowed = p.decide(request, p.Room(resource, 1, 0, waits=(wait,))).allowed
                if allowed != (index <= other or waiting == "expert"):
                    return False
    return True


def _hive() -> bool:
    store, slug, hive = _store()
    first = _identity(slug, "engineer", 1)
    second = _identity(slug, "engineer", 2)
    master = _identity(slug, "master", 1)
    p.remember(store.redis, f"hive:{hive}", master, "no place")
    if admission.reserve(store.redis, hive, first, 2) != (True, 0):
        return False
    if admission.reserve(store.redis, hive, first, 2) != (True, 1):
        return False
    if admission.reserve(store.redis, hive, second, 2)[0]:
        return False
    successor = replace(first, member=_identity(slug, "engineer", 3).member, owner=first.identity)
    if admission.reserve_successor(store.redis, hive, successor, 1, first.member) is not None:
        return False
    held = admission.reserve_successor(store.redis, hive, successor, 2, first.member)
    if held is None:
        return False
    admission.restore(store.redis, held)
    if not admission.reserve(store.redis, hive, master, 2)[0]:
        return False
    if admission.reserve(store.redis, hive, _identity(slug, "master", 2), 2)[0]:
        return False
    admission.release(store.redis, hive, first.member)
    admission.release(store.redis, hive, master.member)
    finished = AgentRecord(naming.build("expert", "a1b2c3", 1), "expert", "", state="finished", hive=hive)
    if admission.physical_room(store.redis, hive, {slug: [finished]}, None) != 2:
        return False
    elsewhere = replace(master, hive=names.fresh({hive}))
    return not admission.reserve(store.redis, hive, elsewhere, 2)[0]


def _local() -> bool:
    store, slug, hive = _store()
    first = _identity(slug, "engineer", 1)
    second = _identity(slug, "engineer", 2)
    master = _identity(slug, "master", 1)
    p.remember(store.redis, f"slots:{hive}", master, "no place")
    with patch.object(local_slots, "live", return_value=set()):
        if local_slots.claim(store, hive, slug, first.identity, first, 2) != 0:
            return False
        if local_slots.claim(store, hive, slug, first.identity, first, 2) != 0:
            return False
        return local_slots.claim(store, hive, slug, second.identity, second, 2) >= 2


def _account() -> bool:
    _, slug, hive = _store()
    other = names.fresh({hive})
    account = naming.seat_label("expert", 1)
    report: dict[str, Any] = {"slots": [{"harness": "claude", "account": account, "cap": 1}], "sessions": {}}
    with closing(open_bus(BusConfig(backend="memory", scoped=True))) as events:
        bus = cast(Bus, events)
        first = account_slots.Slots(bus, hive, lambda: report, lambda: 1000)
        second = account_slots.Slots(bus, other, lambda: report, lambda: 1000)
        old = _identity(slug, "engineer", 1)
        high = _identity(slug, "master", 1)
        lower = _identity(slug, "engineer", 2)
        if first.take(old.member, "claude", account, priority=old) != account:
            return False
        if first.take(high.member, "claude", account, priority=high) is not None:
            return False
        first.release(old.member, "claude", account)
        if second.take(lower.member, "claude", account, priority=lower) is not None:
            return False
        if first.take(high.member, "claude", account, priority=high) != account:
            return False
        if first.take(high.member, "claude", account, priority=high) != account:
            return False
        cast(Any, first).heartbeat({"slots": [], "sessions": {}}, {high.member: {"pane": {"state": "exited"}}})
        return second.take(lower.member, "claude", account, priority=lower) == account


def _notice() -> bool:
    store, slug, hive = _store(register=False)
    request = _identity(slug, "expert", 1)
    p.remember(store.redis, f"hive:{hive}", request, "the refusing line")
    raw = store.redis.hget(p.key(f"hive:{hive}"), request.identity)
    since = json.loads(raw)["since"]
    inbox = InboxStore(store.redis)
    address = f"{naming.seat_label('master', 1)}@{slug}"
    bucket = Mock(accounts=Mock(return_value=[]))
    with patch.object(inbox_bus, "publish"), patch.object(record_bell, "publish"):
        seat_recovery.run(store, [slug], since + 119999, bucket, lambda: True)
        if inbox.open_items(address):
            return False
        seat_recovery.run(store, [slug], since + 120000, bucket, lambda: True)
        seat_recovery.run(store, [slug], since + 120001, bucket, lambda: True)
        found = inbox.open_items(address)
    return len(found) == 1 and "the refusing line" in found[0].text and "expert" in found[0].text


def check() -> bool:
    return _class_order() and _hive() and _local() and _account() and _notice() and preempt_spares_pushed_work.spared()
