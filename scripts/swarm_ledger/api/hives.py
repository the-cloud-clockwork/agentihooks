import time
from collections.abc import Callable
from functools import partial
from typing import Any

from scripts.events.bus import calls_within
from scripts.storage.errors import StoreError
from scripts.swarm_ledger import ports

from . import resources, schemas
from .errors import APIError
from .routing import _principal
from .services import BodyReader, Services

registry, HiveError = ports.hive().registry, ports.hive().auth.HiveError
SwarmError = ports.swarm().store.SwarmError

FLAG = {"enum": ["yes", "no"]}
PATCH = {
    "type": "object",
    "minProperties": 1,
    "additionalProperties": False,
    "properties": {
        "name": {"type": "string", "minLength": 1, "maxLength": 200},
        "ui": FLAG,
        "ephemeral": FLAG,
        "excluded": {"type": "array", "items": {"type": "string", "minLength": 1}},
        "prefer": {"type": "object", "additionalProperties": {"type": "integer"}},
        "max_agents": {"oneOf": [{"type": "integer"}, {"const": "auto"}]},
    },
}
MISSING = "resource_missing"
GONE_MS = 86400000
READ_LIMIT_S = 10


def pairs(payload: dict) -> list[str]:
    found = []
    for field, value in payload.items():
        if field == "excluded":
            value = ",".join(value)
        elif field == "prefer":
            value = ",".join(f"{role}:{rank}" for role, rank in value.items())
        found.append(f"{field.replace('_', '-')}={value}")
    return found


def masters(store: object) -> dict[str, dict]:
    affinity = ports.swarm().affinity

    found = {}
    for slug in store.slugs():
        master = affinity.live_master(store, slug)
        if master is not None and master.hive:
            found[master.hive] = {"slug": slug, "name": master.name}
    return found


def shown(hive: dict[str, Any], now_ms: int) -> bool:
    """A hive row is listed until a day without a heartbeat, and an ephemeral hive only until it goes quiet."""
    if hive.get("ephemeral") == "yes" and registry.quiet(hive, now_ms):
        return False
    return now_ms - hive["heartbeat_at"] <= GONE_MS


@calls_within(READ_LIMIT_S)
@ports.swarm().agent_reads.one_listing()
def view(store: Any, now_ms: int) -> list[dict[str, Any]]:
    refused: dict[str, str] = {}
    return ports.hive().launch.in_few_rounds(store, refused, partial(_rows, store, now_ms, refused))


def _rows(store: Any, now_ms: int, refused: dict[str, str], pending: Callable[[Any, str], int]) -> list[dict[str, Any]]:
    leads = masters(store)
    hives = [hive for hive in ports.hive().launch.loaded_hives(store, pending) if shown(hive, now_ms)]
    counted = ports.hive().reports.census(
        {hive["id"]: ports.hive().headroom.read(store.redis, hive["id"], now_ms) for hive in hives},
        (agent for slug in store.slugs() for agent in store.agents(slug)),
    )
    for hive in hives:
        hive["live"] = registry.live(hive, now_ms)
        hive["admission_unreadable"] = refused.get(hive["id"], "")
        sessions: dict[str, Any] | None = {}
        if hive["live"]:
            report, readable = ports.swarm().agent_lists.processes(store.redis, hive["id"])
            sessions = (report or {}) if readable else None
        hive["name"] = ports.hive().hive_names.called(store.redis, hive)
        hive["agents_at"] = hive["heartbeat_at"]
        hive["agents"] = sum(counted[hive["id"]].values())
        hive["master"] = leads.get(hive["id"])
        hive["slots"] = [
            {**slot, "agents": None if sessions is None else sessions.get(f"{slot['harness']}:{slot['account']}", 0)}
            for slot in hive["slots"]
        ]
    return hives


def one(store: object, hive_id: str, now_ms: int) -> dict:
    found = next((hive for hive in view(store, now_ms) if hive["id"] == hive_id), None)
    if found is None:
        raise APIError(404, MISSING, "No such hive")
    return found


def worded(store: Any, refused: Exception) -> str:
    """A hive refusal as the page shows it, each hive by name."""
    named = ports.hive().hive_names
    return named.worded(str(refused), named.by_id(store.redis))


def _write(handler: object, services: Services, store: object, hive_id: str, payload: dict) -> None:
    principal = _principal(handler, services)
    if principal is None:
        raise APIError(403, "forbidden", "Missing or wrong ledger credential")
    if principal:
        raise APIError(403, "forbidden", "Hive settings need the operator")
    schemas.validate(PATCH, payload)
    if registry.show(store.redis, hive_id) is None:
        raise APIError(404, MISSING, "No such hive")
    try:
        registry.update(store.redis, hive_id, pairs(payload))
    except HiveError as exc:
        raise APIError(400, "schema_invalid", worded(store, exc)) from None


def route(handler: object, services: Services, parts: list, read_body: BodyReader) -> dict:
    if len(parts) > 2:
        raise APIError(404, MISSING, "No such resource")
    if handler.command not in (("GET", "PATCH") if len(parts) == 2 else ("GET",)):
        raise APIError(405, "method_not_allowed", "Use GET, or PATCH on one hive")
    try:
        store, now_ms = services.swarm.store(), int(time.time() * 1000)
        try:
            if handler.command == "PATCH":
                _write(handler, services, store, parts[1], read_body(handler, services))
            data = one(store, parts[1], now_ms) if len(parts) == 2 else view(store, now_ms)
        except HiveError as exc:
            raise APIError(503, "storage_error", worded(store, exc)) from None
    except SwarmError as exc:
        raise APIError(503, "storage_error", str(exc)) from None
    except StoreError:
        raise APIError(503, "storage_error", "The swarm store is unreachable") from None
    return {"data": data, "revision": resources.revision(data)}
