"""Who owes the operator a reaction: routes operator events to crew members.

Pure functions over a ledger's `_meta` and document; the CLI, the server and the hook share them.
"""

import re
from collections.abc import Collection, Iterable
from typing import Any

from scripts.swarm_ledger import ports

DEFAULT_POLICY = {"stop_blocks": 3}
MENTION_RE = re.compile(r"^@([A-Za-z][\w.@-]{0,63})")
IGNORED_KINDS = ("chat cleared", "artifact deleted", "artifact restored", "alert claimed", "alert closed")
WRITE_COMMANDS = (
    "say",
    "comment",
    "phase",
    "followup",
    "claim",
    "alert",
    "ack",
    "join",
    "edit",
    "delete",
    "scope",
    "retext",
    "task",
    "relay",
    "answer",
)
WATCH_STALE_SECONDS = 20
CLOSING = ("phases", "followups")
CLOSED_FLAGS = ("done", "out_of_scope")


def policy(doc):
    given = doc.get("policy") if isinstance(doc.get("policy"), dict) else {}
    return {**DEFAULT_POLICY, **{k: v for k, v in given.items() if k in DEFAULT_POLICY and isinstance(v, int)}}


def orchestrator(members: dict[str, dict[str, Any]], front_door: dict[str, Any] | None = None) -> str | None:
    if front_door is not None:
        return front_door.get("occupant")
    found = [name for name, member in members.items() if member.get("role") == "orchestrator"]
    master = next((name for name in found if ports.swarm().naming.lane_of(name) == "master"), None)
    return master or next(iter(found), None)


def about_crew(target: str) -> bool:
    return target == "chat" or target.startswith("notes/")


def mentioned(event: dict[str, Any]) -> str | None:
    mention = MENTION_RE.match(event.get("note_text", event.get("text", "")))
    return ports.swarm().naming.resolve_name(mention.group(1)) if mention else None


def owner(
    event: dict[str, Any],
    members: dict[str, dict[str, Any]],
    tasks: Iterable[dict[str, Any]] = (),
    live: Collection[str] | None = None,
    front_door: dict[str, Any] | None = None,
) -> str | None:
    """The member who owes the operator a reaction to event; a claimant outside the live set falls back to the
    orchestrator, as operator mail does, and no live set keeps every crew member eligible. What this reads of the
    crew is what `gate_read.needed` asks the database for."""
    boss = orchestrator(members, front_door)
    target = event.get("target", "")
    if about_crew(target):
        named = mentioned(event)
        return named if named in members else boss
    claimer = next((t.get("claimed_by") for t in tasks if f"tasks/{t.get('id')}" == target), None)
    if claimer in members and (live is None or claimer in live):
        return claimer
    for name, member in members.items():
        if target in member.get("claims", []) and (live is None or name in live):
            return name
    return boss


def owes(
    event: dict[str, Any],
    members: dict[str, dict[str, Any]],
    name: str,
    tasks: Iterable[dict[str, Any]] = (),
    live: Collection[str] | None = None,
) -> bool:
    resolve_name = ports.swarm().naming.resolve_name

    name = resolve_name(name)
    who = owner(event, members, tasks, live)
    return event.get("kind") == "sync requested" or who == name or who is None


def unhandled_for(meta, name, tasks=(), owners=None):
    resolve_name = ports.swarm().naming.resolve_name

    return pending_for(meta, resolve_name(name), operator_events(meta), tasks, {} if owners is None else owners)


def operator_events(meta):
    return [
        (index, event)
        for index, event in enumerate(meta.get("events", []))
        if event.get("by") == "operator" and event.get("kind") not in IGNORED_KINDS
    ]


def task_targets(meta: dict[str, Any], name: str) -> tuple[str, ...]:
    """The `tasks/<id>` targets of the operator events `name` has not handled, the only tasks owner() reads for it."""
    resolve_name = ports.swarm().naming.resolve_name

    members: dict[str, dict[str, Any]] = meta.get("members", {})
    me = members.get(resolve_name(name))
    if me is None:
        return ()
    since = me.get("handled_rev", 0)
    events: list[tuple[int, dict[str, Any]]] = operator_events(meta)
    targets = (str(event.get("target")) for _, event in events if event.get("rev", 0) > since)
    return tuple(dict.fromkeys(target for target in targets if target.startswith("tasks/")))


def pending_for(
    meta: dict[str, Any],
    name: str,
    events: list[tuple[int, dict[str, Any]]],
    tasks: Iterable[dict[str, Any]],
    owners: dict[int, str | None],
) -> list[dict[str, Any]]:
    members = meta.get("members", {})
    me = members.get(name)
    if me is None:
        return []
    since = me.get("handled_rev", 0)
    front_door = meta.get("front_door")
    mine = []
    for index, event in events:
        if event.get("rev", 0) <= since:
            continue
        if index not in owners:
            owners[index] = owner(event, members, tasks, front_door=front_door)
        if (
            event.get("kind") == "sync requested"
            or owners[index] == name
            or (front_door is None and owners[index] is None)
        ):
            mine.append(event)
    return mine


def plural(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


def sync_summary(doc, meta):
    """The operator's sync order: what is pending, then what every member must do before acking."""
    since = min((m.get("handled_rev", 0) for m in meta.get("members", {}).values()), default=0)
    told = sum(
        1
        for e in meta.get("events", [])
        if e.get("rev", 0) > since
        and e.get("by") == "operator"
        and e.get("kind") not in (*IGNORED_KINDS, "sync requested")
    )
    live = lambda name: [i for i in doc.get(name, []) if not i.get("out_of_scope")]  # noqa: E731
    phases = sum(1 for i in live("phases") if not i.get("done"))
    followups = sum(1 for i in live("followups") if not i.get("done"))
    questions = sum(1 for i in live("questions") if not any(not a.get("deleted") for a in i.get("answers", [])))
    return (
        f"Operator sync. Since the crew last synced: {plural(told, 'operator message')}. Open now: "
        f"{plural(phases, 'phase')} open, {plural(followups, 'follow-up')} open, {plural(questions, 'question')} "
        "unanswered. Re-read the whole ledger, act on everything you have not handled, update every phase, "
        "follow-up, status and the time left, then ack."
    )


def crew(meta):
    resolve_names = ports.swarm().naming.resolve_names

    members = meta.get("members", {})
    names = resolve_names(list(members))
    events = operator_events(meta)
    owners = {}
    return [
        {
            "name": name,
            "role": member.get("role", "member"),
            "last_seen": member.get("last_seen", 0),
            "handled_rev": member.get("handled_rev", 0),
            "unhandled": len(pending_for(meta, names[name], events, (), owners)),
        }
        for name, member in members.items()
    ]


def closed(doc):
    items = [*doc.get("phases", []), *doc.get("followups", [])]
    return bool(doc.get("phases")) and all(item.get("done") or item.get("out_of_scope") for item in items)
