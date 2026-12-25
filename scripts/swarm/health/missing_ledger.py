"""Swarms the controller skips because their ledger does not exist: one finding each, shown in the status of every swarm
since the skipped one gets no pass of its own."""

from typing import Any

from scripts.swarm.health import kept
from scripts.swarm.health.findings import MINUTE_MS, Finding
from scripts.swarm.store import RedisStore

KEY = "missing-ledger"
KIND = "missing ledger"


def note(store: RedisStore, slug: str, at: int, error: BaseException) -> None:
    """Keep that the controller skipped the swarm, with the time of the first skip in a row."""
    since: int = kept.read(store, slug, KEY).get("ledger", {}).get("since", at)
    kept.write(store, slug, KEY, at, "ledger", {"since": since, "error": str(error)})


def clear(store: RedisStore, slug: str) -> None:
    """Forget the skips once the swarm's ledger answers."""
    client: Any = store
    client.redis.delete(store.key(slug, KEY))


def findings(store: RedisStore, now_ms: int) -> list[Finding]:
    """Return one finding for each stored swarm whose ledger was missing when the controller last looked."""
    index: Any = store
    slugs: list[str] = index.slugs()
    found: list[Finding] = []
    for slug in slugs:
        row: dict[str, Any] = kept.read(store, slug, KEY).get("ledger", {})
        if not row:
            continue
        minutes = max(0, now_ms - row["since"]) // MINUTE_MS
        found.append(
            Finding(
                KIND,
                slug,
                f"The controller has skipped swarm {slug} for {minutes} minutes because it has no ledger; "
                f"agentihooks swarm remove {slug} clears it once it has no agents",
                (row["error"],),
                "a ledger for every swarm",
                minutes,
            )
        )
    return found
