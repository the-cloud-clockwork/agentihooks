from copy import deepcopy
from typing import Any

from scripts.swarm.health import night_watch as watch
from scripts.swarm.health.findings import MINUTE_MS


def _clear(state: dict[str, Any], source: str, reason: str) -> list[tuple[str, ...]]:
    episode = state.pop(source, {})
    return [("close", source, reason)] if episode.get("raised") else []


def _alert(episode: dict[str, Any], source: str, text: str, mode: str) -> list[tuple[str, ...]]:
    if mode == "off" or episode.get("raised") or (episode.get("logged") and mode != "enforce"):
        return []
    return [("alert", source, text)]


def _seat(snapshot: dict[str, Any], state: dict[str, Any]) -> list[tuple[str, ...]]:
    if snapshot["seat_clear"]:
        return _clear(state, watch.SEAT, watch.CLEARED.format(what="the front door master seat is held again"))
    now = snapshot["now_ms"]
    episode = state.setdefault(watch.SEAT, {"since": now})
    if now - episode["since"] < watch.SEAT_MS:
        return []
    minutes, why = (now - episode["since"]) // MINUTE_MS, snapshot["seat_reason"]
    episode.update(minutes=minutes, why=why)
    recent = [at for at in state.get("respawns", []) if now - at < watch.RESPAWN_WINDOW_MS]
    due = now - episode.get("respawned", episode["since"]) >= watch.SEAT_MS
    actions: list[tuple[str, ...]] = []
    if due and not watch.next_respawn_ms(recent, now) and snapshot["mode"] != "off":
        episode["respawned"] = now
        state["respawns"] = [*recent, now]
        reason = f"front door master seat empty {minutes} minutes: {why}"
        actions.append(("respawn", reason, why))
    text = watch.SEAT_ALERT.format(slug=snapshot["slug"], minutes=minutes, why=why)
    return actions + _alert(episode, watch.SEAT, text, snapshot["mode"])


def _spawn_decisions(snapshot: dict[str, Any], state: dict[str, Any]) -> list[tuple[str, ...]]:
    if not snapshot["running"]:
        return _clear(state, watch.SPAWN, watch.CLEARED.format(what="the swarm is not running"))
    waiting, now = snapshot["waiting"], snapshot["now_ms"]
    if not waiting:
        return _clear(state, watch.SPAWN, watch.CLEARED.format(what="no ready work waits"))
    last, episode = snapshot["launch"], state.get(watch.SPAWN)
    if episode is None or last > episode["launch"]:
        actions = _clear(state, watch.SPAWN, watch.CLEARED.format(what="an agent launched")) if episode else []
        state[watch.SPAWN] = {"since": now, "launch": last}
        return actions
    if now - episode["since"] < watch.SPAWN_MS:
        return []
    hold, why = snapshot["hold"]
    if hold == watch.LIMIT:
        return _clear(state, watch.SPAWN, watch.CLEARED.format(what=f"every ready task waits on an agent limit: {why}"))
    minutes = (now - episode["since"]) // MINUTE_MS
    episode.update(hold=hold, why=why, waiting=waiting, minutes=minutes)
    text = watch.SPAWN_ALERT.format(slug=snapshot["slug"], waiting=waiting, minutes=minutes, hold=hold, why=why)
    return _alert(episode, watch.SPAWN, text, snapshot["mode"])


def _merge(snapshot: dict[str, Any], state: dict[str, Any]) -> list[tuple[str, ...]]:
    if not snapshot["running"] or snapshot["sleeping"]:
        return _clear(state, watch.MERGE, watch.CLEARED.format(what="the swarm is not running"))
    found = snapshot["merge"]
    if not found:
        return _clear(state, watch.MERGE, watch.CLEARED.format(what="no merge finding stands"))
    kinds = sorted(finding["kind"] for finding in found)
    episode: dict[str, Any] | None = state.get(watch.MERGE)
    actions: list[tuple[str, ...]] = []
    if episode is None or not set(kinds) <= set(episode.get("kinds", ())):
        if (episode or {}).get("raised"):
            actions = [("close", watch.MERGE, watch.CLEARED.format(what="a new merge finding replaces it"))]
        episode = state[watch.MERGE] = {"kinds": kinds}
    summary = "; ".join(finding["summary"] for finding in found)
    evidence = "; ".join(line for finding in found for line in finding["evidence"])
    text = watch.MERGE_ALERT.format(slug=snapshot["slug"], summary=summary, evidence=evidence)
    raised = _alert(episode, watch.MERGE, text, snapshot["mode"])
    return actions + raised + ([("mail", text, summary)] if raised else [])


def decide(snapshot: dict[str, Any]) -> dict[str, Any]:
    state: dict[str, Any] = deepcopy(snapshot["marks"])
    actions: list[tuple[str, ...]] = []
    if snapshot["now_ms"] - state.get("at", snapshot["now_ms"]) > watch.GAP_MS:
        for source in watch.SOURCES:
            actions += _clear(state, source, watch.GAP)
    state["at"] = snapshot["now_ms"]
    for decide_source in (_seat, _spawn_decisions, _merge):
        actions += decide_source(snapshot, state)
    return {
        "generation": snapshot["marks"].get("generation", 0),
        "seats": snapshot["seats"],
        "state": state,
        "actions": actions,
    }
