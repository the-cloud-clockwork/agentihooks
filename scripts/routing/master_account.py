import os
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from hooks.context.account_sessions import CODEX_DEFAULT, CODEX_TOKEN_PREFIX, TOKEN_PREFIX
from scripts.routing.settings import SettingsStore
from scripts.routing.slots import API, INTERACTIVE, SUBSCRIPTION

if TYPE_CHECKING:
    from scripts.claude_quota_balancer import RowMarks

HARNESSES = ("claude", "codex")
LOGIN_SLOTS = range(2, 6)


@dataclass(frozen=True)
class MasterAccount:
    harness: str
    slug: str
    tier: str = ""
    kind: str = SUBSCRIPTION
    slot: int = 1

    @property
    def marker(self) -> str:
        return f"MASTER {self.tier}".rstrip()


_READING: ContextVar[list[tuple[MasterAccount, ...]] | None] = ContextVar("live_masters_reading", default=None)


def _kind(harness: str, slug: str, environ: Mapping[str, str]) -> str:
    if harness == "claude":
        return SUBSCRIPTION if environ.get(f"{TOKEN_PREFIX}{slug}") else INTERACTIVE
    return INTERACTIVE if slug == CODEX_DEFAULT else SUBSCRIPTION


def check(harness: str, slug: str, environ: Mapping[str, str]) -> None:
    if harness == "codex" and slug != CODEX_DEFAULT and not environ.get(f"{CODEX_TOKEN_PREFIX}{slug}"):
        raise ValueError(f"unknown codex token slug {slug}: no {CODEX_TOKEN_PREFIX}{slug} is set")


def declare(
    store: SettingsStore,
    declarations: Mapping[str, tuple[str, str | None]],
    environ: Mapping[str, str],
    actor: str,
    now: float,
) -> None:
    for harness, (slug, _) in declarations.items():
        check(harness, slug, environ)
    for harness, (slug, tier) in declarations.items():
        store.set(f"master-account-{harness}", slug, actor, now)
        store.set(f"master-tier-{harness}", tier, actor, now)


def claim(store: SettingsStore, harness: str, slug: str, environ: Mapping[str, str], actor: str, now: float) -> str:
    check(harness, slug, environ)
    return str(store.claim(f"master-account-{harness}", slug, actor, now))


def clear(store: SettingsStore, harnesses: Iterable[str], actor: str, now: float) -> None:
    for harness in harnesses:
        store.set(f"master-account-{harness}", None, actor, now)
        store.set(f"master-tier-{harness}", None, actor, now)


def _account(
    values: Mapping[str, object], key: str, harness: str, slot: int, environ: Mapping[str, str]
) -> MasterAccount | None:
    slug = values.get(f"master-account-{key}")
    if not isinstance(slug, str):
        return None
    tier = values.get(f"master-tier-{key}")
    return MasterAccount(harness, slug, tier if isinstance(tier, str) else "", _kind(harness, slug, environ), slot)


def declared(store: SettingsStore, environ: Mapping[str, str]) -> dict[str, MasterAccount]:
    values = store.all()
    return {harness: account for harness in HARNESSES if (account := _account(values, harness, harness, 1, environ))}


def logins(store: SettingsStore, environ: Mapping[str, str]) -> tuple[MasterAccount, ...]:
    """Every declared master login account: each harness's slot 1, then Claude slots 2 to 5, each account once."""
    values = store.all()
    keys = [(harness, harness, 1) for harness in HARNESSES]
    keys += [(f"claude-{slot}", "claude", slot) for slot in LOGIN_SLOTS]
    found: dict[tuple[str, str], MasterAccount] = {}
    for key, harness, slot in keys:
        account = _account(values, key, harness, slot, environ)
        if account is not None:
            found.setdefault((account.harness, account.slug), account)
    return tuple(found.values())


def load(environ: Mapping[str, str]) -> dict[str, MasterAccount]:
    from scripts.routing import place
    from scripts.routing.settings import open_store

    return declared(open_store(place._client(environ), environ), environ)


def load_logins(environ: Mapping[str, str]) -> tuple[MasterAccount, ...]:
    from scripts.routing import place
    from scripts.routing.settings import open_store

    return logins(open_store(place._client(environ), environ), environ)


@contextmanager
def one_reading() -> Iterator[None]:
    """Within it the live masters are looked up in the store once, so every gate of one account check judges the same
    lookup; one that fails is not kept, and nothing is kept past the end."""
    token = _READING.set([])
    try:
        yield
    finally:
        _READING.reset(token)


def load_live(environ: Mapping[str, str]) -> tuple[MasterAccount, ...]:
    kept = _READING.get()
    if kept:
        return kept[0]
    found = _live(environ)
    if kept is not None:
        kept.append(found)
    return found


def _live(environ: Mapping[str, str]) -> tuple[MasterAccount, ...]:
    from scripts.swarm import store as swarm_store
    from scripts.swarm_v2 import masters

    store = cast(Any, swarm_store).connect(environ)
    found: dict[tuple[str, str], MasterAccount] = {}
    any_held = False
    for slug in store.slugs():
        agents = cast(list[swarm_store.AgentRecord], store.agents(slug))
        records = {agent.name: agent for agent in agents}
        held = cast(dict[str, str], cast(Any, masters).held(store.redis, slug, agents))
        for name in held.values():
            agent = records.get(name)
            if agent is None and store.config(slug).state == "stopped":
                continue
            any_held = True
            if agent is None or agent.harness not in HARNESSES or not agent.account:
                raise swarm_store.Unreachable("A live master account cannot be read")
            if agent.route_kind != API:
                found.setdefault(
                    (agent.harness, agent.account),
                    MasterAccount(agent.harness, agent.account, kind=agent.route_kind),
                )
    if not any_held:
        raise swarm_store.Unreachable("No live master seat is held in any swarm")
    return tuple(found.values())


def row_marks(current: str = "", environ: Mapping[str, str] = os.environ) -> "RowMarks":
    from scripts.claude_quota_balancer import RowMarks
    from scripts.routing import reservation

    return RowMarks(current, load(environ).get("claude"), reservation.slot_gate("claude", environ).reason)
