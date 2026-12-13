"""The master warrant gate: a master's learned note, ledger comment and follow up carry the warrant that earned them.

A note's warrant is the operator's quoted words, a merged pull request, a release or two or more dated incidents; a
comment's or follow up's is a merged pull request, a release or a proven cause with its evidence. The learned command
and the ledger server refuse a master lane write without one, log each refusal in the swarm gate log and swarm status
counts them per master. The mode is the swarm config's gates entry: enforce (the default), observe or off.
"""

import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any, cast

from scripts.gates import log
from scripts.gates.base import Who

NAME = "warrant"
DEFAULT_MODE = "enforce"
MODES = ("enforce", "observe", "off")
MASTER_LANES = ("master", "slave")
WINDOW_MS = 24 * 60 * 60 * 1000
NOTE_NEEDS = (
    "a master note needs a warrant: the operator's quoted words, a merged pull request, a release, "
    "or evidence from two or more dated incidents"
)
ONE_INCIDENT = (
    "a master note naming one incident carries no warrant: name a second dated incident, "
    "the operator's quoted words, a merged pull request or a release"
)
TALK_NEEDS = (
    "master warrant refused: a master comment or follow up names a merged pull request, a release, "
    "or a proven cause with its evidence; a reply to the operator's own message is exempt"
)
MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
MONTH = "|".join(MONTHS)
DATED = re.compile(
    rf"\b(?:(\d{{1,2}})(?:st|nd|rd|th)? ({MONTH})|({MONTH}) (\d{{1,2}})(?:st|nd|rd|th)?|\d{{4}}-(\d{{2}})-(\d{{2}}))\b"
)
OPERATOR_WORDS = re.compile(
    r"\boperator\b(?:'s)?(?:\W+\w+){0,3}?\W+(?:typed|said|wrote|ordered|ruled|asked)\b[^:\"“.]{0,40}?(?::\s*\S|[\"“])",
    re.I,
)
CHANGE = r"(?:https?://\S+?/(?:pull|merge_requests)/\d+|\b(?:pull request|PR|MR)\s*#?\d+)"
MERGED = re.compile(rf"\bmerged\s+(?:in\s+)?{CHANGE}|{CHANGE}\S*\s+(?:was\s+|is\s+|got\s+)?merged\b", re.I)
RELEASE = re.compile(r"\breleas(?:e|es|ed)\s+(?:in\s+)?v?\d+(?:\.\d+)+\b", re.I)
CAUSE = re.compile(r"\bcaus(?:e|ed|es)\b", re.I)
EVIDENCE = re.compile(r"\b(?:evidence|proved|proven|proof|shows?|showed|shown|observed)\b", re.I)
HEDGE = re.compile(r"\b(?:unknown|unclear|maybe|might|likely|probably|perhaps|suspect\w*|hypothes\w*)\b", re.I)


def incidents(text: str) -> int:
    """How many distinct days the text dates, each written as a day and month or an ISO date."""
    return len({_day(found) for found in DATED.finditer(text)})


def _day(found: re.Match[str]) -> tuple[int, int]:
    """The month and day one dated match names, the same pair for both written forms and the ISO form."""
    if found.lastindex == 6:
        return int(found.group(5)), int(found.group(6))
    return MONTHS.index(found.group(2) or found.group(3)) + 1, int(found.group(1) or found.group(4))


def merged_or_released(text: str) -> bool:
    """Whether the text names a pull request merged, by its number or link, or a release by its version."""
    return bool(MERGED.search(text) or RELEASE.search(text))


def note_refusal(text: str) -> str:
    """Why a master's learned note carries no warrant, empty when it carries one."""
    if OPERATOR_WORDS.search(text) or merged_or_released(text):
        return ""
    dated = incidents(text)
    if dated >= 2:
        return ""
    return ONE_INCIDENT if dated == 1 else NOTE_NEEDS


def talk_refusal(text: str) -> str:
    """Why a master's ledger comment or follow up carries no warrant, empty when it carries one."""
    if merged_or_released(text) or (CAUSE.search(text) and EVIDENCE.search(text) and not HEDGE.search(text)):
        return ""
    return TALK_NEEDS


def mode_of(gates: Mapping[str, str]) -> str:
    """The gate's mode from a swarm config's gates entry, the default for a missing or unknown one."""
    chosen = gates.get(NAME)
    return chosen if chosen in MODES else DEFAULT_MODE


def decide(mode: str, who: Who, tool: str, reason: str, home: Path | None = None) -> str:
    """The refusal to enforce, empty when the write may land; a would-be refusal is logged under every mode but off."""
    if not reason or mode == "off":
        return ""
    _log("deny" if mode == "enforce" else "observe", who, tool, reason, home)
    return reason if mode == "enforce" else ""


def _log(kind: str, who: Who, tool: str, reason: str, home: Path | None) -> None:
    log.append(who.swarm, log.Row.of(NAME, kind, who, tool, reason), home)  # pyright: ignore[reportUnknownMemberType]


def master_of(agent: Any, slug: str) -> Who | None:
    """The master seat an agent record writes a note as, None for an agent in any other lane."""
    return Who(name=agent.name, swarm=slug) if agent.lane in MASTER_LANES else None


def held_note(store: Any, who: Who | None, text: str) -> str:
    """The refusal for a learned note written from a master seat, empty for any other seat or a warranted note."""
    reason = note_refusal(text)
    if who is None or not reason:
        return ""
    return decide(mode_of(store.config(who.swarm).gates), who, "learned", reason)


def counts(rows: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    """The gate's denies per agent among the gate log rows."""
    return dict(Counter(str(row.get("agent")) for row in rows if row.get("gate") == NAME and row.get("kind") == "deny"))


def refusals(slug: str, now_ms: int, home: Path | None = None) -> dict[str, int]:
    """The gate's denies per master over the last day of the swarm's gate log."""
    rows = cast(list[dict[str, Any]], log.since(slug, now_ms - WINDOW_MS, home))  # pyright: ignore[reportUnknownMemberType]
    return counts(rows)


def talk_write(op: Mapping[str, Any]) -> bool:
    """Whether the op adds a follow up, or adds or edits a comment on an item, as an author."""
    if op.get("op") == "add_item":
        return op.get("list") == "followups"
    return op.get("op") in ("add", "edit") and "by" in op and str(op.get("thread")).endswith("/comments")


def replies(doc: Mapping[str, Any], op: Mapping[str, Any]) -> bool:
    """Whether the op answers the operator's own message: naming his entry, or following his latest live comment."""
    kind, _, rest = str(op.get("thread")).partition("/")
    item_id = rest.rsplit("/", 1)[0]
    items: list[Any] = doc.get(kind) or []
    item = next((i for i in items if i.get("id") == item_id), None)
    comments: list[Any] = (item.get("comments") if item else None) or []
    live = [e for e in comments if not e.get("deleted")]
    named = "reply_to" in op and any(e.get("id") == op["reply_to"] and e.get("by") == "operator" for e in live)
    return named or bool(live and live[-1].get("by") == "operator")


def _connect() -> Any:
    from scripts.swarm.store import redis_client  # pyright: ignore[reportUnknownVariableType]

    return redis_client()


class Gate:
    """The ledger server's write gate that holds a master lane comment or follow up to its warrant."""

    def __init__(self, slug: str, inner: Any, connect: Callable[[], Any] = _connect, home: Path | None = None) -> None:
        self.slug, self.inner, self.connect, self.home = slug, inner, connect, home
        self._redis: Any = None

    def apply(self, doc: Any, op: dict[str, Any], ctx: Any, apply: Callable[..., bool]) -> bool:
        """Refuse a master's unwarranted comment or follow up into ctx.refused, else pass the op to the inner gate."""
        from redis.exceptions import RedisError

        from scripts.swarm.naming import lane_of, resolve_name  # pyright: ignore[reportUnknownVariableType]
        from scripts.swarm.store import SwarmError

        if not talk_write(op):
            return self.inner.apply(doc, op, ctx, apply)
        by = str(resolve_name(str(op.get("by"))))
        if lane_of(by) not in MASTER_LANES or replies(doc, op):
            return self.inner.apply(doc, op, ctx, apply)
        who = Who(name=by, swarm=self.slug)
        try:
            mode = self._mode()
        except (RedisError, SwarmError) as exc:
            _log("fail-open", who, "ledger", f"{type(exc).__name__}: {exc}", self.home)
            return self.inner.apply(doc, op, ctx, apply)
        refused = decide(mode, who, "ledger", talk_refusal(str(op.get("text"))), self.home)
        if refused:
            ctx.refused.append(refused)
            return False
        return self.inner.apply(doc, op, ctx, apply)

    def _mode(self) -> str:
        from scripts.swarm.store import RedisStore

        if self._redis is None:
            self._redis = self.connect()
        gates: dict[str, str] = RedisStore(self._redis).config(self.slug).gates  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        return mode_of(gates)
