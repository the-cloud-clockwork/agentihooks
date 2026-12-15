"""Time to live for everything injected into an agent: enforcements, runtime conditions, culture lines, seat notes,
freezes and focus rows end seven days after they are written unless the operator sets a longer time.

An entry written before this rule carries no end date. It ends seven days after its own write time (`at` or
`created_at`) when it has one, otherwise seven days after SHIPPED_AT_MS, the day this rule shipped (15 December 2026,
midnight UTC), so git held entries can be stamped with an explicit `ends_at` before they lapse.
"""

import os
import re
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any, cast

DAY_MS = 86_400_000
DEFAULT_TTL_MS = 7 * DAY_MS
SHIPPED_AT_MS = 1_797_292_800_000
REFUSAL = "a time to live longer than seven days is the operator's call; an agent writes at most seven days"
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


def expired(entry: Mapping[str, Any], now_ms: int) -> bool:
    """Whether the entry has reached its end at `now_ms`."""
    return ends(entry) <= now_ms


def is_operator(environ: Mapping[str, str] | None = None) -> bool:
    """Whether the calling session is the operator, by the swarm clearance check; without Redis, a session outside
    every swarm whose agent name is unset or operator."""
    from scripts.gates import base
    from scripts.swarm import clearance, store
    from scripts.swarm.store import Unreachable, store_errors

    env = os.environ if environ is None else environ
    who: Any = cast(Any, base).Who.from_env(env)
    try:
        return bool(cast(Any, clearance).is_operator(cast(Any, store).connect(env), who, env))
    except (Unreachable, *store_errors()):
        return not who.swarm and (env.get("AGENTIHOOKS_AGENT_NAME") or "operator") == "operator"


def expire_local(now_ms: int) -> dict[str, list[str]]:
    """Delete this host's runtime enforcements and runtime conditions whose end has come, by kind."""
    from hooks.context import conditions, enforcement

    return {"enforcements": enforcement.expire_runtime(now_ms), "conditions": conditions.expire_runtime(now_ms)}
