"""An operator set run window: each tick records elapsed and remaining, alerts the master before the cutoff, and at the
cutoff publishes the final state to the ledger and the watchdog; claims continue. Only swarm set writes the window, so
the tick never extends it."""

import hashlib
import json
from collections import Counter
from datetime import UTC, datetime
from typing import Any

from scripts.inbox import store as inbox_store
from scripts.inbox.seats import seat_address
from scripts.inbox.store import DuplicateItem
from scripts.swarm import capacity, doc_report, hash_pages
from scripts.swarm.store import MASTER, RedisStore, SwarmConfig, SwarmError
from scripts.swarm_ledger import ledger_notifications

MINUTE_MS = 60_000
ALERT_MINUTES = 30
KEY, SENDER = "run-window", "swarm"
START_KEY, MINUTES_KEY = "window-start", "window-minutes"
KEYS = (START_KEY, MINUTES_KEY)
MARKS = ("window", "elapsed_minutes", "remaining_minutes", "alerted", "published")
HELD = ("claimed", "pr")
UNSET = "unset"
SPOKEN = "%d %B %H:%M UTC"
BAD_START = "window-start takes now, off or a UTC time such as 2026-10-25T00:00:00Z"
BAD_MINUTES = "window-minutes takes a whole number of minutes above 0"
NEXT = "Claims continue; only swarm set changes the window."
ALERT = (
    "The run window on swarm {slug} ends at {end}, in {minutes}. At the cutoff the swarm publishes the final state to "
    "the ledger and the watchdog; claims continue. Only swarm set changes the window. Close this item once you have "
    "looked."
)
NOTICE = "Run window ended {end}. Full handoff: {watchdog}. Tasks: {counts}. In flight: {flying}. {next}"
FINAL = (
    "## Intent\nRun window on swarm {slug}, {start} to {end}.\n\n"
    "## Done\nTasks by state: {counts}.\n\n"
    "## Stopped at\nIn flight at the cutoff: {flying}.\n\n"
    "## Decisions and promises\nOnly swarm set changes the window.\n\n"
    "## Next\n{next}\n\n"
    "## Read first\n{read}\n\n"
    "<!-- handoff complete -->"
)


def setting(window: dict, key: str, value: str, now_ms: int) -> dict:
    if key == MINUTES_KEY:
        if not value.isdigit() or int(value) == 0:
            raise SwarmError(BAD_MINUTES)
        return {**window, "minutes": int(value)}
    if value == "off":
        return {}
    if value == "now":
        return {**window, "start_ms": now_ms}
    try:
        start = datetime.strptime(value, doc_report.STAMP).replace(tzinfo=UTC)
    except ValueError:
        raise SwarmError(BAD_START) from None
    return {**window, "start_ms": int(start.timestamp() * 1000)}


def reading(window: dict, key: str) -> str:
    if key == MINUTES_KEY:
        return str(window["minutes"]) if "minutes" in window else UNSET
    return doc_report.utc(window["start_ms"]) if "start_ms" in window else UNSET


def span(window: dict) -> tuple[int, int] | None:
    if "start_ms" not in window or "minutes" not in window:
        return None
    return window["start_ms"], window["start_ms"] + window["minutes"] * MINUTE_MS


def report(window: dict, now_ms: int) -> dict:
    bounds = span(window)
    if bounds is None:
        return {}
    start, end = bounds
    return {
        "start": doc_report.utc(start),
        "end": doc_report.utc(end),
        "elapsed_minutes": max(0, (now_ms - start) // MINUTE_MS),
        "remaining_minutes": max(0, (end - max(now_ms, start)) // MINUTE_MS),
    }


def step(slug: str, config: SwarmConfig, store: RedisStore, ledger: Any, doc: dict, now_ms: int) -> list[str]:
    bounds = span(config.window)
    if bounds is None or now_ms < bounds[0]:
        return []
    key, window = store.key(slug, KEY), json.dumps(bounds)
    marks = hash_pages.picked(store.redis, key, MARKS)
    if marks.get("window") != window:
        marks = {"window": window}
    progress = report(config.window, now_ms)
    marks.update(elapsed_minutes=progress["elapsed_minutes"], remaining_minutes=progress["remaining_minutes"])
    _save(store, key, marks)
    if now_ms < bounds[1]:
        if bounds[1] > now_ms + ALERT_MINUTES * MINUTE_MS or "alerted" in marks:
            return []
        told = _alert(slug, store, bounds, progress["remaining_minutes"])
        _save(store, key, marks, alerted=now_ms)
        return [told]
    if "published" in marks:
        return []
    rows = {row["id"]: row for row in doc.get("tasks") or []}
    published = _publish(slug, store, ledger, rows, bounds, config.watchdog_address)
    _save(store, key, marks, published=now_ms)
    return [published]


def in_flight(store, slug, rows: dict) -> list:
    return [
        agent
        for agent in store.agents(slug)
        if agent.lane in capacity.LANES
        and agent.state != "finished"
        and (rows.get(agent.task) or {}).get("state") in HELD
        and rows[agent.task].get("claimed_by") == agent.name
    ]


def final(slug: str, bounds: tuple[int, int], rows: dict, flying: list) -> str:
    """The Handoff v2 the watchdog receives at the cutoff, naming every agent in flight."""
    return FINAL.format(
        slug=slug,
        start=_spoken(bounds[0]),
        end=_spoken(bounds[1]),
        counts=_counts(rows),
        flying="; ".join(f"{a.name} on {a.task} {rows[a.task].get('title', '')}".strip() for a in flying) or "none",
        next=NEXT,
        read="\n".join(f"- ledger:{slug}/tasks/{a.task}" for a in flying) or "None",
    )


def notice(bounds: tuple[int, int], rows: dict, flying: list, watchdog: str = "") -> str:
    """The ledger notice at the cutoff, counting the agents in flight when naming them would not fit."""
    fields = {
        "end": _spoken(bounds[1]),
        "counts": _counts(rows),
        "next": NEXT,
        "watchdog": doc_report.address(watchdog),
    }
    text = NOTICE.format(flying=", ".join(f"{a.name} on {a.task}" for a in flying) or "none", **fields)
    if len(text) <= ledger_notifications.TEXT_KEPT:
        return text
    return NOTICE.format(flying=_count(len(flying), "agent"), **fields)


def _counts(rows) -> str:
    counts = Counter(row.get("state") for row in rows.values())
    return ", ".join(f"{count} {state}" for state, count in sorted(counts.items())) or "none"


def _spoken(at_ms: int) -> str:
    return datetime.fromtimestamp(at_ms / 1000, UTC).strftime(SPOKEN)


def _alert(slug: str, store: RedisStore, bounds: tuple[int, int], minutes: int) -> str:
    master, end = seat_address(slug, MASTER), _spoken(bounds[1])
    text = ALERT.format(slug=slug, end=end, minutes=_count(minutes, "minute"))
    _send_once(store, master, text, f"{slug}:{KEY}:alert:{_ref(bounds)}")
    return f"run window: told {master} it ends at {end}"


def _publish(slug: str, store: RedisStore, ledger: Any, rows: dict, bounds: tuple[int, int], watchdog: str) -> str:
    flying = in_flight(store, slug, rows)
    _send_once(
        store,
        doc_report.address(watchdog),
        final(slug, bounds, rows, flying),
        f"{slug}:{KEY}:final:{_ref(bounds)}",
    )
    ledger.notify(slug, notice(bounds, rows, flying, watchdog))
    return "run window: published the final state to the ledger and the watchdog"


def _send_once(store: RedisStore, address: str, text: str, ref: str, task: str = "") -> None:
    try:
        inbox_store.InboxStore(store.redis).send(SENDER, address, text, ref=ref, task=task, item_id=_item_id(ref))
    except DuplicateItem:
        pass


def _item_id(ref: str) -> str:
    return hashlib.sha256(ref.encode()).hexdigest()[:12]


def _ref(bounds) -> str:
    return f"{bounds[0]}-{bounds[1]}"


def _count(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def _save(store, key, marks, **stamp):
    marks.update(stamp)
    pipe = store.redis.pipeline()
    pipe.delete(key)
    pipe.hset(key, mapping=marks)
    pipe.execute()
