"""Releases the task groups the ledger still stores: nothing groups tasks any more, so a group ends once no agent
delivers it."""

from typing import Any

RELEASE_CLOSED = "closed without its pull request"
RELEASE_BLOCKED = "is blocked and its agent let it go"
RELEASE_FREE = "has no agent"


def releases(slug: str, store: Any, doc: dict[str, Any]) -> list[tuple[str, str, list[str]]]:
    """Return each group lead no agent delivers, why, and the members it releases, computed from ``doc`` without
    writing."""
    known: dict[str, dict[str, Any]] = {t["id"]: t for t in doc["tasks"]}
    found: list[tuple[str, str, list[str]]] = []
    for lead in [t for t in known.values() if t.get("group_members")]:
        if why := _stopped(slug, store, lead):
            members = [m for m in lead["group_members"] if known.get(m, {}).get("merged_into") == lead["id"]]
            found.append((lead["id"], why, members))
    return found


def released_action(lead_id: str, why: str, released: list[str]) -> str:
    """Return the action line naming the members released from the group under ``lead_id``."""
    return f"released tasks {', '.join(released)} from task {lead_id}: its lead {why}"


def _stopped(slug: str, store: Any, lead: dict[str, Any]) -> str:
    state = lead["state"]
    if lead.get("out_of_scope") or (state == "done" and not lead.get("pr_url")):
        return RELEASE_CLOSED
    if state == "blocked" and not (lead.get("claimed_by") and store.claimant(slug, lead["id"]) == lead["claimed_by"]):
        return RELEASE_BLOCKED
    if state == "open" and not store.handoff(slug, lead["id"]):
        return RELEASE_FREE
    return ""
