"""The semantic diff between two checkpoint snapshots, so a status report shows what changed between one
master-operator interaction and another: newly resolved items, newly opened items, items whose owner changed,
decisions added or reversed, and items unchanged and still open.
"""

from typing import Any

EMPTY: dict[str, Any] = {"decisions": [], "reversed": [], "resolved": [], "open": [], "next": []}


def diff(earlier: dict[str, Any], later: dict[str, Any]) -> dict[str, Any]:
    """The logical diff of checkpoint `later` against checkpoint `earlier`; pass EMPTY for the first checkpoint."""
    before = {item["text"]: item for item in earlier.get("open", [])}
    after = {item["text"]: item for item in later.get("open", [])}
    evidence = {row["text"]: row["evidence"] for row in later.get("resolved", [])}
    newly_resolved = [{"text": text, "evidence": evidence.get(text, "")} for text in before if text not in after]
    newly_opened = [after[text] for text in after if text not in before]
    changed = [
        {"text": text, "before_owner": before[text].get("owner", ""), "after_owner": after[text].get("owner", "")}
        for text in after
        if text in before and before[text].get("owner", "") != after[text].get("owner", "")
    ]
    unchanged_open = [
        after[text]
        for text in after
        if text in before and before[text].get("owner", "") == after[text].get("owner", "")
    ]
    decisions_added = [text for text in later.get("decisions", []) if text not in earlier.get("decisions", [])]
    return {
        "newly_resolved": newly_resolved,
        "newly_opened": newly_opened,
        "changed": changed,
        "unchanged_open": unchanged_open,
        "decisions_added": decisions_added,
        "decisions_reversed": list(later.get("reversed", [])),
    }
