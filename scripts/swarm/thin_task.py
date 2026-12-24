"""Whether a task's text carries all an engineer needs to build it. Pure functions over task records."""

import re
from typing import Any

from scripts.swarm.slice_check import CODE_KINDS, short
from scripts.swarm_ledger import ledger_kinds

__all__ = ["THIN_WORDS", "build_ready", "stated"]

THIN_WORDS = 40
PROOF = re.compile(
    r"(?:(?:^[ \t]*)|[.!?;]\s+)(?:the[ \t]+)?(proof\s*:|done[ \t]+when\b)[ \t]*([^.!?;\n]*)", re.I | re.M
)
PLACEHOLDERS = frozenset(("to be decided", "will add later", "n a n a"))
NAMED = re.compile(
    r"\b[A-Za-z]\w*\("
    r"|\b[a-z][a-z0-9]+(?:[._][a-z0-9]+)+"
    r"|(?<![\w/])/[\w{}-]+(?:/[\w{}-]+)*"
    r"|\b(?:agentihooks|python -m)\s+[a-z]"
    r"|\b(?:command|function|file)\s+(?:`[A-Za-z][\w./-]*`|[A-Za-z][\w./-]*)"
    r"|\bcommand\s+`[A-Za-z][\w./-]*(?:\s+[^`\n]+)?`",
    re.I,
)
OBSERVED = re.compile(
    r"\b(?:returns?|responds?|emits?|prints?|writes?|contains?|exits?|rejects?|raises?)\s+\S"
    r"|\b(?:has|have)\s+status\s+\S"
    r"|(?<=\))\s*(?:==|!=|<=|>=|<|>)\s*\S",
    re.I,
)


def stated(task: dict[str, Any]) -> bool:
    contract: dict[str, Any] = task.get("contract") or {}
    keys: tuple[str, ...] = ledger_kinds.CONTRACT_KEYS
    return all(contract.get(key) for key in keys) or any(
        _proof_clause(found.group(1), found.group(2)) for found in PROOF.finditer(task["description"])
    )


def _proof_clause(label: str, clause: str) -> bool:
    words = re.findall(r"\b\w+\b", clause.lower())
    if len(words) < 3 or " ".join(words) in PLACEHOLDERS:
        return False
    return not label.lower().startswith("done") or words[0] not in ("not", "never", "no")


def _named_seam(text: str) -> bool:
    parts = re.split(r"(?<=[.!?])\s+|\n(?=\s*(?:[-*+]|\d+[.)]|#{1,6})\s)|\n\s*\n", text)
    return any(
        boundary.end() < observation.start() or observation.end() < boundary.start()
        for part in parts
        for boundary in NAMED.finditer(part)
        for observation in OBSERVED.finditer(part)
    )


def build_ready(task: dict[str, Any]) -> bool:
    """Whether the task carries all it needs to be built: a description of at least 40 words, a stated proof, a
    territory and, for code and ci work, a seam naming a public boundary and observed outcome together."""
    kind: str = ledger_kinds.kind(task)  # pyright: ignore[reportUnknownMemberType]
    description: str = task.get("description") or ""
    return (
        not short(description, THIN_WORDS)
        and stated({**task, "description": description})
        and bool(task.get("territory"))
        and (kind not in CODE_KINDS or _named_seam(description))
    )
