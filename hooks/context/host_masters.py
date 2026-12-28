"""The newest answered look up of the live masters on this host, kept for every session here that asks the same store."""

import json
import time
from collections.abc import Iterable, Mapping
from typing import Any, cast

from hooks import state_file

KIND = "live-masters-host"
KEPT_S = 3_600.0


def _asked(harness: str, environ: Mapping[str, str]) -> str:
    """The harness, the swarm store and the swarms a session may read there; empty for a process without a store."""
    from scripts.events.config import SCOPED_ENV, SWARMS_ENV, URL_ENV, store_environ
    from scripts.storage.errors import StoreError
    from scripts.swarm.keyspace import ROOT

    try:
        found = store_environ(environ)
    except StoreError:
        return ""
    return json.dumps([harness, ROOT, *(found.get(name) or "" for name in (URL_ENV, SCOPED_ENV, SWARMS_ENV))])


def _answer(kept: Mapping[str, Any]) -> tuple[float, frozenset[str]] | None:
    at, accounts = kept.get("at"), kept.get("accounts")
    if not isinstance(at, (int, float)) or not isinstance(accounts, list):
        return None
    listed = cast("list[object]", accounts)
    names = frozenset(name for name in listed if isinstance(name, str))
    return (float(at), names) if all(isinstance(name, str) for name in listed) else None


def note(harness: str, accounts: Iterable[str], at: float, environ: Mapping[str, str]) -> None:
    """Keep what a look up answered at ``at``, unless a newer answer that is not from the future is kept already."""
    asked = _asked(harness, environ)
    if not asked:
        return

    def keep(kept: dict[str, Any]) -> None:
        held = _answer(kept)
        if held is None or not at < held[0] <= time.time():
            kept.clear()
            kept.update(at=at, accounts=sorted(accounts))

    state_file.update(KIND, asked, KEPT_S, keep)


def newest(harness: str, now: float, within: float, environ: Mapping[str, str]) -> frozenset[str] | None:
    """The accounts the newest answer named, None when it is ``within`` seconds old, from the future or unreadable."""
    asked = _asked(harness, environ)
    answer = _answer(state_file.read(KIND, asked, KEPT_S)) if asked else None
    return answer[1] if answer is not None and 0 <= now - answer[0] < within else None
