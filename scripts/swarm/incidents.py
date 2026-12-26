from __future__ import annotations

import json
import os
import socket
import sys
from collections.abc import Mapping
from typing import TYPE_CHECKING
from uuid import uuid4

from scripts.inbox.store import InboxStore
from scripts.swarm import push
from scripts.swarm.store import PREFIX

PRESSURE_OFF_KEY = "host-pressure-off"

if TYPE_CHECKING:
    from scripts.inbox.record_client import StoreClient, StorePipeline
    from scripts.swarm.store import RedisStore


def key(kind: str) -> str:
    return f"{PREFIX}:host:{socket.gethostname()}:incident:{kind}"


def step(redis: StoreClient, kind: str, bad: bool) -> str:
    root = key(kind)

    def change(pipe: StorePipeline) -> str:
        held = pipe.hgetall(root)
        active = held.get("active") == "1"
        field, other = ("bad", "good") if bad else ("good", "bad")
        count = int(held.get(field, 0)) + 1
        updates = {field: count, other: 0}
        event = ""
        if count >= 2 and bad != active:
            updates["active"] = int(bad)
            if bad:
                updates["generation"] = int(held.get("generation", 0)) + 1
            event = "raised" if bad else "resolved"
        pipe.multi()
        pipe.hset(root, mapping=updates)
        if event:
            pipe.rpush(f"{root}:outbox", event)
        return event

    return redis.transaction(change, root, value_from_callable=True)


def deliver(redis: StoreClient, kind: str, raised: str, resolved: str) -> None:
    root = key(kind)
    token = str(uuid4())
    lock_key = f"{root}:delivery"
    if not redis.set(lock_key, token, nx=True, px=30_000):
        return
    try:
        event = redis.lindex(f"{root}:outbox", 0)
        text = (
            json.loads(event)["text"] if event and event.startswith("{") else raised if event == "raised" else resolved
        )
        if event and push.send("critical" if kind == "ledger" else "alerts", text):
            redis.lpop(f"{root}:outbox")
    finally:

        def release(pipe: StorePipeline) -> None:
            if pipe.get(lock_key) == token:
                pipe.multi()
                pipe.delete(lock_key)

        redis.transaction(release, lock_key)


def mail(redis: StoreClient, kind: str, address: str, text: str, resolved: bool = False) -> bool:
    root = key(kind)
    mail_key = f"{root}:mail:{address}"
    field = "resolved" if resolved else "raised"

    def claim(pipe: StorePipeline) -> bool:
        generation, active = pipe.hmget(root, "generation", "active")
        generation = generation or "0"
        held = pipe.hgetall(mail_key)
        if not resolved and active != "1":
            return False
        if resolved and held.get("raised") != generation:
            return False
        if held.get(field) == generation:
            return False
        pipe.multi()
        pipe.hset(mail_key, field, generation)
        return True

    if not redis.transaction(claim, root, mail_key, value_from_callable=True):
        return False
    InboxStore(redis).send("swarm", address, text, fyi=resolved)
    return True


def host_pressure(store: RedisStore, slug: str, environ: Mapping[str, str] = os.environ) -> list[str]:
    from scripts.storage.errors import StoreError
    from scripts.swarm import host_budget, ledger_probe

    try:
        if host_budget.deployed(environ):
            store.redis.set(store.key(slug, PRESSURE_OFF_KEY), host_budget.PRESSURE_OFF)
            return []
        store.redis.delete(store.key(slug, PRESSURE_OFF_KEY))
        sample = host_budget.read_host()
        if sample is None:
            return []
        marks = host_budget.thresholds(store.config(slug))
        bad = sample.load1 / sample.cpus > marks.load_high or sample.available_mb < marks.memory_per_agent_mb
        step(store.redis, "pressure", bad)
        raised = "Host pressure: load is above the high mark or memory is below one agent share."
        resolved = "Host pressure resolved: load and available memory are within the host budget."
        deliver(store.redis, "pressure", raised, resolved)
        active = store.redis.hget(key("pressure"), "active") == "1"
        if mail(
            store.redis,
            "pressure",
            ledger_probe.master_address(store, slug),
            raised if active else resolved,
            not active,
        ):
            return ["raised the host pressure alert" if active else "cleared the host pressure alert"]
        return []
    except (OSError, StoreError):
        print("host pressure check unavailable", file=sys.stderr)
        return []


def status_lines(store: RedisStore, slug: str) -> list[str]:
    off = store.redis.get(store.key(slug, PRESSURE_OFF_KEY))
    return [off] if off else []
