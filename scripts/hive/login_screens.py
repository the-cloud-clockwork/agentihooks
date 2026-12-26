"""A Claude master or slave of this machine whose pane shows Login expired as its last reply: the front door seat of
its swarm gets one inbox item for the episode, the keeper pass of the master logins is asked for at once, and the
session is told to go on once its slot holds an access that has not ended and nothing is typed in its pane."""

import json
import socket
import sys
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from hooks import config as hooks_config
from scripts import aicode_tokens
from scripts import master_claude_login as login
from scripts.herdr_host import agent_name
from scripts.hive import master_login_recovery
from scripts.routing import login_expiry
from scripts.swarm import pane
from scripts.swarm.store import MASTER, SLAVE, RedisStore

if TYPE_CHECKING:
    from scripts.inbox.record_client import StoreClient
    from scripts.swarm.store import AgentRecord

STATE = "login-screens.json"
TAIL_LINES = 40
AGAIN_S = 60.0
EPISODE_S = 24 * 3600.0
SHOWN = (
    "{name} on {host} shows Login expired on {slot}. The hive service there takes the stored login again and tells "
    "the session to go on once the slot holds one that has not ended. Sign the slot in again where the stored login "
    "has ended too."
)
GO_ON = "The claude ai login of your slot is back. Go on with what you were doing."
FAILED = "hive login screens failed ({kind}: {error}); retrying next beat"

Tell = Callable[[str, str, float, str], bool]
Episodes = dict[str, dict[str, float]]


def _state() -> Path:
    return Path(hooks_config.AGENTIHOOKS_HOME) / STATE


def episodes() -> Episodes:
    """The sessions that show the screen, each with the start of its episode, whether the front door has its item
    and when the session was last told to go on. Kept in a file, so a restart of the hive service tells nobody twice."""
    try:
        found: object = json.loads(_state().read_text())
    except (OSError, ValueError):
        return {}
    return cast("Episodes", found) if isinstance(found, dict) else {}


def _slot(name: str) -> int | None:
    return next((number for number in login.numbers() if name in login.holders(login.root(number))), None)


def _usable(number: int | None, now: float) -> bool:
    grant = login.slot_grant(number) if number else {}
    return bool(grant.get("accessToken")) and login.order(grant)[1] > now * 1000


def sessions(redis: "StoreClient", herdr: Any) -> list[tuple[str, "AgentRecord"]]:
    """The Claude masters and slaves of every swarm that are live in a pane of this machine."""
    store = RedisStore(redis)
    found = [
        (slug, agent)
        for slug in store.slugs()
        for agent in store.agents(slug)
        if agent.lane in (MASTER, SLAVE) and agent.harness == "claude"
    ]
    if not found:
        return []
    live = herdr.live_names(others=False)
    return [(slug, agent) for slug, agent in found if agent.name in live]


def _session(slug: str, agent: "AgentRecord", herdr: Any, now: float, episode: dict[str, float], tell: Tell) -> bool:
    """Whether the session shows the screen, with its ``episode`` brought up to this beat: a new episode asks for the
    keeper pass at once and tells the front door seat once; the session is told to go on, at most once in AGAIN_S,
    once its slot holds an access that has not ended and nothing is typed. A pane that cannot be read keeps its
    episode as it is."""
    try:
        tail = herdr.pane_tail(agent.pane_id or agent_name(agent.name), TAIL_LINES)
    except Exception:
        return bool(episode)
    if not pane.login_expired(agent.harness, tail):
        return False
    number = _slot(agent.name)
    if "since" not in episode:
        episode["since"] = now
        master_login_recovery.due.set()
    if not episode.get("item"):
        slot = f"master login slot {number}" if number else "its master login slot"
        text = SHOWN.format(name=agent.name, host=socket.gethostname(), slot=slot)
        episode["item"] = float(tell(slug, agent.name, episode["since"], text))
    rested = now - episode.get("told", 0.0) >= AGAIN_S
    if _usable(number, now) and rested and not pane.typed_input(tail) and not herdr.nudge(agent, GO_ON):
        episode["told"] = now
    return True


def _keep(state: Episodes) -> Episodes:
    _state().parent.mkdir(parents=True, exist_ok=True)
    aicode_tokens.atomic_write(_state(), json.dumps(state).encode(), login.PRIVATE_FILE)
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


def beat(redis: "StoreClient", herdr: Any, now: float) -> None:
    """One beat over the sessions of this machine. A fault here is named and never ends the beat of the hive."""
    try:
        step(sessions(redis, herdr), herdr, now)
    except Exception as exc:
        print(FAILED.format(kind=type(exc).__name__, error=exc), file=sys.stderr)
