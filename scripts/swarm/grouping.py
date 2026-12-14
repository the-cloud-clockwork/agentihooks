"""The tick step that groups small open tasks so one agent delivers them in one pull request."""

import math
from collections.abc import Iterator
from itertools import accumulate, islice
from typing import Any

from hooks.classifier import ClassifierError, code_rules, decide, definitions, runner
from scripts.inbox.store import InboxStore
from scripts.swarm import naming
from scripts.swarm.ledger_client import LedgerRefused
from scripts.swarm.ledger_events import Mail
from scripts.swarm.store import RedisStore, SwarmConfig
from scripts.swarm_ledger import ledger_groups, ledger_rank

PER_TICK = 3
APPLIES = ("delegate", "full")
PURPOSE = "task-grouping"
SEEN = "groupings"
PROPOSE = "Group {n} small tasks into one pull request led by this task."
ASK = (
    "The swarm proposes one pull request for tasks {lead} and {members}, led by {lead}. If the operator agrees, apply "
    "it with agentihooks ledger --slug {slug} --as <your name> task group {lead} {members_args}."
)
RELEASE_CLOSED = "closed without its pull request"
RELEASE_BLOCKED = "is blocked and its agent let it go"
RELEASE_REOPENED = "was reopened"
TOLD = "For your information: the swarm grouped tasks {members} under task {lead}, whose agent delivers all of them in one pull request."


def group_pass(slug: str, config: SwarmConfig, store: RedisStore, ledger: Any, doc: dict[str, Any]) -> list[str]:
    from scripts.swarm import delivery_batching

    seen = store.key(slug, SEEN)
    asked = set(store.redis.hkeys(seen))
    fresh = list(islice((g for g in candidates(doc) if key(g) not in asked), PER_TICK))
    if not fresh:
        return []
    known = {row["id"]: row for row in doc["tasks"]}
    mail, actions = Mail(InboxStore(store.redis), store, slug), []
    for group in fresh:
        included = delivery_batching.scope(group, known)
        applies = (
            config.autonomy in APPLIES
            and included is not None
            and not any(row.get("claimed_by") or row.get("branch") for row in included)
        )
        try:
            actions += _apply(slug, ledger, mail, group, known) if applies else _propose(slug, ledger, mail, group)
        except LedgerRefused:
            actions.append(f"skipped grouping under task {group[0]['id']}: the ledger refused its write")
            store.redis.hset(seen, key(group), "refused")
            continue
        store.redis.hset(seen, key(group), "applied" if applies else "proposed")
    return actions


def releases(slug: str, store: Any, doc: dict) -> list[tuple[str, str, list[str]]]:
    """Return each group lead that stopped, why, and the members it releases, computed from ``doc`` without writing."""
    known = {t["id"]: t for t in doc["tasks"]}
    found = []
    for lead in [t for t in known.values() if t.get("group_members")]:
        if why := _stopped(slug, store, lead, doc):
            members = [m for m in lead["group_members"] if known.get(m, {}).get("merged_into") == lead["id"]]
            found.append((lead["id"], why, members))
    return found


def released_action(lead_id: str, why: str, released: list[str]) -> str:
    """Return the action line naming the members released from the group under ``lead_id``."""
    return f"released tasks {', '.join(released)} from task {lead_id}: its lead {why}"


def _stopped(slug, store, lead, doc):
    state = lead["state"]
    if lead.get("out_of_scope") or (state == "done" and not lead.get("pr_url")):
        return RELEASE_CLOSED
    if state == "blocked" and not (lead.get("claimed_by") and store.claimant(slug, lead["id"]) == lead["claimed_by"]):
        return RELEASE_BLOCKED
    if state == "open" and _reopened(lead, doc) and not store.handoff(slug, lead["id"]):
        return RELEASE_REOPENED
    return ""


def _reopened(lead, doc):
    stamps, item = doc.get("_meta", {}).get("stamps", {}), f"tasks/{lead['id']}"
    grouped_at, changed_at = stamps.get(f"{item}/group_members"), stamps.get(f"{item}/state")
    return bool(grouped_at and changed_at) and changed_at["rev"] > grouped_at["rev"]


def candidates(doc: dict[str, Any]) -> Iterator[list[dict[str, Any]]]:
    from scripts.swarm import delivery_batching, delivery_relations

    lookup = delivery_relations.index(doc["tasks"])
    visited: set[str] = set()
    for task in sorted(lookup.rows.values(), key=ledger_rank.order):
        task_id = task["id"]
        if task_id in visited:
            continue
        component = lookup.component(task_id)
        visited.update(component)
        if component.intersection(lookup.unknown):
            continue
        owners = [delivery_batching.owner(member, lookup.rows) for member in component]
        roots = set(owners)
        if "" in roots or len(roots) < 2:
            continue
        group = sorted(
            (lookup.rows[root] for root in roots),
            key=lambda row: (not bool(row.get("claimed_by") or row.get("branch")), ledger_rank.order(row), row["id"]),
        )
        if len({lookup.keys[row["id"]].scopes for row in group}) != 1:
            continue
        flattened = [lookup.rows[member] for member in component]
        files = delivery_batching.intended(flattened)
        if files is not None and len(files) > delivery_batching.MAX_FILES:
            continue
        if files is None:
            totals = accumulate(owners.count(row["id"]) for row in group)
            group = [row for row, total in zip(group, totals, strict=True) if total <= ledger_groups.MAX_TASKS]
        else:
            group = group[: ledger_groups.MAX_TASKS]
        if len(group) < 2:
            continue
        compatible = [
            {**row, "state": "open", "claimed_by": "", "group_members": [], "merged_into": ""} for row in group
        ]
        if not ledger_groups.refusal(compatible, lookup.rows, ledger_groups.FOLD_CEILING):
            yield group


def confirm(groups, doc):
    try:
        output = runner.run(PURPOSE, state(groups, doc), {"groups": [_named(g) for g in groups]}, decider=decide)
    except ClassifierError:
        return None
    return _confirmed(output.raw.answers, len(groups), output.thresholds["confidence"])


def _confirmed(answers, count, floor) -> list[bool]:
    return [_yes(answers[f"group_{i}"].noul, floor) for i in range(count)]


def state(groups, doc):
    return {
        "overview": doc["overview"],
        "groups": [
            [
                {
                    "id": t["id"],
                    "title": t["title"],
                    "description": t["description"],
                    "difficulty": t["difficulty"],
                    "territory": list(t["territory"]),
                }
                for t in group
            ]
            for group in groups
        ],
    }


def key(group):
    return ",".join(sorted(t["id"] for t in group))


def _apply(
    slug: str, ledger: Any, mail: Any, group: list[dict[str, Any]], known: dict[str, dict[str, Any]]
) -> list[str]:
    from scripts.swarm import delivery_batching

    lead, members = group[0]["id"], [t["id"] for t in group[1:]]
    if any(row.get("group_members") for row in group):
        included = delivery_batching.scope(group, known)
        if included is None:
            raise LedgerRefused
        ledger.group_tasks(slug, lead, members, if_match={row["id"]: delivery_batching.fence(row) for row in included})
    else:
        ledger.group_tasks(slug, lead, members)
    known[lead]["group_members"] = list(dict.fromkeys([*known[lead].get("group_members", []), *members]))
    for member in members:
        known[member]["merged_into"] = lead
    mail.send(f"grouped:{lead}", mail.master, TOLD.format(lead=lead, members=", ".join(members)), fyi=True)
    return [f"grouped tasks {', '.join(members)} under {lead}"]


def _propose(slug: str, ledger: Any, mail: Any, group: list[dict[str, Any]]) -> list[str]:
    lead, members = group[0]["id"], [t["id"] for t in group[1:]]
    if ledger.priority(slug, f"tasks/{lead}", PROPOSE.format(n=len(group))) is False:
        raise LedgerRefused
    text = ASK.format(lead=lead, members=", ".join(members), slug=slug, members_args=" ".join(members))
    mail.send(f"group-proposed:{key(group)}", mail.master, text)
    for owner in sorted({_owner(row) for row in group} - {""}):
        mail.send(f"group-transfer:{key(group)}:{owner}", owner, text)
    return [f"proposed grouping tasks {', '.join(members)} under {lead}"]


def _owner(row: dict[str, Any]) -> str:
    """The agent owning in flight ``row``: its claimant, else the agent its recorded branch is named after."""
    if row.get("claimed_by"):
        return str(row["claimed_by"])
    found = naming.NAME_RE.match(str(row.get("branch") or "").replace("-", "@", 1))
    return found.group(0) if found else ""


def _ancestors(area: str) -> list[str]:
    """Return ``area`` and every folder path above it, the outer areas ``_nested`` finds it in."""
    parts = area.split("/")
    return ["/".join(parts[:end]) for end in range(1, len(parts) + 1)]


def _named(group):
    return ", ".join(f"{t['id']} titled {t['title']}" for t in group)


def _yes(noul, floor):
    return isinstance(noul, (int, float)) and not isinstance(noul, bool) and not math.isnan(noul) and noul >= floor


def _verdicts(definition, state, params, answers):
    return {"group": all(_confirmed(answers, len(params["groups"]), definition.thresholds["confidence"]))}


RULE = code_rules.CodeRule(code_rules.asked, _verdicts, {"group": (True, False)}, {"group": False})


def __getattr__(name):
    if name == "MIN_CONFIDENCE":
        return definitions.load(PURPOSE).thresholds["confidence"]
    raise AttributeError(name)
