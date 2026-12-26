"""Answers quota refresh requests queued from the ledger page, probed as they land by whoever hears the wake first."""

import json
import os
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from scripts.routing.slots import account_key
from scripts.scheduler.service import revision
from scripts.swarm import commands
from scripts.swarm.store import PREFIX, RedisStore, SwarmError

if TYPE_CHECKING:
    from scripts.swarm.capacity import Account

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
    """Store the page's answer to a quota refresh: every account of the last capacity decision, each with the newest
    figures of the hive reports in the store and of this process. Before the first decision there is nothing to answer
    with."""
    from scripts.swarm import capacity, quota_view

    decision = capacity.read(store, slug)
    if not decision:
        return
    environ = dict(os.environ)
    hives = capacity.hive_accounts(store)(environ, now, refresh=False)
    newest: dict[tuple[str, str], tuple[float, Account]] = {}
    for row in hives + capacity.accounts(environ, now, refresh=False):
        key = (row.harness, account_key(row.name))
        if row.observed_at is not None and (key not in newest or row.observed_at > newest[key][0]):
            newest[key] = (row.observed_at, row)
    accounts = [_newer(row, newest.get((row["harness"], account_key(row["name"])))) for row in decision["accounts"]]
    answered = {**decision, "accounts": accounts, "observed_at": int(now * 1000)}
    _keep_page(store, slug, quota_view.legacy_page(answered))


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


def _newer(decided: dict[str, Any], read: "tuple[float, Account] | None") -> dict[str, Any]:
    """The decided row with the figures of a newer reading; its state, cap and sessions stay as decided."""
    if read is None or read[0] <= (decided.get("observed_at") or 0):
        return decided
    account = read[1]
    return {
        **decided,
        "five_left": account.five_left,
        "week_left": account.week_left,
        "five_resets_at": account.five_resets_at,
        "week_resets_at": account.week_resets_at,
        "observed_at": account.observed_at,
    }


def answer(store: RedisStore, slug: str, execute: Callable[[str, dict], str]) -> list[str]:
    return commands.answer(store, slug, commands.hive_id(), COMMAND, lambda row: execute(slug, row))


def fresher(published: dict[str, Any] | None, probed: dict[str, Any] | None) -> dict[str, Any] | None:
    """The page built last, when both hold rows and say when they were built. Otherwise the newer reading; a probed_at
    tie favours whichever carries more account rows, so a probe that observed nothing can never drop a published page's
    accounts for an equally timestamped, emptier one."""
    if probed is None:
        return published
    if published is None:
        return probed
    if all(page.get("rows") and page.get("built_at") is not None for page in (published, probed)):
        return probed if probed["built_at"] >= published["built_at"] else published
    probed_at, published_at = probed.get("probed_at") or 0, published.get("probed_at") or 0
    if probed_at != published_at:
        return probed if probed_at > published_at else published
    return probed if len(probed.get("rows") or []) >= len(published.get("rows") or []) else published


def latest(store: RedisStore, slug: str, published: dict[str, Any] | None) -> dict[str, Any] | None:
    client: Any = store.redis
    raw = client.get(page_key(store, slug))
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
