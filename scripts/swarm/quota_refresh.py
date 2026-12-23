"""Answers quota refresh requests queued from the ledger page, probed as they land by whoever hears the wake first."""

import json
import os
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from scripts.scheduler.service import revision
from scripts.swarm import commands
from scripts.swarm.store import PREFIX, RedisStore, SwarmError

ROOT = Path(__file__).resolve().parents[2]
COMMAND = "quota"
WAKE = f"{PREFIX}:quota-refresh"
WAIT_S = 30
RETRY_S = 5
PAGE_TTL_S = 300
PROBE_S = 60


def request(store: RedisStore, slug: str) -> dict:
    row = commands.submit(store, slug, COMMAND, [])
    store.redis.publish(WAKE, slug)
    return row


def page_key(store: RedisStore, slug: str) -> str:
    return store.key(slug, "quota-page")


def store_page(store: RedisStore, slug: str, now: float) -> None:
    """Store the page's answer to a quota refresh: every account of the last capacity decision, each with its newer
    reading where this process has one. Before the first decision there is nothing to answer with."""
    from scripts.swarm import capacity, quota_view

    decision = capacity.read(store, slug)
    if not decision:
        return
    read = {
        (row.harness, row.name): capacity.record(row)
        for row in capacity.accounts(dict(os.environ), now, refresh=False)
        if row.observed_at is not None
    }
    accounts = [_newer(row, read.get((row["harness"], row["name"]))) for row in decision["accounts"]]
    _keep_page(store, slug, quota_view.legacy_page({**decision, "accounts": accounts}))


def store_decided_page(store: RedisStore, slug: str) -> None:
    """Store the last capacity decision as the answer, unless a newer answer is stored. It reads no account, so a
    controller pass can afford it."""
    from scripts.swarm import capacity, quota_view

    decision = capacity.read(store, slug)
    if not decision:
        return
    page = quota_view.legacy_page(decision)
    if latest(store, slug, page) is page:
        _keep_page(store, slug, page)


def _keep_page(store: RedisStore, slug: str, page: dict[str, Any]) -> None:
    client: Any = store.redis
    client.set(page_key(store, slug), json.dumps(page), ex=PAGE_TTL_S)


def _newer(decided: dict[str, Any], read: dict[str, Any] | None) -> dict[str, Any]:
    return read if read is not None and read["observed_at"] > (decided.get("observed_at") or 0) else decided


def answer(store: RedisStore, slug: str, execute: Callable[[str, dict], str]) -> list[str]:
    return commands.answer(store, slug, commands.hive_id(), COMMAND, lambda row: execute(slug, row))


def fresher(published: dict | None, probed: dict | None) -> dict | None:
    """The newer of the two pages; a probed_at tie favours whichever carries more account rows, so a probe that
    observed nothing can never drop a published page's accounts for an equally timestamped, emptier one."""
    if probed is None:
        return published
    if published is None:
        return probed
    probed_at, published_at = probed.get("probed_at") or 0, published.get("probed_at") or 0
    if probed_at != published_at:
        return probed if probed_at > published_at else published
    return probed if len(probed.get("rows") or []) >= len(published.get("rows") or []) else published


def latest(store: RedisStore, slug: str, published: dict | None) -> dict | None:
    raw = store.redis.get(page_key(store, slug))
    return fresher(published, json.loads(raw) if raw else None)


def answer_all(store: RedisStore, execute: Callable[[str, dict], str]) -> list[str]:
    lines = []
    for slug in store.slugs():
        try:
            lines += [f"{slug}: {action}" for action in answer(store, slug, execute)]
        except SwarmError as exc:
            lines.append(f"{slug}: {exc}")
    for line in lines:
        print(line, flush=True)
    return lines


def probe(environ: dict[str, str], now: float) -> list[str]:
    """Probe every stale quota reading so the tick pass reads fresh caches, logging one line per probe."""
    from scripts.swarm import capacity

    line = f"quota probe read {len(capacity.probe(environ, now))} accounts"
    print(line, flush=True)
    return [line]


def probe_due(prober: Callable[[], object], due: float, now: float) -> float:
    """Run ``prober`` once ``due`` has passed and return when the next probe is due."""
    if now < due:
        return due
    prober()
    return now + PROBE_S


def moved(loaded: str) -> bool:
    """Whether the checkout this prober runs from moved off the revision it started on."""
    current = revision(ROOT)
    if not current or current == loaded:
        return False
    print(
        f"the quota prober restarts on the new code: the checkout moved from {loaded} to {current}",
        file=sys.stderr,
        flush=True,
    )
    return True


def run(store: RedisStore, execute: Callable[[str, dict], str], wait_s: float, prober: Callable[[], object]) -> None:
    """Probe and answer until the checkout moves; the service then starts this again on the new code."""
    pubsub = store.redis.pubsub()
    pubsub.subscribe(WAKE)
    due = 0.0
    loaded = revision(ROOT)
    while not moved(loaded):
        due = probe_due(prober, due, time.monotonic())
        pubsub.get_message(timeout=min(wait_s, max(0.0, due - time.monotonic())))
        answer_all(store, execute)


def listen(store: RedisStore, execute: Callable[[str, dict], str], stop: threading.Event) -> None:
    """Answer requests as they land, beside a controller's passes, until ``stop`` is set. Any failure is reported and
    the listener subscribes again, so it never ends the controller and never stays deaf."""
    while not stop.is_set():
        try:
            client: Any = store.redis
            with client.pubsub() as pubsub:
                pubsub.subscribe(WAKE)
                while not stop.is_set():
                    answer_all(store, execute)
                    pubsub.get_message(timeout=WAIT_S)
        except Exception as exc:
            print(f"quota refresh listener, trying again in {RETRY_S}s: {exc}", file=sys.stderr, flush=True)
            stop.wait(RETRY_S)
