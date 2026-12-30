"""Hive registry: one record per hive in the hive state store, indexed there too; <ROOT>:hive:<id> is the legacy hash."""

import json
import os
import re
import socket
import time
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scripts.events import state
from scripts.hive import hive_state, names, scope
from scripts.hive.auth import NAME_ENV, HiveError, member, members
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
    "starts_swarms": list,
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
    "kept_slots": dict,
    "expert_room": dict,
}
DRAINS_KEPT = 20
STOPPING = "the hive is stopping"
WANTED, SHORT_SINCE = "members_wanted", "members_short_since"
KEPT_SLOTS, EXPERT_ROOM, KEPT_SLOTS_MS = "kept_slots", "expert_room", 120_000
INT_FIELDS = ("max_agents", "heartbeat_at", "beat_at", "starts_claimed_at", WANTED, SHORT_SINCE)
LEGACY = "roles"
LEGACY_FIELDS = (LEGACY, "max_agents")
UNSET = ("max_agents", "excluded")
KEPT = (*UNSET, "ui", "ephemeral")
AUTO = "auto"
INDEX = hive_state.LEGACY_INDEX
JOINS: dict[tuple[str, str], int] = {}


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
    return names.check(value)


def _made_as(setting: str, value: str) -> str:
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
    "made-as": ("made_as", _made_as),
}
CHART = (*(field for field, _ in SETTINGS.values() if field != "draining"), "registered_repos")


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
    return {**_default(hive_id, record.get("ui", "no")), **record}


def _delivered(hive_id: str) -> str:
    """The code this process's credential file carries for its own hive, '' for any other hive or an old name."""
    name = os.environ.get(NAME_ENV, "") if os.environ.get("AGENTIHOOKS_HIVE_ID") == hive_id else ""
    return name if names.valid(name) else ""


def _holder(client: Any, hive_id: str, name: str) -> str:
    """The other hive that holds a name, live, stale or removed, or ''; a joined hive reads no member records."""
    for record in hives(client):
        if record["id"] != hive_id and name in (record["name"], record["id"]):
            return f"hive {record['id']}"
    if scope.member():
        return ""
    from scripts.hive import machine

    for member_id, found in members(client).items():
        if member_id != hive_id and found["name"] == name:
            return f"hive {member_id}"
    return "a removed hive" if name in machine.removed(client) else ""


def _own_name(client: Any, hive_id: str, stored: dict[str, Any], merged: dict[str, Any]) -> str:
    """The name a hive keeps for life: the stored one, else the one given now, else the one its credential file
    carries, else a fresh code for a headed hive; a headless one without any reads as its id."""
    # Important operator order. Do not change. Every hive carries a random four character code like jr63, on the page,
    # in herdr and everywhere else, every time. Never a number or a count.
    own, asked = str(stored.get("name", hive_id)), str(merged["name"])
    if own != hive_id:
        if asked != own:
            once = "" if names.valid(own) else "; agentihooks hive code-names changes an old name once"
            raise HiveError(f"hive {hive_id} keeps its name {own} for life{once}")
        return own
    if asked != hive_id:
        if holder := _holder(client, hive_id, asked):
            raise HiveError(f"{asked} is already the name of {holder}")
        return asked
    if name := _delivered(hive_id):
        return name
    return _first_name(client, hive_id) if merged.get("ui") == "yes" else hive_id


def _first_name(client: Any, hive_id: str) -> str:
    """The name of a hive that has none yet: its member's code, or a fresh one for a hive that is no member; the id
    where this process cannot tell, or while the member still carries an old name."""
    if scope.member():
        return hive_id
    if found := member(client, hive_id):
        return str(found["name"]) if names.valid(str(found["name"])) else hive_id
    from scripts.hive import machine

    return names.fresh(machine.recorded(client))


def name_once(client: Any, hive_id: str) -> None:
    """Names a hive that beats without a name of its own."""

    def write(stored: dict[str, Any] | None) -> object:
        if not stored or stored.get("name", hive_id) != hive_id:
            return hive_state.KEEP
        return {**stored, "name": _first_name(client, hive_id)}

    _amend(client, hive_id, write)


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


def _drain_reason(stored: dict[str, Any]) -> str:
    """Why the newest drain flag change a record keeps was made; empty when it keeps none."""
    drains: list[dict[str, Any]] = stored.get("drains") or [{}]
    return str(drains[-1].get("reason", ""))


def _takes_over(stored: dict[str, Any], drain: Drain) -> bool:
    """True when a drain asked for on a draining hive gives a new reason. A stopping pod never takes over a drain, so
    the pod's next start does not lift what a person or hive remove set."""
    from scripts.hive import pod_identity

    return (
        pod_identity.enabled()
        and stored.get("draining") == "yes"
        and drain.reason not in (STOPPING, _drain_reason(stored))
    )


def _drained(
    record: dict[str, Any], stored: dict[str, Any], drain: Drain | None, asked: bool = False
) -> dict[str, Any]:
    """Appends a drain flag change, or the new reason of a drain ``asked`` for on a draining hive, to the record's
    retained history, keeping the newest DRAINS_KEPT entries."""
    drain = drain or Drain(drain_owner(), "hive set")
    unchanged = record.get("draining", "no") == stored.get("draining", "no")
    if unchanged and not (asked and _takes_over(stored, drain)):
        return record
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
    client: object,
    hive_id: str,
    pairs: list[str],
    keep: bool = False,
    drain: Drain | None = None,
    lifts: Collection[str] = (),
) -> dict[str, Any]:
    """Writes the settings in pairs to a hive's record, and ends a drain whose recorded reason is one of ``lifts``."""
    if not HIVE_ID.fullmatch(hive_id):
        raise HiveError(f"hive id {hive_id!r} must be letters, digits, dots, dashes or underscores")
    if not pairs:
        raise HiveError("hive set needs at least one setting")
    parsed = parse(pairs)

    def write(stored: dict | None) -> dict:
        stored = stored or {}
        fields = {
            f: v
            for f, v in parsed.items()
            if not (keep and f in stored and (f in KEPT or (f == "name" and stored[f] != hive_id)))
        }
        if stored.get("draining") == "yes" and _drain_reason(stored) in lifts:
            fields["draining"] = "no"
        _check(_settle(hive_id, {**stored, **fields}))
        merged: dict[str, Any] = {**_seeded(hive_id), **stored, **fields}
        merged["name"] = _own_name(client, hive_id, stored, merged)
        if merged.get("max_agents") is None:
            merged.pop("max_agents", None)
        return _drained(merged, stored, drain, asked="draining" in fields)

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
        merged = {**_seeded(hive_id), **held, **fields}
        if merged["name"] == hive_id:
            merged["name"] = _delivered(hive_id) or hive_id
        if "link_rtt_ms" in fields:
            slow = fields["link_rtt_ms"] > LINK_SLOW_MS
            merged["link_slow_beats"] = (stored or {}).get("link_slow_beats", 0) + 1 if slow else 0
        if WANTED in fields:
            at: int = fields["heartbeat_at"]
            if at - held.get("heartbeat_at", 0) > LIVE_MS:
                merged.pop(SHORT_SINCE, None)
            if len({*live_members(merged, at), member_name()}) < fields[WANTED]:
                merged.setdefault(SHORT_SINCE, at)
            else:
                merged.pop(SHORT_SINCE, None)
        registered = merged.get("registered_repos")
        return {**merged, "repos": sorted({*merged["repos"], *registered})} if registered else merged

    written: dict[str, Any] = _amend(client, hive_id, write)
    return written


def register(client: Any, hive_id: str, name: str, repos: list[str]) -> None:
    """Records the name and repos hive create gave a hive; every later heartbeat keeps those repos listed."""

    def write(stored: dict[str, Any] | None) -> dict[str, Any]:
        held = stored or {}
        own = str(held.get("name", hive_id))
        asked = {**_seeded(hive_id), **held, "name": name if own == hive_id else own}
        merged = {**asked, "name": _own_name(client, hive_id, held, asked)}
        return {**merged, "registered_repos": repos, "repos": sorted({*merged["repos"], *repos})}

    _amend(client, hive_id, write)
    _index(client, hive_id)


def rename(client: Any, hive_id: str, name: str, made_as: str) -> None:
    """Gives a hive with an old name its code and keeps the name it was made under; no record is made or left."""

    def write(stored: dict[str, Any] | None) -> object:
        if stored is None:
            return hive_state.KEEP
        kept = {"made_as": made_as} if made_as and not stored.get("made_as") else {}
        merged = {field: value for field, value in stored.items() if field != "base"}
        return {**merged, "name": names.check(name), **kept}

    _amend(client, hive_id, write)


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
    """Refreshes the heartbeat and seeds the finished beat once, so a first beat that never ends ages out. While pods
    are named it refreshes this pod's own heartbeat too, for as long as its last whole beat is within the window."""
    from scripts.hive import pod_identity

    pod = pod_identity.name()
    beating = now_ms - JOINS.get((hive_id, pod), now_ms - BEAT_WINDOW_MS - 1) <= BEAT_WINDOW_MS

    def refresh(stored: dict[str, Any] | None) -> object:
        if not stored or "heartbeat_at" not in stored:
            return hive_state.KEEP
        record = {"beat_at": now_ms, **stored, "heartbeat_at": now_ms}
        members = stored.get("members", {})
        if beating and pod in members:
            record["members"] = {**members, pod: {**members[pod], "heartbeat_at": now_ms}}
        return record

    if "heartbeat_at" in (_amend(client, hive_id, refresh) or {}):
        client.pexpire(f"{key(hive_id)}:sessions", LIVE_MS)


def finished(client: Any, hive_id: str, now_ms: int) -> None:
    """Records the end of a whole daemon beat, which the headroom heartbeat never refreshes."""

    def stamp(stored: dict[str, Any] | None) -> object:
        return {**stored, "beat_at": now_ms} if stored else hive_state.KEEP

    _amend(client, hive_id, stamp)


def keep_slots(client: Any, hive_id: str, count: int, now_ms: int, field: str = KEPT_SLOTS) -> None:
    """Records how many slots the hub keeps on the hive for the tasks only it takes, or as ``EXPERT_ROOM`` whether its
    last measured room is kept for a waiting expert, again once half of KEPT_SLOTS_MS passed; an unchanged younger
    count or none at all is not written, and a hive with no record gets none."""

    def write(stored: dict[str, Any] | None) -> object:
        kept = (stored or {}).get(field) or {"count": 0, "at": now_ms}
        fresh = not count or now_ms - kept["at"] < KEPT_SLOTS_MS // 2
        if not stored or (kept["count"] == count and fresh):
            return hive_state.KEEP
        return {**stored, field: {"count": count, "at": now_ms}}

    _amend(client, hive_id, write)


def slots_kept(record: Mapping[str, Any], now_ms: int, field: str = KEPT_SLOTS) -> int:
    """The slots the hub keeps on the hive, none once its count is KEPT_SLOTS_MS old, as the hub itself judges it."""
    kept = record.get(field) or {"count": 0, "at": 0}
    return kept["count"] if now_ms - kept["at"] < KEPT_SLOTS_MS else 0


def member_name() -> str:
    """The pod or machine this process runs on, one member of the hive its credential names."""
    return socket.gethostname()


def join(
    client: Any, hive_id: str, member: str, now_ms: int, started: bool = False, version: str = "", target: str = ""
) -> None:
    """Records member as live in hive_id with the release it names, keeping its drain unless it just started, and
    forgets members gone quiet."""
    JOINS[hive_id, member] = now_ms
    release = {"version": version} if version else {}
    terminal = {"terminal_target": target} if target else {}

    def write(stored: dict[str, Any] | None) -> object:
        if not stored:
            return hive_state.KEEP
        members = stored.get("members", {})
        kept = {name: entry for name, entry in members.items() if now_ms - entry["heartbeat_at"] <= LIVE_MS}
        draining = "no" if started else members.get(member, {}).get("draining", "no")
        return {
            **stored,
            "members": {**kept, member: {"heartbeat_at": now_ms, "draining": draining, **release, **terminal}},
        }

    _amend(client, hive_id, write)


def live_members(record: Mapping[str, Any], now_ms: int) -> list[str]:
    """The pods a hive record lists whose heartbeat is live."""
    members: dict[str, dict[str, Any]] = record.get("members", {})
    return sorted(name for name, entry in members.items() if now_ms - entry["heartbeat_at"] <= LIVE_MS)


def serving(members: dict[str, dict[str, Any]], now_ms: int) -> bool:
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
        if serving(record["members"], at):
            return record
        return _drained({**record, "draining": "yes"}, stored, drain)

    written: dict[str, Any] = _amend(client, hive_id, write)
    return serving(written["members"], at)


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
