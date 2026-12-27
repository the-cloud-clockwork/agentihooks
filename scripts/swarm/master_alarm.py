"""A failed master launch, told once per outage: the linked Doctor master gets the exact error and every live agent
one notice to keep working without the master. A master that binds ends the outage."""

import json
from typing import Any

from scripts.doctor.priming import TEMPLATE
from scripts.inbox.seats import seat_address
from scripts.inbox.store import InboxStore
from scripts.swarm.store import MASTER, RedisStore

KEY = "master-alarm"
SENDER = "swarm"
DOCTOR = (
    "The master of swarm {slug} failed to start: {error}. Its live agents are told to keep working their own tasks "
    "without it. Find the cause and fix it in code."
)
REFUSED = "A master seat of swarm {slug} failed to start: {error}. Find the cause and fix it in code."
NOTICE = (
    "The master of swarm {slug} is down: its launch failed with {error}. Keep working your own task through to "
    'merge, send each question to the front door inbox with agentihooks msg send master@{slug} "<text>", and do '
    "not wait on master replies."
)
BACK = "The master of swarm {slug} is live again and answers questions and replies as before."


def read(store, slug) -> dict:
    raw = store.redis.get(store.key(slug, KEY))
    return json.loads(raw) if raw else {}


def error(store, slug, since) -> str:
    """The recorded launch error, only when it was recorded at or after since."""
    state = read(store, slug)
    return state.get("error", "") if state.get("at", -1) >= since else ""


def failed(store, slug, text, at) -> None:
    _save(store, slug, {**read(store, slug), "error": text, "at": at})


def clear(store: RedisStore, slug: str) -> list[str]:
    state = read(store, slug)
    told = list(state.get("told", []))
    if state.get("doctor") and state.get("doctor_down", True):
        told.append(seat_address(state["doctor"], MASTER))
    told = list(dict.fromkeys(told))
    inbox = InboxStore(store.redis)
    for address in told:
        inbox.send(SENDER, address, BACK.format(slug=slug), fyi=True)
    drop(store, slug)
    return [f"told {address} the master is back" for address in told]


def drop(store: RedisStore, slug: str) -> None:
    store.redis.delete(store.key(slug, KEY))


def _available(store: RedisStore, slug: str, runtime: Any, doc: dict[str, Any], now_ms: int) -> bool:
    from scripts.hive import join_report
    from scripts.swarm import master_start, tick_master

    if tick_master._bound(store, slug, runtime, doc, now_ms):
        return True
    for agent in store.agents(slug):
        if agent.lane != MASTER or agent.state not in {"working", "starting"}:
            continue
        beat = master_start.beat_at(store, slug, agent)
        if (
            0 < beat
            and beat >= (agent.launched_at or agent.started_at)
            and 0 <= now_ms - beat < join_report.HEARTBEAT_MS
        ):
            return True
    return False


def run(
    slug: str,
    store: RedisStore,
    runtime: Any,
    promoted: str,
    doc: dict[str, Any] | None = None,
    now_ms: int = 0,
) -> list[str]:
    state = read(store, slug)
    if not state.get("error") or store.config(slug).state == "stopping":
        return []
    bound = _available(store, slug, runtime, doc or {}, now_ms)
    if bound and (state.get("told") or (state.get("doctor") and state.get("doctor_down", True))):
        return clear(store, slug)
    told, live = state.get("told", []), runtime.live_names()
    agents = sorted(
        a.name
        for a in store.agents(slug)
        if not bound
        and a.lane != MASTER
        and a.state != "finished"
        and a.name in live
        and a.name not in told
        and a.name != promoted
    )
    doctor = "" if state.get("doctor") and (bound or state.get("doctor_down", True)) else _doctor(store, slug)
    if not bound:
        state.pop("doctor_down", None)
    if not (agents or doctor):
        return []
    _save(
        store,
        slug,
        {
            **state,
            "doctor": state.get("doctor") or doctor,
            **({"doctor_down": False} if bound else {}),
            "told": sorted([*told, *agents]),
        },
    )
    inbox, actions = InboxStore(store.redis), []
    if doctor:
        diagnosis = REFUSED if bound else DOCTOR
        inbox.send(SENDER, seat_address(doctor, MASTER), diagnosis.format(slug=slug, error=state["error"]))
        actions.append(f"told the Doctor {doctor} the master launch failed: {state['error']}")
    for name in agents:
        inbox.send(SENDER, name, NOTICE.format(slug=slug, error=state["error"], name=name))
        actions.append(f"told {name} the master is down")
    return actions


def _doctor(store, slug):
    peer = store.peer(slug)
    return peer if peer in store.slugs() and store.config(peer).template == TEMPLATE else ""


def _save(store, slug, state):
    store.redis.set(store.key(slug, KEY), json.dumps(state))
