"""The master pass after an outage: once a swarm has had no live master for the down window, force a master launch;
when that launch fails, promote one live engineer whose only purpose is restoring the master, until one binds."""

import json
import os
from collections.abc import Callable
from typing import Any

from scripts.inbox.seats import seat_address
from scripts.inbox.store import InboxStore
from scripts.swarm import master_alarm, master_refusals, master_start, operator_grace
from scripts.swarm.store import MASTER, AgentRecord, RedisStore, SwarmError
from scripts.swarm_v2 import masters

KEY = "master-outage"
OWED = "owed"
SENDER = "swarm"
FORCED = "master down {minutes} minutes, forced a master launch"
NO_HOOK = "the forced master launch reported no hook within two minutes"
NO_LAUNCH = "no master launched"
SUSPECT = "suspect"
STARTING = "starting"
PROMPT = (
    "PROMOTED: swarm {slug} has had no live master for {minutes} minutes and the forced master launch failed: "
    "{reason}. The exact launch error: {error}. This replaces any master down notice you were sent. You stay {name} "
    "on task {task}, but until a master binds your only purpose is, in this order: "
    "1. Bring the master back as soon as possible. The tick forces a new master launch every {minutes} minutes; read "
    "why it fails with agentihooks swarm {slug} status and journalctl --user _SYSTEMD_USER_UNIT=agentihooks-swarm.service + SYSLOG_IDENTIFIER=agentihooks-swarm. "
    "2. Fix the causes of the outage right away in code: find where that error is raised and push the fix straight "
    "to dev, never as follow ups. Once it is on dev, bring it to this machine with "
    "agentihooks deps sync; the next forced launch runs the fixed code, or start one at once with agentihooks swarm {slug} master up --new. "
    "3. Throughout, tell the swarm what failed and what you are doing, with agentihooks swarm "
    '{slug} say --to eng "<text>"; never write to the operator first. '
    "You do not act as master: never answer chat as master, write tasks or steer the swarm. "
    "The tick ends this promotion when a real master binds and tells you; then return to task {task}."
)
HAND_BACK = "The master {master} is live again, so your promotion has ended. Return to your task {task}."
STOPPED = "The swarm is stopping, so your promotion has ended. Return to your task {task}."
PROMOTED_NOTICE = (
    "The master has been down {minutes} minutes and a forced launch failed. One engineer is promoted to restore it "
    "and will report what failed and what it is doing."
)
HANDED_BACK_NOTICE = "A master is live again. The promoted engineer is back on its own task."
STOPPING = "the swarm is stopping"
STOPPED_NOTICE = "The swarm is stopping, so the promoted engineer is back on its own task."
NOBODY_NOTICE = (
    "The master has been down {minutes} minutes, a forced launch failed and no live engineer can be promoted to "
    "restore it. Operator action is required."
)
OVER = "That outage has ended since, so no action is required."


def down_minutes(environ) -> float:
    return float(environ.get("AGENTIHOOKS_MASTER_DOWN_MINUTES", "5"))


def read(store, slug) -> dict:
    raw = store.redis.get(store.key(slug, KEY))
    return json.loads(raw) if raw else {}


def promoted(store, slug) -> str:
    return read(store, slug).get("promoted", "")


def prompt(slug, agent, reason, minutes, error) -> str:
    return PROMPT.format(
        slug=slug, minutes=_shown(minutes), reason=reason, error=error, name=agent.name, task=agent.task
    )


def status_line(state) -> str:
    if not state.get("promoted"):
        return ""
    return f"promoted  {state['promoted']}  restoring the master: {state['failure']}"


def run(
    slug: str,
    store: RedisStore,
    ledger: Any,
    runtime: Any,
    now_ms: int,
    launch: Callable[[], list[str]],
    doc: dict,
) -> list[str]:
    """launch runs the tick's own master launch and returns its actions; doc is the ledger, whose writes seat a
    live master still recorded as starting."""
    config = store.config(slug)
    state, minutes = read(store, slug), down_minutes(os.environ)
    forcing = bool(state) and config.state != "stopping" and _due(state, now_ms, minutes)
    forcing = forcing and not _bound(store, slug, runtime, doc, now_ms)
    finished = _finish_dead(store, slug, runtime, now_ms) if forcing else []
    if forcing and not _starting(store, slug):
        master_start.clear_unalerted(store, slug)
    launched = launch()
    if forcing and not launched:
        launched = [_launch_refusal(store, slug, now_ms)]
    actions = [FORCED.format(minutes=_shown(minutes)), *finished, *launched] if forcing else launched
    if config.state == "stopping":
        master_alarm.drop(store, slug)
        return actions + _stop(slug, store, ledger, state, now_ms)
    if master := _bound(store, slug, runtime, doc, now_ms):
        back = master_alarm.clear(store, slug)
        return actions + _hand_back(slug, store, ledger, state, master.name, now_ms) + back
    if not state:
        _save(store, slug, {"since": now_ms})
        return actions
    if forcing:
        state = _forced(store, slug, state, now_ms, launched)
    elif _hookless(store, slug, state, now_ms):
        state["failure"] = NO_HOOK
    if state.get("failure"):
        state, promoted_actions = _promote(slug, store, runtime, state, minutes, now_ms)
        actions += promoted_actions
    _save(store, slug, state)
    return actions + _tell_owed(slug, store, ledger, state)


def _tell_owed(slug: str, store: RedisStore, ledger: Any, state: dict[str, Any]) -> list[str]:
    """Send the notice the saved state owes, then strike it, so a stop in between repeats it and never loses it."""
    if OWED not in state:
        return []
    if refused := _untold(ledger, slug, state[OWED]):
        return refused
    _save(store, slug, {key: value for key, value in state.items() if key != OWED})
    return []


def _untold(ledger: Any, slug: str, text: str) -> list[str]:
    """Send ``text`` to the ledger chat; the line that says why it did not go out, nothing once it did."""
    try:
        ledger.notify(slug, text)
    except (SwarmError, OSError) as error:
        return [f"the ledger did not take a notice, sending it again on the next pass: {error}"]
    return []


def _due(state, now_ms, minutes):
    return now_ms - state.get("forced_at", state["since"]) >= minutes * 60 * 1000


def _shown(minutes):
    return f"{minutes:g}"


def _save(store, slug, state):
    store.redis.set(store.key(slug, KEY), json.dumps(state))


def _masters(store, slug):
    return [a for a in store.agents(slug) if masters.is_lead(slug, a) and a.state != "finished"]


def _starting(store: RedisStore, slug: str) -> bool:
    from scripts.swarm import master_tick_launch

    return bool(_masters(store, slug)) or master_tick_launch.pending(store, slug)


def _hookless(store, slug, state, now_ms):
    leads = _masters(store, slug)
    if not leads:
        return False
    started = state.get("started_at", state.get("forced_at", now_ms))
    return now_ms - started >= max(map(master_start.deadline_ms, leads))


def _forced(store, slug, state, now_ms, launched):
    """A forced launch still starting keeps its first start, because each later forced tick moves forced_at."""
    if _starting(store, slug):
        return {"started_at": now_ms, **state, "forced_at": now_ms}
    state = {key: value for key, value in state.items() if key != "started_at"}
    return {**state, "forced_at": now_ms, "failure": "; ".join(launched) or NO_LAUNCH}


def _finish_dead(store: RedisStore, slug: str, runtime: Any, now_ms: int) -> list[str]:
    """A suspect lead has not answered through the whole down window, and a dead starting lead never will, so the
    forced launch may replace either."""
    from scripts.swarm import master_fallback

    actions, live = [], runtime.live_names()
    for lead in _masters(store, slug):
        if lead.state not in (SUSPECT, STARTING) or not (
            lead.state == SUSPECT or master_start.dead(lead, live, now_ms)
        ):
            continue
        beat = master_start.beat_at(store, slug, lead)
        if beat > 0 and now_ms - beat < master_fallback.minutes(os.environ) * 60_000:
            continue
        operator_grace.end(store, slug, lead)
        print(f"ended master {lead.name} rule=finish_dead beat_age_ms={now_ms - beat if beat else 'never'}")
        actions.append(f"finished dead lead {lead.name} ({lead.state})")
    return actions


def finish_dead_starting(store: RedisStore, slug: str, runtime: Any, now_ms: int) -> list[str]:
    """A starting lead with no live process past its start deadline never reports, so any relaunch may replace it."""
    return _finish(store, slug, runtime, now_ms, (STARTING,))


def _finish(store: RedisStore, slug: str, runtime: Any, now_ms: int, states: tuple[str, ...]) -> list[str]:
    actions, live = [], runtime.live_names()
    for lead in _masters(store, slug):
        if lead.state in states and (lead.state == SUSPECT or master_start.dead(lead, live, now_ms)):
            operator_grace.end(store, slug, lead)
            actions.append(f"finished dead lead {lead.name} ({lead.state})")
    return actions


def _launch_refusal(store: RedisStore, slug: str, now_ms: int) -> str:
    if leads := _masters(store, slug):
        names = ", ".join(f"{a.name} ({a.state})" for a in leads)
        return f"master launch refused: unfinished lead {names}"
    pending = master_start.read(store, slug)
    if name := pending.get("name"):
        return f"master launch refused: startup pending for {name}"
    if pending.get("alerted"):
        return "master launch refused: startup retry backoff pending"
    return master_refusals.named(store, slug, now_ms) or NO_LAUNCH


def _bound(store: RedisStore, slug: str, runtime: Any, doc: dict, now_ms: int) -> AgentRecord | None:
    """Any seated master ends an outage: with the lead down, operator chat reaches the lowest live seat. A master that
    handed off and stays while the operator talks to it is no outage either."""
    live = runtime.live_names()
    found = [a for a in store.agents(slug) if a.lane == MASTER]
    seated = next((a for a in found if master_start.seated(a, live, doc)), None)
    ended = (a for a in found if a.state == "finished")
    return seated or next((a for a in ended if operator_grace.sits(store, slug, a, a.name in live, now_ms)), None)


def _engineer(store, slug, name):
    return next((a for a in store.agents(slug) if a.name == name), None)


def _promote(
    slug: str, store: RedisStore, runtime: Any, state: dict[str, Any], minutes: float, now_ms: int
) -> tuple[dict[str, Any], list[str]]:
    live, actions = runtime.live_names(), []
    holder = state.get("promoted")
    if holder in live and _engineer(store, slug, holder):
        return state, []
    if holder:
        if gone := _engineer(store, slug, holder):
            store.seats.note(gone.seat, "promotion lost", "the promoted engineer is gone", now_ms)
        store.seats.note(seat_address(slug, MASTER), "promotion lost", holder, now_ms)
        actions.append(f"promoted {holder} is gone")
        state = {k: v for k, v in state.items() if k != "promoted"}
    engineers = sorted(
        (
            a
            for a in store.agents(slug)
            if a.lane == "eng" and a.state not in ("finished", "awaiting-decision") and a.name in live
        ),
        key=lambda a: (a.started_at, a.name),
    )
    if not engineers:
        if not state.get("nobody_told"):
            state = {**state, "nobody_told": True, OWED: NOBODY_NOTICE.format(minutes=_shown(minutes))}
        return state, actions + ["no live engineer to promote"]
    agent, reason = engineers[0], state["failure"]
    error = master_alarm.error(store, slug, state["forced_at"]) or reason
    InboxStore(store.redis).send(SENDER, agent.name, prompt(slug, agent, reason, minutes, error))
    store.seats.note(agent.seat, "promoted", reason, now_ms)
    store.seats.note(agent.seat, "message", "the promoted prompt", now_ms)
    store.seats.note(seat_address(slug, MASTER), "promoted", f"{agent.name}: {reason}", now_ms)
    state = {**state, "promoted": agent.name, OWED: PROMOTED_NOTICE.format(minutes=_shown(minutes))}
    return state, actions + [
        f"promoted {agent.name} to restore the master: {reason}",
        f"sent {agent.name} the promoted prompt",
    ]


def _hand_back(slug: str, store: RedisStore, ledger: Any, state: dict[str, Any], master: str, now_ms: int) -> list[str]:
    def close(agent: AgentRecord) -> list[str]:
        text = HAND_BACK.format(master=master, task=agent.task)
        return _close(store, slug, agent, text, master, f"master {master} bound", now_ms)

    return _end(slug, store, ledger, state, HANDED_BACK_NOTICE, close)


def _stop(slug: str, store: RedisStore, ledger: Any, state: dict[str, Any], now_ms: int) -> list[str]:
    def close(agent: AgentRecord) -> list[str]:
        return _close(store, slug, agent, STOPPED.format(task=agent.task), STOPPING, STOPPING, now_ms)

    return _end(slug, store, ledger, state, STOPPED_NOTICE, close)


def _end(
    slug: str,
    store: RedisStore,
    ledger: Any,
    state: dict[str, Any],
    notice: str,
    close: Callable[[AgentRecord], list[str]],
) -> list[str]:
    """End the outage: tell the chat what it still owes and the promoted engineer that it is over, and only then drop
    its state, so a pass stopped in between ends it again."""
    agent, owed = _engineer(store, slug, state.get("promoted")), state.get(OWED, "")
    text = f"{owed} {notice if agent else OVER}".strip()
    if (agent or owed) and (refused := _untold(ledger, slug, text)):
        return refused
    actions = close(agent) if agent else []
    store.redis.delete(store.key(slug, KEY))
    return actions


def _close(store, slug, agent, text, why, ended, now_ms):
    InboxStore(store.redis).send(SENDER, agent.name, text)
    store.seats.note(agent.seat, "handed back", why, now_ms)
    store.seats.note(agent.seat, "message", "the hand back", now_ms)
    store.seats.note(seat_address(slug, MASTER), "handed back", f"{agent.name}: {why}", now_ms)
    return [f"{ended}, ended the promotion of {agent.name}", f"sent {agent.name} the hand back"]
