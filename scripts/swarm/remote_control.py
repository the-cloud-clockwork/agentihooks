"""Remote Control for interactive Claude masters: launch flags, the status line, and recorded failure notices."""

import json
import os
import time
from collections.abc import Mapping

from scripts.swarm import hash_pages, seat_classes
from scripts.swarm.store import RedisStore, SwarmConfig, connect

FAILURES = "remote-control-failures"
FLAG = "--remote-control"
GATEWAY = "gateway"
OFF = "flag"
FAILURES_SAID = (
    "Remote Control failed",
    "Remote Control disconnected",
    "Remote Control stopped",
    "Remote Control session expired",
)
RECOVERY = "Remote Control back on"


def now_ms() -> int:
    return int(time.time() * 1000)


def name_prefix() -> str:
    from scripts.swarm.commands import hive_id

    return hive_id()


def off_reason(route_kind: str, login: bool) -> str:
    if not login:
        return OFF
    return "" if route_kind == "interactive" else GATEWAY


def decision(
    lane: str,
    harness: str,
    route_kind: str,
    slug: str,
    login: bool,
    seat: str,
    seated: seat_classes.Seated | None = None,
) -> dict[str, str]:
    """Remote Control of one launch by what the class of its seat gives it, or by its lane's default when not given."""
    held = seated or seat_classes.seated(SwarmConfig(slug, "", 0, 0), lane, "", "", seat, ordered=False)
    if held.remote != seat_classes.ON or harness != "claude":
        return {}
    reason = off_reason(route_kind, login)
    return {"state": "off", "detail": reason} if reason else {"state": "on", "detail": held.title}


def arguments(decided: Mapping) -> list[str]:
    if decided.get("state") != "on":
        return []
    return [FLAG, decided["detail"], "--remote-control-session-name-prefix", name_prefix()]


def line(agent: Mapping) -> str:
    decided = agent.get("remote_control")
    if not decided:
        return ""
    phone = "available" if decided["state"] == "on" else "unavailable"
    return f"Remote Control: {decided['state']} ({decided['detail']}), phone access {phone}"


def failure(message: str) -> bool:
    return any(said in message for said in FAILURES_SAID)


def record(store: RedisStore, slug: str, name: str, message: str, at: int) -> None:
    store.redis.hset(store.key(slug, FAILURES), name, json.dumps({"message": message, "at": at}))


def failures(store: RedisStore, slug: str) -> dict[str, dict]:
    return {name: json.loads(raw) for name, raw in hash_pages.fields(store.redis, store.key(slug, FAILURES)).items()}


def _watched(store: RedisStore, slug: str, lane: str, profile: str) -> bool:
    """Whether the class of a session has Remote Control; a lane that has it by default needs no swarm config."""
    default = seat_classes.settings(None, lane).remote
    if default == seat_classes.ON or slug not in store.slugs():
        return default == seat_classes.ON
    return seat_classes.settings(store.config(slug), lane, profile).remote == seat_classes.ON


def on_notification(payload: Mapping, environ: Mapping[str, str] = os.environ) -> bool:
    slug, name = environ.get("AGENTIHOOKS_SWARM"), environ.get("AGENTIHOOKS_AGENT_NAME")
    message = str(payload.get("message"))
    recovered = RECOVERY in message
    if not slug or not name or not (recovered or failure(message)):
        return False
    store = RedisStore(connect())
    if not _watched(store, slug, environ.get("AGENTIHOOKS_SWARM_LANE", ""), environ.get("AGENTIHOOKS_PROFILE", "")):
        return False
    if recovered:
        store.redis.hdel(store.key(slug, FAILURES), name)
    else:
        record(store, slug, name, message, now_ms())
    return True
