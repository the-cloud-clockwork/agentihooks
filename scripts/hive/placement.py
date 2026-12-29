"""Pure placement: pick the hive that launches an agent, or say why it waits."""

import math
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any, NamedTuple

from packaging.version import InvalidVersion, Version

from scripts.hive.registry import LIVE_MS, UI_ROLES, live
from scripts.master_claude_login import ROUTE as MASTER_LOGIN
from scripts.routing.slots import account_key
from scripts.swarm.probe import ROOT

MASTER = "master"
CLAUDE = "claude"
INTERACTIVE = "interactive"
LOGIN_ROUTES = (MASTER_LOGIN, INTERACTIVE)
YES = "yes"
NO_UI_HIVE = "no UI hive live"
HIVE = "hive"
HEADLESS = "headless hive"
UI_HIVE = "UI hive"
LOCAL_MACHINE = "local machine"
LOCAL_FULL = ", and the local machine runs "
HAS_ROOM = "has room"
MASTER_HIVE_WAIT = "no listed master hive "
NO_MASTER_HIVE = MASTER_HIVE_WAIT + "is live: {hives}"
OFF_MASTER_HIVE = MASTER_HIVE_WAIT + "is this host: {host} is not {hive}"
STAND_IN_HOLDS = MASTER_HIVE_WAIT + "takes the front door: {seat} stands in for it while hive {hive} is silent"
NO_MASTER_LOGIN = (
    "no open hive offers a master a claude ai login slot with quota left; "
    "sign one in on a hive with agentihooks claude login --master"
)
SLAVE_LOGIN_WAIT = "a slave waits for the claude ai login of its master"
LOGIN_ONLY = "login_only"
CLASS_LOGINS = "class_logins"
NEEDS_WORKSTATION = "the task needs the workstation, so no remote hive takes it"
NEEDS_CAPABILITY = "the task needs a hive with {needs}, and no hive declares it"
NEEDS_TOGETHER = "the task needs a hive with {needs}, and no single hive declares all of them"
UNRANKED = math.inf
SPREAD = "spread"
PLACED = "placed"
MEMORY_ROOM = "memory_room"
SEAT_ROOMS = "seat_rooms"
FIRST_RELEASE: dict[str, str] = {"expert": "2.17.1181"}
OUTDATED = "it runs release {release}, older than {floor}, the first release that hosts {role}"


@dataclass(frozen=True)
class Wait:
    reason: str
    role: str = field(default="", compare=False)


class Home(NamedTuple):
    """The hive a front door belongs on while ``seat`` stands in for it."""

    hive: str
    seat: str


@dataclass(frozen=True)
class MasterPlacement:
    hive: str
    account: str
    route_kind: str
    headless: bool


@dataclass(frozen=True)
class Spill:
    preferred: str
    refusal: str

    def record(self) -> dict:
        return {"preferred": self.preferred, "refusal": self.refusal}


@dataclass(frozen=True)
class Choice:
    hive: str
    fallback: str = ""
    spill: Spill | None = None


def release(text: object) -> Version | None:
    """The release a hive reports, as one that can be compared; a pre-release sorts before its release. None when it
    reports none, a text that is no version, or a development or local build, which carries no release number of
    its own."""
    try:
        found = Version(str(text))
    except InvalidVersion:
        return None
    return None if found.is_devrelease or found.local else found


def outdated(role: str, hive: dict[str, Any], aliases: tuple[str, ...] = ()) -> str:
    """The first release that hosts the role or one of its aliases when the hive reports an older one, else empty.
    A hive whose release cannot be judged is not held to it."""
    floors = [FIRST_RELEASE[name] for name in (role, *aliases) if name in FIRST_RELEASE]
    reported = release(hive.get("version"))
    if not floors or reported is None:
        return ""
    floor = max(floors, key=Version)
    return floor if reported < Version(floor) else ""


def hosts(role: str, hive: dict[str, Any], aliases: tuple[str, ...] = ()) -> bool:
    """Whether the hive may be given the role: it is not draining, excludes neither the role nor an alias of it,
    and reports no release older than the first one that hosts the role."""
    return (
        hive.get("draining") != YES
        and not {role, *aliases} & set(hive["excluded"])
        and not outdated(role, hive, aliases)
    )


def repository(hive: dict[str, Any], repo: str) -> str:
    from pathlib import Path

    from scripts.hive.daemon import origin

    if repo in hive["repos"]:
        return repo
    name = Path(repo).name.removesuffix(".git")
    identity = origin(Path(repo)) or (repo if not Path(repo).is_absolute() and "/" in repo else "")
    remotes = [
        path
        for path in hive["repos"]
        if not Path(path).is_absolute() and "/" in path and Path(path).name.removesuffix(".git") == name
    ]
    if identity and remotes:
        return identity if identity in remotes else ""
    return next(
        (path for path in hive["repos"] if Path(path).is_absolute() and Path(path).name == name),
        "",
    )


def equipped(task: dict, hive: dict | None) -> bool:
    return set(task.get("needs") or ()) <= set((hive or {}).get("capabilities") or ())


def workstation_hives(hives: list[dict[str, Any]], local: str) -> list[dict[str, Any]]:
    """The hives a workstation task runs on: the root hive, else the controller's own hive."""
    rooted = [hive for hive in hives if hive["id"] == ROOT]
    return rooted or [hive for hive in hives if hive["id"] == local]


def needs_refusal(task: dict, hives: list[dict]) -> str:
    declared = {name for hive in hives for name in hive.get("capabilities") or ()}
    needs = task.get("needs") or ()
    missing = [name for name in needs if name not in declared]
    return (
        NEEDS_CAPABILITY.format(needs=", ".join(missing)) if missing else NEEDS_TOGETHER.format(needs=", ".join(needs))
    )


def for_swarm(hives: list[dict], slug: str) -> list[dict]:
    return [
        {**hive, "excluded": [role for role in hive["excluded"] if role != MASTER]}
        if slug in hive.get("master_swarms", ())
        else hive
        for hive in hives
    ]


def master_hosts(
    hives: list[dict[str, Any]], listed: list[str], now: int, front: bool = True, home: Home | None = None
) -> list[dict[str, Any]] | Wait:
    """The hives a master may take: all of them with no list, else only the first live listed hive that is not
    draining and has memory for one more agent, master admitted. With no memory anywhere it is the first one not
    draining, and the first live one when they all drain, so a seat never waits for memory. A hive with no memory
    reading counts as one with room. A master other than the front door reads the list from its second entry and
    comes to the first entry last. For the front door ``home`` is the whole list while a stand in acts."""
    held = home if front else None
    if held:
        listed = [held.hive]
    if not listed:
        return hives
    found = {hive["id"]: hive for hive in hives}
    order = listed if front else [*listed[1:], *listed[:1]]
    beating = [found[name] for name in order if name in found and live(found[name], now)]
    if not beating:
        waited = STAND_IN_HOLDS.format(seat=held.seat, hive=held.hive) if held else ""
        return Wait(waited or NO_MASTER_HIVE.format(hives=", ".join(listed)), MASTER)
    taking = [hive for hive in beating if hive.get("draining") != YES] or beating[:1]
    roomy = [hive for hive in taking if (room := hive.get(MEMORY_ROOM)) is None or room > 0]
    chosen = (roomy or taking)[0]
    return [{**chosen, "excluded": [role for role in chosen["excluded"] if role != MASTER]}]


def master_home_refusal(
    hives: list[dict[str, Any]],
    listed: list[str],
    host: str,
    now: int,
    front: bool = True,
    home: Home | None = None,
) -> str:
    """Why a master may not start on this host under the master hive list, or a front door while a stand in acts for
    ``home``, empty when it may."""
    chosen = master_hosts(hives, listed, now, front, home)
    if isinstance(chosen, Wait):
        return chosen.reason
    if (listed or (home and front)) and chosen[0]["id"] != host:
        return OFF_MASTER_HIVE.format(host=host, hive=chosen[0]["id"])
    return ""


def round_robin(hives: list[dict[str, Any]], nodes: int, repo: str, now: int) -> list[dict[str, Any]]:
    chosen = sorted((hive for hive in hives if live(hive, now) and repository(hive, repo)), key=lambda hive: hive["id"])
    return [{**hive, SPREAD: hive["agents"] + hive.get(PLACED, 0)} for hive in chosen[: nodes or None]]


FIRST_ROOM, FIRST_REFUSAL = "first_room", "first_refusal"
ROOM_CHECK = 1


def first(role: str, hive: dict) -> bool:
    return SPREAD not in hive and role in hive.get("prefer", {}) and FIRST_ROOM in hive


def _room(hive: dict, role: str) -> int:
    return hive[FIRST_ROOM] if first(role, hive) else hive["room"]


def refusal(hive: dict, role: str) -> str | None:
    return hive[FIRST_REFUSAL] if first(role, hive) else hive.get("refusal")


def _refused(reason: str, hives: list[dict], role: str) -> str:
    held = "; ".join(f"{hive['id']} {refusal(hive, role)}" for hive in hives if refusal(hive, role))
    return f"{reason}: {held}" if held else reason


def _holds(logins: dict[str, Any], harness: str, key: str) -> bool:
    return harness in logins and account_key(logins[harness]) == key


def master_accounts(hive: dict[str, Any], harness: str) -> list[str]:
    if hive.get("master_logins"):
        return [item["account"] for item in hive["master_logins"] if item["harness"] == harness]
    account = hive["master_login"].get(harness)
    return [account] if account else []


def slave_wait(account: str) -> str:
    return f"{SLAVE_LOGIN_WAIT}: {account or 'no account'} is closed or not stored on its hive"


def hosts_login(hive: dict[str, Any]) -> bool:
    """Whether an open hive has a claude ai login a master can be placed on. The native login counts only on a hive too
    old to report its stored ones."""
    native = hive.get("master_login_enabled") != YES and (hive.get("interactive") or {}).get("claude")
    return hive.get("draining") != YES and bool(master_accounts(hive, "claude") or native)


def class_login_mark(version: object) -> str:
    """What a hive writes beside its release when it starts a class on a login slot; an older release that takes the
    hive back leaves the mark of the newer one, which then no longer fits."""
    return f"since {version}"


def starts_class_logins(hive: dict[str, Any]) -> bool:
    return hive.get(CLASS_LOGINS) == class_login_mark(hive.get("version"))


def class_logins(hives: list[dict[str, Any]], first: int, closed: frozenset[str], floor: float) -> list[str]:
    """The stored claude ai logins with more than ``floor`` percent of their week left a class may start on, each once:
    from slot ``first`` upwards and round, or in the order the hives try them."""
    rows = [row for hive in hives for row in hive.get("master_logins", ()) if row["harness"] == CLAUDE]
    if first:
        rows.sort(key=lambda row: (row.get("slot", 0) < first, row.get("slot", 0)))
    week = [row["account"] for row in rows if row.get("week_left") is None or row["week_left"] > floor]
    return list(dict.fromkeys(account for account in week if account_key(account) not in closed))


def of_class(hives: list[dict[str, Any]], named: str) -> list[dict[str, Any]]:
    """The hives a class setting names by id or by name, all of them for any."""
    wanted = set(named.split(","))
    return [hive for hive in hives if "any" in wanted or wanted & {hive["id"], hive.get("name")}]


def _checks(
    role: str, harness: str, slot: str, route_kind: str, repo: str, kind: str = HIVE
) -> list[tuple[Callable[[dict[str, Any]], bool], str]]:
    key = account_key(slot)
    return [
        (
            lambda hive: (
                route_kind == MASTER_LOGIN
                or any(item["harness"] == harness and account_key(item["account"]) == key for item in hive["slots"])
            ),
            f"no {kind} for {role} advertises the {harness} slot {slot}",
        ),
        (lambda hive: role == MASTER or _room(hive, role) > 0, f"no {kind} for {role} {HAS_ROOM}"),
        (lambda hive: bool(repository(hive, repo)), f"no {kind} for {role} lists the repo {repo}"),
        (
            lambda hive: route_kind != INTERACTIVE or _holds(hive["interactive"], harness, key),
            f"no {kind} for {role} holds the {harness} login for {slot}",
        ),
        (
            lambda hive: (
                route_kind != MASTER_LOGIN
                or any(account_key(account) == key for account in master_accounts(hive, harness))
            ),
            f"no {kind} for {role} holds the {harness} master login for {slot}",
        ),
    ]


def _order(role: str) -> Callable[[dict], tuple]:
    return lambda hive: (
        hive[SPREAD] if SPREAD in hive else hive["prefer"].get(role, UNRANKED),
        hive["agents"] / max(hive["max_agents"], 1),
        hive["ephemeral"] == YES,
        hive["id"],
    )


def _pick(
    role: str, harness: str, slot: str, route_kind: str, repo: str, candidates: list[dict], kind: str = HIVE
) -> Choice | Wait:
    ranked = [hive for hive in candidates if SPREAD not in hive and role in hive["prefer"]]
    preferred = min(ranked, key=_order(role)) if ranked else None
    spill = None
    for index, (check, reason) in enumerate(_checks(role, harness, slot, route_kind, repo, kind)):
        kept = [hive for hive in candidates if check(hive)]
        if not kept:
            return Wait(_refused(reason, candidates, role) if index == ROOM_CHECK else reason)
        if preferred is not None and spill is None and not check(preferred):
            spill = Spill(preferred["id"], (refusal(preferred, role) or reason) if index == ROOM_CHECK else reason)
        candidates = kept
    return Choice(min(candidates, key=_order(role))["id"], spill=spill)


def unhosted(role: str, hives: list[dict[str, Any]], now: int, aliases: tuple[str, ...] = ()) -> Spill | None:
    ranked = [hive for hive in hives if SPREAD not in hive and role in hive["prefer"]]
    if not ranked:
        return None
    preferred = min(ranked, key=_order(role))
    if not live(preferred, now):
        return Spill(preferred["id"], f"its heartbeat is older than {LIVE_MS // 1000} seconds")
    if preferred.get("draining") == YES:
        return Spill(preferred["id"], "it is draining")
    if {role, *aliases} & set(preferred["excluded"]):
        return Spill(preferred["id"], f"it excludes {role}")
    if floor := outdated(role, preferred, aliases):
        return Spill(preferred["id"], OUTDATED.format(release=preferred.get("version"), floor=floor, role=role))
    return None


def choose(
    role: str, harness: str, slot: str, route_kind: str, repo: str, hives: list[dict], now: int
) -> Choice | Wait:
    picked = _choose(role, harness, slot, route_kind, repo, hives, now)
    if isinstance(picked, Choice) and picked.spill is None:
        return replace(picked, spill=unhosted(role, hives, now))
    return picked


def _choose(
    role: str, harness: str, slot: str, route_kind: str, repo: str, hives: list[dict], now: int
) -> Choice | Wait:
    candidates = [hive for hive in hives if live(hive, now) and hosts(role, hive)]
    if not candidates:
        return Wait(f"no live hive takes {role}")
    ui_first = role in UI_ROLES
    if not ui_first:
        return _pick(role, harness, slot, route_kind, repo, candidates)
    first = [hive for hive in candidates if (hive["ui"] == YES) == ui_first]
    rest = [hive for hive in candidates if (hive["ui"] == YES) != ui_first]
    if not rest:
        return _pick(role, harness, slot, route_kind, repo, first)
    kind = UI_HIVE if ui_first else HEADLESS
    picked = (
        _pick(role, harness, slot, route_kind, repo, first, kind) if first else Wait(f"no live {kind} takes {role}")
    )
    if isinstance(picked, Choice) or role != MASTER:
        return picked
    fallback = _pick(role, harness, slot, route_kind, repo, rest)
    return Choice(fallback.hive, picked.reason) if isinstance(fallback, Choice) else picked


def place(role: str, harness: str, slot: str, route_kind: str, repo: str, hives: list[dict], now: int) -> str | Wait:
    chosen = choose(role, harness, slot, route_kind, repo, hives, now)
    return chosen.hive if isinstance(chosen, Choice) else chosen


def overflow(role: str, waited: Wait, local_agents: int, local_max: int, reserved: int = 0) -> Choice | Wait:
    if role in UI_ROLES:
        return waited
    if local_agents + reserved >= local_max:
        return local_full(waited, local_agents, local_max, reserved)
    return Choice(LOCAL_MACHINE, waited.reason)


def local_full(waited: Wait, local_agents: int, local_max: int, reserved: int) -> Wait:
    kept = f" with {reserved} kept for waiting workstation tasks" if reserved else ""
    return Wait(f"{waited.reason}{LOCAL_FULL}{local_agents} of its {local_max} agents{kept}")


def _private_master(hive: dict[str, Any], harness: str, front: bool) -> bool:
    """Whether a master on this hive takes only the logins the hive stored: every Claude master, and the front door of
    another harness."""
    if harness == CLAUDE:
        return bool(master_accounts(hive, harness)) or hive.get("master_login_enabled") == YES
    return front and bool(master_accounts(hive, harness))


def _open_master_login(
    hive: dict[str, Any], harness: str, login: str, closed: frozenset[str], front: bool
) -> str | None:
    """The first open login the hive stored. On a hive that stored none the front door gets an unnamed one, whose launch
    signs a login in."""
    return next(
        (
            account
            for account in master_accounts(hive, harness) or ([""] if front else [])
            if login in ("", account) and account_key(account) not in closed
        ),
        None,
    )


def _master_slots(hive: dict[str, Any], harness: str, closed: frozenset[str]) -> list[dict[str, Any]]:
    """The hive's open token slots a master may take: none for Claude, whose masters run on a claude ai login only."""
    if harness == CLAUDE:
        return []
    return [
        slot
        for slot in hive["slots"]
        if slot["harness"] == harness
        and slot["kind"] in ("subscription", "api")
        and account_key(slot["account"]) not in closed
    ]


def place_master(
    harness: str,
    login: str,
    repo: str,
    hives: list[dict[str, Any]],
    now: int,
    front: bool = False,
    closed: frozenset[str] = frozenset(),
) -> MasterPlacement | Wait:
    """Place a master on a hive, never on an account whose key is in ``closed``, and a Claude one only on a claude ai
    login."""
    hosting = [hive for hive in hives if live(hive, now) and hosts(MASTER, hive)]
    if not hosting:
        return Wait(f"no live hive takes {MASTER}")
    listing = [hive for hive in hosting if repository(hive, repo)]
    if not listing:
        return Wait(f"no {HIVE} for {MASTER} lists the repo {repo}")
    candidates = []
    for hive in listing:
        headless, order = hive["ui"] != YES, _order(MASTER)(hive)
        if _private_master(hive, harness, front):
            account = _open_master_login(hive, harness, login, closed, front)
            if account is not None:
                placed = MasterPlacement(hive["id"], account, MASTER_LOGIN, False)
                candidates.append((headless, not account, order, account, placed))
            continue
        native = hive["interactive"].get(harness)
        if front and native and login in ("", native) and account_key(native) not in closed:
            placed = MasterPlacement(hive["id"], native, INTERACTIVE, False)
            candidates.append((headless, False, order, native, placed))
        for slot in _master_slots(hive, harness, closed):
            placed = MasterPlacement(hive["id"], slot["account"], slot["kind"], False)
            candidates.append((headless, True, order, slot["account"], placed))
    if candidates:
        return min(candidates, key=lambda candidate: candidate[:4])[4]
    if login:
        return Wait(f"no {HIVE} for {MASTER} holds the {harness} login for {login}")
    return Wait(NO_MASTER_LOGIN if harness == CLAUDE else f"no {HIVE} for {MASTER} advertises a {harness} slot")
