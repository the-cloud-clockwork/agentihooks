"""A Claude seat on a claude ai login of this machine whose pane shows Login expired as its last reply: the front
door seat of its swarm gets one inbox item for the episode, the keeper pass of the master logins is asked for at once, and the
session is told to go on once its slot holds an access that has not ended and nothing is typed in its pane. One that
shows OAuth token revoked was refused before its access ended: its slot must also hold another login by then."""

import json
import socket
import sys
from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypedDict, cast

from hooks import config as hooks_config
from scripts import aicode_tokens, master_login_history
from scripts import master_claude_login as login
from scripts.herdr_host import agent_name
from scripts.hive import master_login_recovery, refused_logins
from scripts.routing import login_expiry
from scripts.routing.slots import account_key
from scripts.swarm import pane, seat_classes
from scripts.swarm.store import RedisStore

if TYPE_CHECKING:
    from scripts.inbox.record_client import StoreClient
    from scripts.swarm.store import AgentRecord

STATE = "login-screens.json"
LOGINS = "slot-logins.json"
TAIL_LINES = 40
AGAIN_S = 60.0
EPISODE_S = 24 * 3600.0
SHOWN = (
    "{name} on {host} shows Login expired on {slot}. The hive service there takes the stored login again and tells "
    "the session to go on once the slot holds one that has not ended. Sign the slot in again where the stored login "
    "has ended too."
)
REFUSED = (
    "{name} on {host} shows OAuth token revoked on {slot}. The hive service there takes the stored login again and "
    "tells the session to go on once the slot holds another login than the refused one. Sign the slot in again where "
    "the session stays on that line."
)
GO_ON = "The claude ai login of your slot is back. Go on with what you were doing."
FAILED = "hive login screens failed ({kind}: {error}); retrying next beat"
MOVED = "hive master login moved: the record of {name} of {slug} names the account of slot {number} now"
SWITCHED = (
    "{name} on {host} had lost its login for good: master login slot {number} was signed in to another account. "
    "The hive service there took the stored login, the session answers again and its record names the account of "
    "the slot. The tick asks a master for its handoff and starts a slave anew."
)

Tell = Callable[[str, str, float, str], bool]
Told = Callable[[str, str, int, str, str], bool]
Put = Callable[[str, "AgentRecord"], object]
Episodes = dict[str, dict[str, float]]


class Held(TypedDict):
    login: str
    since: float
    told: list[str]


def _load(name: str) -> dict[str, Any]:
    try:
        found: object = json.loads((Path(hooks_config.AGENTIHOOKS_HOME) / name).read_text())
    except (OSError, ValueError):
        return {}
    return cast("dict[str, Any]", found) if isinstance(found, dict) else {}


def _save(name: str, doc: Mapping[str, object]) -> None:
    path = Path(hooks_config.AGENTIHOOKS_HOME) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    aicode_tokens.atomic_write(path, json.dumps(doc).encode(), login.PRIVATE_FILE)


def episodes() -> Episodes:
    """The sessions that show the screen, each with the start of its episode, whether the front door has its item
    and when the session was last told to go on. Kept in a file, so a restart of the hive service tells nobody twice."""
    return cast("Episodes", _load(STATE))


def _held(number: int | None, now: float) -> Held:
    """The login slot ``number`` holds, by its digest, with the beat that first saw it replace another one and the
    sessions told to go on on it. The first login seen of a slot replaced none, so its time is 0, and a slot whose
    login file was emptied keeps the last one, so the same login put back is no other one."""
    logins = _load(LOGINS)
    held = cast("Held", logins.get(str(number)) or Held(login="", since=0.0, told=[]))
    found = login.digest(login.slot_grant(number)) if number else ""
    if found and found != held["login"]:
        held = Held(login=found, since=now if held["login"] else 0.0, told=[])
        _save(LOGINS, {**logins, str(number): held})
    return held


def _slot(name: str) -> int | None:
    return next((number for number in login.numbers() if name in login.holders(login.root(number))), None)


def _usable(number: int | None, now: float) -> bool:
    grant = login.slot_grant(number) if number else {}
    return bool(grant.get("accessToken")) and login.order(grant)[1] > now * 1000


def sessions(redis: "StoreClient", herdr: Any) -> list[tuple[str, "AgentRecord"]]:
    """The Claude seats on a claude ai login, of every swarm, that are live in a pane of this machine."""
    store = RedisStore(redis)
    found = [
        (slug, agent)
        for slug in store.slugs()
        for agent in store.agents(slug)
        if agent.harness == "claude" and seat_classes.on_login(agent, partial(store.config, slug))
    ]
    if not found:
        return []
    live = herdr.live_names(others=False)
    return [(slug, agent) for slug, agent in found if agent.name in live]


def _session(slug: str, agent: "AgentRecord", herdr: Any, now: float, episode: dict[str, float], tell: Tell) -> bool:
    """Whether the session shows the screen, with its ``episode`` brought up to this beat: a new episode asks for the
    keeper pass at once and tells the front door seat once; the session is told to go on, at most once in AGAIN_S,
    once its slot holds an access that has not ended and nothing is typed. A session whose login was refused before
    its end is told once for each login, and only on one that came in at most AGAIN_S before the line was first seen,
    or later: the slot may take another login between the refusal and the beat that sees it. A pane that cannot be
    read keeps its episode as it is."""
    number = _slot(agent.name)
    held = _held(number, now)
    try:
        tail = herdr.pane_tail(agent.pane_id or agent_name(agent.name), TAIL_LINES)
    except Exception:
        return bool(episode)
    line = pane.login_expired(agent.harness, tail)
    if not line:
        return False
    refused = line == pane.LOGIN_REVOKED
    if "since" not in episode:
        episode["since"] = now
        master_login_recovery.due.set()
    if number is not None:
        reason = "revoked" if refused else "expired"
        seen = episode.setdefault(f"{reason}_seen", now)
        if not episode.get(f"{reason}_recorded") and master_login_history.record(
            login.root(number), "refused", f"running session {agent.name}: {reason}", at=seen
        ):
            episode[f"{reason}_recorded"] = 1.0
    if not episode.get("item"):
        slot = f"master login slot {number}" if number else "its master login slot"
        text = (REFUSED if refused else SHOWN).format(name=agent.name, host=socket.gethostname(), slot=slot)
        episode["item"] = float(tell(slug, agent.name, episode["since"], text))
    rested = now - episode.get("told", 0.0) >= AGAIN_S
    another = agent.name not in held["told"] and held["since"] >= episode["since"] - AGAIN_S
    ready = _usable(number, now) and rested and (another or not refused)
    if ready and not pane.typed_input(tail) and not herdr.nudge(agent, GO_ON):
        episode["told"] = now
        told = sorted({*held["told"], agent.name})
        if told != held["told"]:
            _save(LOGINS, {**_load(LOGINS), str(number): {**held, "told": told}})
    return True


def _keep(state: Episodes) -> Episodes:
    _save(STATE, state)
    return dict(state)


def step(hosted: Iterable[tuple[str, "AgentRecord"]], herdr: Any, now: float, tell: Tell = login_expiry.shown) -> None:
    """One beat over ``hosted``, each session on its own: a fault for one is named, keeps its episode and leaves the
    others their beat, and the episodes are written as they change. An episode of a session this beat does not list
    is carried on, and every episode ends by itself after EPISODE_S."""
    written = episodes()
    state: Episodes = {name: found for name, found in written.items() if now - found.get("since", now) < EPISODE_S}
    for slug, agent in hosted:
        episode = dict(state.get(agent.name) or {})
        try:
            shows = _session(slug, agent, herdr, now, episode, tell)
        except Exception as exc:
            print(FAILED.format(kind=type(exc).__name__, error=exc), file=sys.stderr)
            shows = bool(episode)
        state = {name: found for name, found in state.items() if name != agent.name}
        if shows:
            state[agent.name] = episode
        if state != written:
            written = _keep(state)
    if state != written:
        _keep(state)


def moves(hosted: Iterable[tuple[str, "AgentRecord"]], put: Put, tell: Told = login_expiry.moved) -> None:
    """Write the account of its slot into the swarm record of each hosted session whose login was replaced under it
    by one of another account, once the front door seat has its one information line, and print one log line; both
    name session and slot. Where the record names the old account again it is written again, and a line or a record
    that failed is tried again next beat. The tick then asks such a master for its handoff and retires such a slave.
    A slot is settled once none of its noted sessions holds it any more."""
    listed = list(hosted)
    for number, names in login.moved().items():
        account = login.login_account(number)
        for slug, agent in listed:
            if agent.name not in names or not account or account_key(agent.account) == account_key(account):
                continue
            try:
                text = SWITCHED.format(name=agent.name, host=socket.gethostname(), number=number)
                if tell(slug, agent.name, number, account, text):
                    put(slug, replace(agent, account=account))
                    print(MOVED.format(name=agent.name, slug=slug, number=number), file=sys.stderr)
            except Exception as exc:
                print(FAILED.format(kind=type(exc).__name__, error=exc), file=sys.stderr)
        login.unnote(number)


def beat(redis: "StoreClient", herdr: Any, now: float) -> None:
    """One beat over the sessions of this machine: the moved ones first, then the screens, then those on a refused
    login. A fault in one is named, leaves the others their beat and never ends the beat of the hive."""
    try:
        hosted, store = sessions(redis, herdr), cast("Any", RedisStore(redis))
    except Exception as exc:
        print(FAILED.format(kind=type(exc).__name__, error=exc), file=sys.stderr)
        return
    for work in (
        lambda: moves(hosted, store.put_agent),
        lambda: step(hosted, herdr, now),
        lambda: refused_logins.step(redis, hosted, herdr, now, episodes()),
    ):
        try:
            work()
        except Exception as exc:
            print(FAILED.format(kind=type(exc).__name__, error=exc), file=sys.stderr)
