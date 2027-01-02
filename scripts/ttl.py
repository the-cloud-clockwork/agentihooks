"""Conditions are guardrails and never expire; nothing here ends, skips or deletes one.

Time to live for what is injected into an agent: enforcements, culture lines, seat notes and focus rows end seven
days after they are written unless the operator sets a longer time.

An entry written before this rule carries no end date. It ends seven days after its own write time (`at` or
`created_at`) when it has one, otherwise seven days after SHIPPED_AT_MS, the day this rule shipped (15 December 2026,
midnight UTC), so git held entries can be stamped with an explicit `ends_at` before they lapse.

Standing entries, the canon notes of the seats and the operator rule register, follow
`standing_end`: the same seven days, counted from 24 December 2026 for older entries, and longer only with the
operator's words beside the entry.
"""

import os
import re
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any, cast

DAY_MS = 86_400_000
DEFAULT_TTL_MS = 7 * DAY_MS
SHIPPED_AT_MS = 1_797_292_800_000
STANDING_SHIPPED_AT_MS = 1_798_070_400_000
FORCED = "forced"
FORCED_WORDS = 3
REFUSAL = "a time to live longer than seven days is the operator's call; an agent writes at most seven days"
MAX_TTL_MS = 90 * DAY_MS
NEVER = "never_expires"
ABOVE_MAX = (
    "a time to live is at most 90 days; an enforcement that must stay longer is set to never expire: "
    "--never on the command line, never in the tool, never_expires in the file"
)
NEVER_REFUSAL = "an enforcement that never expires is the operator's call"
ONE_SETTING = "give either a time to live or never"
_UNITS = {"d": DAY_MS, "h": 3_600_000, "m": 60_000, "s": 1000}
_TTL = re.compile(r"(\d+)([dhms])")


class TtlError(ValueError):
    """A time to live that is malformed, not positive, or longer than the writer may set."""


def parse_ttl(text: str) -> int:
    """The time to live written as a count and a unit (d, h, m or s), in milliseconds."""
    match = _TTL.fullmatch(text.strip().lower())
    if not match or int(match.group(1)) < 1:
        raise TtlError(f"time to live is a positive count with a unit d, h, m or s, not {text!r}")
    return int(match.group(1)) * _UNITS[match.group(2)]


def ends_at(at_ms: int, ttl_ms: int | None = None, *, operator: bool = False) -> int:
    """When an entry written at `at_ms` ends: seven days later by default, `ttl_ms` later when the writer may set it."""
    if ttl_ms is None:
        return at_ms + DEFAULT_TTL_MS
    if ttl_ms < 1:
        raise TtlError("time to live must be positive")
    if ttl_ms > DEFAULT_TTL_MS and not operator:
        raise TtlError(REFUSAL)
    return at_ms + ttl_ms


def to_ms(value: object) -> int | None:
    """An epoch millisecond integer or an ISO 8601 time as epoch milliseconds, None for anything else."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp() * 1000)


def iso(ms: int) -> str:
    """Epoch milliseconds as an ISO 8601 UTC time ending in Z."""
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat().replace("+00:00", "Z")


def ends(entry: Mapping[str, Any]) -> int:
    """The entry's end in epoch milliseconds: its `ends_at`, else seven days after its `at` or `created_at`, else
    seven days after SHIPPED_AT_MS."""
    explicit = to_ms(entry.get("ends_at"))
    if explicit is not None:
        return explicit
    written = to_ms(entry.get("at"))
    if written is None:
        written = to_ms(entry.get("created_at"))
    return (SHIPPED_AT_MS if written is None else written) + DEFAULT_TTL_MS


def never(entry: Mapping[str, Any]) -> bool:
    """Whether the enforcement is set to never expire."""
    return entry.get(NEVER) is True


def within_max(ttl_ms: int) -> int:
    """`ttl_ms` when an enforcement may carry it: at most 90 days, above which only never to expire is left."""
    if ttl_ms > MAX_TTL_MS:
        raise TtlError(ABOVE_MAX)
    return ttl_ms


def expired(entry: Mapping[str, Any], now_ms: int) -> bool:
    """Whether the entry has reached its end at `now_ms`; one set to never expire has none."""
    return not never(entry) and ends(entry) <= now_ms


def forced(entry: Mapping[str, Any]) -> bool:
    """Whether the entry holds the operator's words for an end above seven days, at least FORCED_WORDS of them."""
    words = entry.get(FORCED)
    return isinstance(words, str) and len(words.split()) >= FORCED_WORDS


def standing_end(entry: Mapping[str, Any]) -> int:
    """The end of a canon note, a register rule or a shipped condition, in epoch milliseconds: seven days after its
    `renewed_at`, else its `at`, counted from STANDING_SHIPPED_AT_MS when that is older or missing. An earlier
    `ends_at` holds; a later one holds only beside the operator's words in `forced`."""
    written = to_ms(entry.get("renewed_at")) or to_ms(entry.get("at")) or 0
    limit = max(written, STANDING_SHIPPED_AT_MS) + DEFAULT_TTL_MS
    explicit = to_ms(entry.get("ends_at"))
    if explicit is None:
        return limit
    return explicit if forced(entry) else min(explicit, limit)


def standing_ended(entry: Mapping[str, Any], now_ms: int) -> bool:
    """Whether the standing entry has reached its end at `now_ms`."""
    return standing_end(entry) <= now_ms


def is_operator(environ: Mapping[str, str] | None = None) -> bool:
    """Whether the calling session is the operator by the swarm clearance check; it fails closed, so an identity
    that cannot be read, an unreachable store or any other error, a failed import included, means the session is not
    the operator."""
    env = os.environ if environ is None else environ
    try:
        from scripts.gates import base
        from scripts.swarm import clearance, store

        who: Any = cast(Any, base).Who.from_env(env)
        return bool(cast(Any, clearance).is_operator(cast(Any, store).connect(env), who, env))
    except Exception:
        return False


def expire_local(now_ms: int) -> dict[str, list[str]]:
    """Delete this host's runtime enforcements whose end has come. Conditions never end, so none is touched."""
    from hooks.context import enforcement

    return {"enforcements": enforcement.expire_runtime(now_ms)}
