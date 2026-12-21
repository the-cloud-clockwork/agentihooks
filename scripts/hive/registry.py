"""Hive registry: one record per hive in the hive state store, indexed there too; <ROOT>:hive:<id> is the legacy hash."""

import json
import os
import re
import socket
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scripts.events import state
from scripts.hive import hive_state, scope
from scripts.hive.auth import HiveError
from scripts.swarm.keyspace import ROOT
from scripts.swarm_v2.keyspace import INSTALLATION_FILE

UI_ROLES = ("master", "qa", "frontend")
BEAT_SECONDS = 15
LINK_SLOW_MS = 100
LIVE_MS = 90_000
BEAT_WINDOW_MS = 300_000
QUIET_MS = 3_600_000
HIVE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}")
EXCLUDED_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
JSON_FIELDS = {
    "excluded": list,
    "master_swarms": list,
    "prefer": dict,
    "harnesses": list,
    "slots": list,
    "interactive": dict,
    "master_login": dict,
    "master_logins": list,
    "repos": list,
    "registered_repos": list,
    "capabilities": list,
    "drains": list,
    "members": dict,
}
DRAINS_KEPT = 20
INT_FIELDS = ("max_agents", "heartbeat_at", "beat_at")
LEGACY = "roles"
LEGACY_FIELDS = (LEGACY, "max_agents")
UNSET = ("max_agents", "excluded")
KEPT = (*UNSET, "ui", "ephemeral")
MASTER_NAME = "swarm-master"
DERIVED_MASTER = re.compile(rf"{re.escape(MASTER_NAME)}-[0-9]+")
AUTO = "auto"
INDEX = hive_state.LEGACY_INDEX


def key(hive_id: str) -> str:
    return f"{ROOT}:hive:{hive_id}"


def _default(hive_id: str, ui: str = "no") -> dict[str, Any]:
    headless = ui != "yes"
    return {
        "id": hive_id,
        "name": hive_id,
        "ui": ui,
        "ephemeral": "no",
        "excluded": ["master"] if headless else [],
        "prefer": {},
        "max_agents": None,
        "harnesses": [],
        "slots": [],
        "interactive": {"claude": "", "codex": ""},
        "master_login": {"claude": ""},
        "master_logins": [],
        "master_login_enabled": "no",
        "repos": [],
        "capabilities": [],
        "heartbeat_at": 0,
        "version": "",
    }


def _name(setting: str, value: str) -> str:
    if not value:
        raise HiveError(f"{setting} must not be empty")
    return value


def _flag(setting: str, value: str) -> str:
    if value not in ("yes", "no"):
        raise HiveError(f"{setting} must be yes or no, not {value!r}")
    return value


def _count(setting: str, value: str) -> int:
    if not (value.isascii() and value.isdigit()) or int(value) < 1:
        raise HiveError(f"{setting} must be a positive whole number, not {value!r}")
    return int(value)


def _cap(setting: str, value: str) -> int | None:
    """A whole number cap, zero scaling the hive fully down, or None for auto, which leaves the ceiling to the hive."""
    if value == AUTO:
        return None
    if not (value.isascii() and value.isdigit()):
        raise HiveError(f"{setting} must be a whole number, not {value!r}")
    return int(value)


def _names(setting: str, value: str, noun: str) -> list[str]:
    names = list(dict.fromkeys(name.strip() for name in value.split(",") if name.strip()))
    for name in names:
        if not EXCLUDED_NAME.fullmatch(name):
            raise HiveError(f"{setting} takes {noun}, not {name!r}")
    return names


def _excluded(setting: str, value: str) -> list[str]:
    return _names(setting, value, "lane roles or profiles")


def _capabilities(setting: str, value: str) -> list[str]:
    return _names(setting, value, "capability names")


def _master_swarms(setting: str, value: str) -> list[str]:
    return _names(setting, value, "swarm slugs")


def _prefer(setting: str, value: str) -> dict[str, int]:
    prefer = {}
    for pair in filter(None, value.split(",")):
        role, colon, rank = pair.partition(":")
        if not colon:
            raise HiveError(f"{setting} takes role:rank, not {pair!r}")
        prefer[role] = _count(f"the rank of {role}", rank)
    return prefer


SETTINGS = {
    "name": ("name", _name),
    "ui": ("ui", _flag),
    "ephemeral": ("ephemeral", _flag),
    "draining": ("draining", _flag),
    "pinned": ("pinned", _flag),
    "excluded": ("excluded", _excluded),
    "master-swarms": ("master_swarms", _master_swarms),
    "prefer": ("prefer", _prefer),
    "max-agents": ("max_agents", _cap),
    "capabilities": ("capabilities", _capabilities),
}
CHART = (*(field for field, _ in SETTINGS.values() if field != "draining"), "base", "registered_repos")


def parse(pairs: list[str]) -> dict:
    fields = {}
    for pair in pairs:
        setting, equals, value = pair.partition("=")
        if not equals or setting not in SETTINGS:
            raise HiveError(f"unknown setting {pair!r}; settings are {', '.join(SETTINGS)}")
        field, read = SETTINGS[setting]
        fields[field] = read(setting, value)
    return fields


def settings(record: Mapping[str, Any]) -> dict[str, Any]:
    """The identity and settings hive set and hive create gave a record, without its drain."""
    return {field: record[field] for field in CHART if field in record}


def _check(record: dict) -> None:
    for role in record["prefer"]:
        if role in record["excluded"]:
            raise HiveError(f"prefer names {role}, a role this hive excludes")


def _encode(field: str, value: object) -> str:
    return json.dumps(value) if field in JSON_FIELDS else str(value)


def _decode(hive_id: str, field: str, value: str) -> object:
    try:
        if field in JSON_FIELDS:
            decoded = json.loads(value)
            if not isinstance(decoded, JSON_FIELDS[field]):
                raise ValueError
            return decoded
        return int(value) if field in INT_FIELDS else value
    except ValueError as exc:
        raise HiveError(f"hive {hive_id} holds an unreadable {field}: {value!r}") from exc


def _legacy(client, hive_id: str):
    def stored() -> dict | None:
        legacy = client.hgetall(key(hive_id)) if hive_state.on_redis() else {}
        if not legacy:
            return None
        if LEGACY in legacy:
            legacy = {field: value for field, value in legacy.items() if field not in LEGACY_FIELDS}
        return {field: _decode(hive_id, field, value) for field, value in legacy.items()}

    return stored


def _stored(client, hive_id: str) -> dict | None:
    return hive_state.read(hive_state.records(client, hive_id), hive_id, _legacy(client, hive_id))


def _seeded(hive_id: str) -> dict[str, Any]:
    return {field: value for field, value in _default(hive_id).items() if field not in KEPT}


def _amend(client, hive_id: str, change):
    return hive_state.amend(hive_state.records(client, hive_id), hive_id, change, _legacy(client, hive_id))


def _settle(hive_id: str, record: dict[str, Any]) -> dict[str, Any]:
    """The hive hosting the operator's interface runs the masters and is named MASTER_NAME or a name derived from it."""
    settled: dict[str, Any] = {**_default(hive_id, record.get("ui", "no")), **record}
    return {**settled, "name": _read_name(settled)}


def _read_name(record: dict[str, Any]) -> str:
    """The name a record reads as: an interface hive keeps a derived MASTER_NAME, else reads as MASTER_NAME."""
    name = str(record["name"])
    if record.get("ui") != "yes" or DERIVED_MASTER.fullmatch(name):
        return name
    return MASTER_NAME


def _held(client: object, hive_id: str) -> set[str]:
    """The names every other live hive reads as; a stale or never beaten record holds no name."""
    now = wall_ms()
    registered: list[dict[str, Any]] = hives(client)
    return {str(record["name"]) for record in registered if record["id"] != hive_id and live(record, now)}


def _base(record: dict[str, Any]) -> str:
    """The name a hive asks for: MASTER_NAME for an interface hive, else the base kept beside a derived name."""
    if record.get("ui") == "yes":
        return MASTER_NAME
    return str(record.get("base") or record["name"])


def _named(client: object, hive_id: str, record: dict[str, Any]) -> dict[str, Any]:
    """The record under its base name, or the first free suffix of it while another live hive holds the base; only a
    headless hive keeps its base beside a suffix, since an interface hive's base is always MASTER_NAME."""
    base = _base(record)
    name = _unique(base, _held(client, hive_id))
    named = {field: value for field, value in record.items() if field != "base"}
    if name != _read_name(record):
        named["name"] = name
    return named if name == base or record.get("ui") == "yes" else {**named, "base": base}


def _healed(client: object, hive_id: str, record: dict[str, Any]) -> dict[str, Any]:
    """A derived name back at its base once no other live hive holds the base; any other record unchanged."""
    base = _base(record)
    if base == _read_name(record) or base in _held(client, hive_id):
        return record
    return {**{field: value for field, value in record.items() if field != "base"}, "name": base}


def _unique(name: str, held: set[str]) -> str:
    """The name itself while no other hive holds it, else the name with the first free numeric suffix from 2."""
    if name not in held:
        return name
    return next(candidate for n in range(2, len(held) + 2) if (candidate := f"{name}-{n}") not in held)


@dataclass(frozen=True)
class Drain:
    """Who changed a hive's drain flag, why, and the time by which its agents must be gone."""

    owner: str
    reason: str
    deadline_at: int = 0


def wall_ms() -> int:
    return int(time.time() * 1000)


def drain_owner(environ: Mapping[str, str] = os.environ) -> str:
    return environ.get("AGENTIHOOKS_AGENT_NAME") or socket.gethostname()


def _ready(record: dict[str, Any], at: int) -> bool:
    return "heartbeat_at" in record and live(record, at) and record.get("draining") != "yes"


def _drained(record: dict[str, Any], stored: dict[str, Any], drain: Drain | None) -> dict[str, Any]:
    """Appends a drain flag change to the record's retained history, keeping the newest DRAINS_KEPT entries."""
    if record.get("draining", "no") == stored.get("draining", "no"):
        return record
    drain = drain or Drain(drain_owner(), "hive set")
    at = wall_ms()
    entry = {
        "at": at,
        "draining": record["draining"],
        "owner": drain.owner,
        "reason": drain.reason,
        "deadline_at": drain.deadline_at,
        "ready_before": _ready(stored, at),
        "ready_after": _ready(record, at),
    }
    return {**record, "drains": [*stored.get("drains", []), entry][-DRAINS_KEPT:]}


def show(client: Any, hive_id: str) -> dict[str, Any] | None:
    stored = _stored(client, hive_id)
    return None if stored is None else _settle(hive_id, stored)


def update(
    client: object, hive_id: str, pairs: list[str], keep: bool = False, drain: Drain | None = None
) -> dict[str, Any]:
    if not HIVE_ID.fullmatch(hive_id):
        raise HiveError(f"hive id {hive_id!r} must be letters, digits, dots, dashes or underscores")
    if not pairs:
        raise HiveError("hive set needs at least one setting")
    parsed = parse(pairs)
    naming = "name" in parsed or "ui" in parsed

    def write(stored: dict | None) -> dict:
        stored = stored or {}
        fields = {
            f: v
            for f, v in parsed.items()
            if not (keep and f in stored and (f in KEPT or (f == "name" and stored[f] != hive_id)))
        }
        _check(_settle(hive_id, {**stored, **fields}))
        merged: dict[str, Any] = {**_seeded(hive_id), **stored, **fields}
        if "name" in fields:
            merged.pop("base", None)
        if naming:
            merged = _named(client, hive_id, merged)
        if merged.get("max_agents") is None:
            merged.pop("max_agents", None)
        return _drained(merged, stored, drain)

    record = _settle(hive_id, _amend(client, hive_id, write))
    if hive_id != scope.member():
        _index(client, hive_id)
    return record


def undrain_claimed(
    client: Any, hive_id: str, owner: str, reason: str, still: Callable[[dict[str, Any]], bool]
) -> bool:
    """Lifts a hive's drain and records who lifted it and why, only while ``still`` holds for the record the write
    lands on; a race that redrains the hive first is seen by a retried ``still`` and leaves that redrain in place."""
    lifted: list[bool] = [False]

    def write(stored: dict[str, Any] | None) -> object:
        if stored is None or not still(_settle(hive_id, stored)):
            lifted[0] = False
            return hive_state.KEEP
        lifted[0] = True
        return _drained({**_seeded(hive_id), **stored, "draining": "no"}, stored, Drain(owner, reason))

    _amend(client, hive_id, write)
    return lifted[0]


def beat(client: Any, hive_id: str, fields: dict[str, Any], restore: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Writes a heartbeat; a record that is gone is created from ``restore`` before the defaults fill the rest."""

    def write(stored: dict[str, Any] | None) -> dict[str, Any]:
        held = dict(restore or {}) if stored is None else stored
        merged = _healed(client, hive_id, {**_seeded(hive_id), **held, **fields})
        if "link_rtt_ms" in fields:
            slow = fields["link_rtt_ms"] > LINK_SLOW_MS
            merged["link_slow_beats"] = (stored or {}).get("link_slow_beats", 0) + 1 if slow else 0
        registered = merged.get("registered_repos")
        return {**merged, "repos": sorted({*merged["repos"], *registered})} if registered else merged

    written: dict[str, Any] = _amend(client, hive_id, write)
    return written


def register(client: Any, hive_id: str, name: str, repos: list[str]) -> None:
    """Records the name and repos hive create gave a hive; every later heartbeat keeps those repos listed."""

    def write(stored: dict[str, Any] | None) -> dict[str, Any]:
        merged = {**_seeded(hive_id), **(stored or {})}
        return {**merged, "name": name, "registered_repos": repos, "repos": sorted({*merged["repos"], *repos})}

    _amend(client, hive_id, write)
    _index(client, hive_id)


def forget(client: Any, hive_id: str) -> None:
    _amend(client, hive_id, lambda stored: None)
    hive_state.indexed(client, hive_id, False)


def _index(client, hive_id: str) -> None:
    try:
        hive_state.indexed(client, hive_id, True)
    except state.unavailable():
        pass


def hives(client: Any) -> list[dict[str, Any]]:
    return [record for hive_id in hive_state.index(client) if (record := show(client, hive_id))]


def live(record: Any, now_ms: int) -> bool:
    """A fresh heartbeat counts only while the last finished beat, where the record carries one, is within the window."""
    finished_at: int = record.get("beat_at", record["heartbeat_at"])
    return (
        record["heartbeat_at"] > 0
        and now_ms - record["heartbeat_at"] <= LIVE_MS
        and now_ms - finished_at <= BEAT_WINDOW_MS
    )


def quiet(record: Mapping[str, Any], now_ms: int, window_ms: int = QUIET_MS) -> bool:
    """A hive that has beaten at least once is quiet once its last heartbeat is older than ``window_ms``."""
    beat: int = record.get("heartbeat_at", 0)
    return beat > 0 and now_ms - beat > window_ms


def touch(client: Any, hive_id: str, now_ms: int) -> None:
    """Refreshes the heartbeat and seeds the finished beat once, so a first beat that never ends ages out."""

    def refresh(stored: dict[str, Any] | None) -> object:
        if not stored or "heartbeat_at" not in stored:
            return hive_state.KEEP
        return {"beat_at": now_ms, **stored, "heartbeat_at": now_ms}

    if "heartbeat_at" in (_amend(client, hive_id, refresh) or {}):
        client.pexpire(f"{key(hive_id)}:sessions", LIVE_MS)


def finished(client: Any, hive_id: str, now_ms: int) -> None:
    """Records the end of a whole daemon beat, which the headroom heartbeat never refreshes."""

    def stamp(stored: dict[str, Any] | None) -> object:
        return {**stored, "beat_at": now_ms} if stored else hive_state.KEEP

    _amend(client, hive_id, stamp)


def member_name() -> str:
    """The pod or machine this process runs on, one member of the hive its credential names."""
    return socket.gethostname()


def join(client: Any, hive_id: str, member: str, now_ms: int, started: bool = False) -> None:
    """Records member as live in hive_id, keeping its drain unless it just started, and forgets members gone quiet."""

    def write(stored: dict[str, Any] | None) -> object:
        if not stored:
            return hive_state.KEEP
        members = stored.get("members", {})
        kept = {name: entry for name, entry in members.items() if now_ms - entry["heartbeat_at"] <= LIVE_MS}
        draining = "no" if started else members.get(member, {}).get("draining", "no")
        return {**stored, "members": {**kept, member: {"heartbeat_at": now_ms, "draining": draining}}}

    _amend(client, hive_id, write)


def _serving(members: dict[str, dict[str, Any]], now_ms: int) -> bool:
    """True when a live member takes new agents."""
    return any(entry["draining"] != "yes" and now_ms - entry["heartbeat_at"] <= LIVE_MS for entry in members.values())


def leave(client: Any, hive_id: str, member: str, drain: Drain) -> bool:
    """Stops member taking new agents; the whole hive drains only when no other live member takes them.

    True when another member keeps the hive open."""
    at = wall_ms()

    def write(stored: dict[str, Any] | None) -> object:
        stored = stored or {}
        members = stored.get("members", {})
        entry = {"heartbeat_at": at, **members.get(member, {}), "draining": "yes"}
        record: dict[str, Any] = {**stored, "members": {**members, member: entry}}
        if _serving(record["members"], at):
            return record
        return _drained({**record, "draining": "yes"}, stored, drain)

    written: dict[str, Any] = _amend(client, hive_id, write)
    return _serving(written["members"], at)


def member_draining(client: Any, hive_id: str, member: str) -> bool:
    """True when member of hive_id was told to take no new agents."""
    record = show(client, hive_id) or {}
    return record.get("members", {}).get(member, {}).get("draining") == "yes"


def home(environ: Mapping[str, str] = os.environ) -> Path:
    chosen = environ.get("AGENTIHOOKS_HOME") or os.environ.get("AGENTIHOOKS_HOME")
    return Path(chosen or Path.home() / ".agentihooks")


def seeded_id() -> str:
    try:
        record = json.loads((home() / INSTALLATION_FILE).read_text())
    except (OSError, ValueError):
        return ""
    seeded = record.get("hive_id") if isinstance(record, dict) else None
    return seeded if isinstance(seeded, str) and HIVE_ID.fullmatch(seeded) else ""
