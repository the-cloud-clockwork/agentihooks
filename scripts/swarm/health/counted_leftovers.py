"""Findings for Codex sessions the balance table would count with nothing living behind them: a connection record the
sweep left on a machine that is gone, and a counted account no live hive holds a login for."""

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from hooks.context.account_sessions import API_ACCOUNT, CODEX_DEFAULT
from scripts.codex_session import binding
from scripts.routing.slots import account_key
from scripts.swarm.health.findings import MINUTE_MS, Finding

if TYPE_CHECKING:
    from scripts.swarm.store import RedisStore

KIND = "counted leftover"
SUBJECT = "records"
LATE_MS = binding.HOME_RECLAIM_MS + 60 * MINUTE_MS


def _records(raws: list[str]) -> tuple[list[binding.TransportRecord], int]:
    read = [record for raw in raws if (record := binding.readable(raw))]
    return [record for record in read if record.state not in {binding.EXITED, binding.FAILED}], len(raws) - len(read)


def _left(records: list[binding.TransportRecord], unreadable: int, live: set[str], now_ms: int) -> list[Finding]:
    left = [
        record for record in records if record.host_id not in live and binding.quiet_since(record, now_ms - LATE_MS)
    ]
    evidence = tuple(sorted(f"{record.agent_name} on {record.host_id}" for record in left))
    evidence += (f"{unreadable} unreadable",) if unreadable else ()
    count = len(left) + unreadable
    if not count:
        return []
    return [
        Finding(
            KIND,
            SUBJECT,
            f"{count} Codex connection records have no running server",
            evidence,
            "a record ends within 25 hours of its machine",
            count,
        )
    ]


def _without_login(records: list[binding.TransportRecord], hives: Sequence[Mapping[str, Any]]) -> list[Finding]:
    logins = {account_key(slot["account"]) for hive in hives for slot in hive["slots"] if slot["harness"] == "codex"}
    agents: dict[str, list[str]] = {}
    for record in records:
        if record.account not in ("", CODEX_DEFAULT, API_ACCOUNT) and account_key(record.account) not in logins:
            agents.setdefault(record.account, []).append(record.agent_name)
    return [
        Finding(
            KIND,
            account,
            f"{len(names)} Codex sessions count on {account}, which no live hive has a login for",
            tuple(sorted(names)),
            "every counted account has a living login",
            len(names),
        )
        for account, names in sorted(agents.items())
    ]


def findings(store: "RedisStore", slug: str, hives: list[dict[str, Any]], now_ms: int) -> list[Finding]:
    """Nothing is judged while no hive is live, as then no machine and no login can be told from a gone one."""
    from scripts.hive import registry

    beating = [hive for hive in hives if registry.live(hive, now_ms)]
    live = binding.live_machines(beating, now_ms)
    if not live:
        return []
    records, unreadable = _records(binding.held_records(store, slug))
    return [*_left(records, unreadable, live, now_ms), *_without_login(records, beating)]
