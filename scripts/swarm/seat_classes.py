"""The settings of each agent class: the hives it may run on, the login its seats start on and their Remote Control."""

import argparse
import re
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, cast

from hooks.context import agent_class
from scripts.swarm import naming

PREFIX = "class."
FIELDS = ("hives", "login", "remote")
HIVES, LOGIN, REMOTE = FIELDS
KEY = re.compile(rf"class\.([a-z][a-z0-9-]*)\.({'|'.join(FIELDS)})")
MASTER, SLAVE = naming.MASTER_KINDS
ANY, POOL, SLOTS, SLOT, OF_MASTER, ON, OFF = "any", "pool", "slots", "slot:", "master", "on", "off"
COMMON = {HIVES: ANY, LOGIN: POOL, REMOTE: OFF}
DEFAULTS: dict[str, dict[str, str]] = {
    MASTER: {HIVES: ANY, LOGIN: SLOTS, REMOTE: ON},
    SLAVE: {HIVES: ANY, LOGIN: OF_MASTER, REMOTE: OFF},
    **dict.fromkeys(("expert", "dispatcher", "engineer", "ci", "planner", "unclassified"), COMMON),
}
TITLE = re.compile(rf"(?:{'|'.join(naming.TYPES.values())}) \d{{4,}} · \S+ · \S+")
FORM = "class.<name>.hives=any|<hive>,<hive>, class.<name>.login=pool|slots|slot:<N>, class.<name>.remote=on|off"
REFUSED = "only the operator, a master or the slave of the front door sets the agent classes"
BAD_KEY = "{key} is no class setting: a class name is lowercase letters, digits and dashes; set takes " + FORM
BAD_HIVES = "{key} takes any or a comma list of distinct hive names, not {value!r}"
BAD_LOGIN = "{key} takes pool, slots or slot:<N>, not {value!r}"
BAD_REMOTE = "{key} takes on or off, not {value!r}"
NO_LOGIN = "{key}: login slot {number} holds no claude ai login on this machine"
MASTER_LOGIN = "{key} stays slots: a master runs on the claude ai login of the current slot, never on a pool token"
SLAVE_FOLLOWS = "{key} cannot be set: a slave runs on the login of its master, without Remote Control"
NO_ROOM = "no stored claude ai login has quota left for this seat"
NO_HIVE = "no hive its class may run on offers this seat a claude ai login with quota left"
HUB_LOGIN = "master-login"
LOGIN_ROUTES = (HUB_LOGIN, "interactive")


@dataclass(frozen=True)
class Settings:
    name: str
    hives: str
    login: str
    remote: str


@dataclass(frozen=True)
class Seated:
    """What one start of a seat gets from its class; an empty title leaves the session its agent name."""

    name: str
    login: str
    remote: str
    title: str = ""


def slotted(login: str) -> bool:
    return login == SLOTS or login.startswith(SLOT)


def slot(login: str) -> int:
    """The slot a login setting starts from, 0 when it names none."""
    number = login.removeprefix(SLOT)
    return int(number) if login.startswith(SLOT) and number.isdecimal() else 0


def profile_login(profile: str) -> str:
    """The login a profile holds by itself, whatever swarm it runs in."""
    return SLOTS if profile == MASTER else ""


def _rows(config: Any) -> dict[str, dict[str, str]]:
    rows: dict[str, dict[str, str]] = getattr(config, "classes", {})
    return {name: {field: row[field] for field in FIELDS if field in row} for name, row in rows.items()}


def settings(config: Any, lane: str, profile: str = "") -> Settings:
    """The settings of the class of an agent; what its own row leaves open is read from the class of its lane. Only a
    lane makes a master or a slave, never a profile on another lane."""
    base = agent_class.of_agent(lane, "")
    own = agent_class.of_agent(lane, profile)
    return _resolved(_rows(config), base if own in naming.MASTER_KINDS else own, base)


def _resolved(rows: Mapping[str, Mapping[str, str]], name: str, base: str) -> Settings:
    return Settings(name, **{**DEFAULTS.get(base, COMMON), **rows.get(base, {}), **rows.get(name, {})})


def starts_on_slot(held: Settings) -> bool:
    """Whether a class other than the master's starts on a login slot."""
    return slotted(held.login) and held.name != MASTER


def class_on_login(store: Any, slug: str, agent: Any) -> bool:
    """Whether a running seat of a class other than the master's and the slave's sits on a stored claude ai login: a hub
    ordered it there, or it started there itself, which the bare login of a class on the pool looks like, so only then
    its settings are read."""
    if agent.lane in naming.MASTER_KINDS or agent.harness != "claude" or agent.route_kind not in LOGIN_ROUTES:
        return False
    return agent.route_kind == HUB_LOGIN or slotted(settings(store.config(slug), agent.lane, agent.profile).login)


def on_login(store: Any, slug: str, agent: Any) -> bool:
    """Whether a running seat sits on a stored claude ai login, as a master and a slave always do."""
    seated = agent.lane in naming.MASTER_KINDS or naming.master_lane(agent.name)
    return seated or class_on_login(store, slug, agent)


def tied(held: Settings) -> str:
    """The hives a class is tied to. A master's are the master hives and a slave's the hive of its master, which their
    own placement reads."""
    return ANY if held.name in naming.MASTER_KINDS else held.hives


def takes(config: Any, lane: str, hive: Mapping[str, Any]) -> bool:
    """Whether the class of a lane may run on a hive."""
    named = set(tied(settings(config, lane)).split(","))
    return ANY in named or bool(named & {hive["id"], hive.get("name")})


def _login(found: Settings, ordered: str) -> str:
    if not ordered or found.name == SLAVE:
        return found.login
    if ordered == HUB_LOGIN:
        return found.login if slotted(found.login) else SLOTS
    return POOL if slotted(found.login) else found.login


def seated(config: Any, lane: str, profile: str, name: str, seat: str, ordered: str) -> Seated:
    """What a start gets. A start the hub ordered runs on the route of its order, ``ordered``, unless it is a
    master's: a claude ai login, or the pool account the order names."""
    found = settings(config, lane, profile)
    if found.name == MASTER:
        from scripts.swarm_v2 import masters

        return Seated(MASTER, found.login, found.remote, masters.title(config.slug, seat))
    login = _login(found, ordered)
    shown = title(name, seat, config.slug) if found.remote == ON and slotted(login) else ""
    return Seated(found.name, login, found.remote, shown)


def title(name: str, seat: str, slug: str) -> str:
    """The Remote Control title of an agent that is no master: its kind and number, its seat, then its swarm."""
    parsed: naming.AgentName | None = cast(Any, naming).parse(name)
    if parsed is None:
        return name
    return f"{parsed.kind} {parsed.number:04d} · {seat.partition('@')[0] or parsed.kind} · {slug}"


def is_title(text: str) -> bool:
    return TITLE.fullmatch(text) is not None


def blocker(login: str) -> str:
    """Why a start on a login slot waits: every stored login has used its week."""
    from scripts import master_claude_login

    if not slotted(login):
        return ""
    now = time.time()
    drained = [master_claude_login.drained(account, now) for account in master_claude_login.logins().values()]
    return NO_ROOM if all(drained) else ""


def taken(
    store: Any, args: argparse.Namespace, pairs: list[str], changes: dict[str, Any], caller: Callable[..., str]
) -> list[str]:
    """Add what the class pairs of one set ask for to its changes and return the other pairs. ``caller`` names who
    asks, or refuses."""
    from scripts.swarm.store import SwarmError
    from scripts.swarm_v2 import slave_seats

    asked = [pair for pair in pairs if pair.startswith(PREFIX)]
    if not asked:
        return pairs
    by = caller(store, args, REFUSED)
    if by != naming.OPERATOR and not slave_seats.sets_lanes(by, lambda: store.redis):
        raise SwarmError(REFUSED)
    try:
        changes.update(change(asked, store.config(args.slug)))
    except ValueError as exc:
        raise SwarmError(str(exc)) from exc
    return [pair for pair in pairs if pair not in asked]


def change(pairs: Iterable[str], config: Any) -> dict[str, Any]:
    """The config change the class pairs of one set ask for; an empty value clears its field. A ValueError says why a
    pair is refused. The hives of the master class are the master hives of the swarm, kept once."""
    changes: dict[str, Any] = {}
    rows: dict[str, dict[str, str]] = {name: dict(row) for name, row in getattr(config, "classes", {}).items()}
    for pair in pairs:
        key, _, value = pair.partition("=")
        found = KEY.fullmatch(key)
        if found is None:
            raise ValueError(BAD_KEY.format(key=key))
        name, field = found.groups()
        _check(key, name, field, value)
        if (name, field) == (MASTER, HIVES):
            changes["master_hives"] = "none" if value in ("", ANY) else value
            continue
        rows[name] = {**rows.get(name, {}), field: value}
        changes["classes"] = {
            kept: {part: text for part, text in row.items() if text} for kept, row in rows.items() if any(row.values())
        }
    return changes


def _check(key: str, name: str, field: str, value: str) -> None:
    if name == SLAVE and field != HIVES:
        raise ValueError(SLAVE_FOLLOWS.format(key=key))
    if name == MASTER and field == LOGIN and value not in ("", SLOTS):
        raise ValueError(MASTER_LOGIN.format(key=key))
    if value:
        CHECKS[field](key, value)


def _check_hives(key: str, value: str) -> None:
    from scripts.hive.registry import HIVE_ID

    hives = value.split(",")
    if len(set(hives)) != len(hives) or not all(HIVE_ID.fullmatch(hive) for hive in hives):
        raise ValueError(BAD_HIVES.format(key=key, value=value))


def _check_login(key: str, value: str) -> None:
    from scripts import master_claude_login

    if value in (POOL, SLOTS):
        return
    asked = value.removeprefix(SLOT)
    if not value.startswith(SLOT) or not (asked.isascii() and asked.isdigit()):
        raise ValueError(BAD_LOGIN.format(key=key, value=value))
    if int(asked) not in master_claude_login.numbers():
        raise ValueError(master_claude_login.SLOT_RANGE.format(number=asked, cap=master_claude_login.MAX_SLOTS))
    if int(asked) not in master_claude_login.logins():
        raise ValueError(NO_LOGIN.format(key=key, number=asked))


def _check_remote(key: str, value: str) -> None:
    if value not in (ON, OFF):
        raise ValueError(BAD_REMOTE.format(key=key, value=value))


CHECKS: dict[str, Callable[[str, str], None]] = {HIVES: _check_hives, LOGIN: _check_login, REMOTE: _check_remote}


def _row(config: Any, name: str) -> dict[str, str]:
    row = _rows(config).get(name, {})
    hives = ",".join(config.master_hives) if name == MASTER else ""
    return {**row, HIVES: hives} if hives else row


def reading(config: Any, key: str) -> str:
    """The set value of one class key, or unset."""
    found = KEY.fullmatch(key)
    return (_row(config, found[1]).get(found[2]) if found else "") or "unset"


def readings(config: Any, pairs: Iterable[str]) -> dict[str, str]:
    """The set value of each class key the pairs of one set name."""
    keys = [pair.partition("=")[0] for pair in pairs if pair.startswith(PREFIX)]
    return {key: reading(config, key) for key in keys}


def command(store: Any, args: argparse.Namespace) -> None:
    """agentihooks swarm <slug> classes."""
    print(report(store.config(args.slug)))


def report(config: Any) -> str:
    """One line for each class: what is set, and what a start of it runs with now."""
    return "\n".join(_line(config, name) for name in dict.fromkeys([*DEFAULTS, *sorted(_rows(config))]))


def _line(config: Any, name: str) -> str:
    row, held = _row(config, name), _resolved(_rows(config), name, name)
    given = " ".join(f"{field}={row[field]}" for field in FIELDS if field in row) or "nothing"
    remote = held.remote if slotted(held.login) else OFF
    placed = row.get(HIVES, held.hives)
    return f"{name}  set {given}  runs {HIVES}={placed} {LOGIN}={held.login} {REMOTE}={remote}"
