"""Live check that the installed tick commands work on the ledger folder of the proof swarm they tick while the env files
and the shell name the live ledger, that a real swarm's tick keeps the live one, and that a proof naming no folder is
refused. It opens no ledger and runs no pass: it reads the settings in force when a pass would begin, on a throwaway
home with made up addresses."""

import os
import sys
import tempfile
from argparse import Namespace
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

from scripts import proof_own_ledger
from scripts.feature_checks.proof_own_ledger import ADDRESSES, LIVE
from scripts.feature_checks.proof_own_store import NORMAL, PROOF, machine


def _store(slug: str) -> Any:
    """A store that holds one swarm made on a ledger folder of its own, with no mark of the controller."""
    from scripts.swarm.store import SwarmConfig

    store: Any = MagicMock()
    store.slugs.return_value = [slug]
    store.config.return_value = SwarmConfig(slug, "", 0, 0, scratch=True)
    store.redis.exists.return_value = 0
    return store


def _one(store: Any, slug: str) -> None:
    from scripts.swarm import cli

    cli.cmd_swarm_tick(store, Namespace(slug=slug))


def _host(store: Any, slug: str) -> None:
    from scripts.swarm import cli

    commands: Any = cli
    commands._tick_host(store, 0.0)


def _settings(command: Callable[[Any, str], None], folder: Path, slug: str, named: dict[str, str]) -> dict[str, str]:
    """The settings in force when the command begins its pass over the swarm."""
    from hooks.context import documentation_session
    from scripts import herdr_gc, operator_env
    from scripts.swarm import cli, tick_stop
    from scripts.swarm_ledger import authority_context

    seen: dict[str, str] = {}

    def begins(*_: Any, **__: Any) -> list[str]:
        seen.update(os.environ)
        return []

    shell = {**machine(folder, "".join(f"{name}={LIVE}\n" for name in ADDRESSES)), **dict.fromkeys(ADDRESSES, LIVE)}
    with (
        patch.dict(os.environ, {**shell, **named}, clear=True),
        patch.object(cli, "run_tick", begins),
        patch.object(cli, "_reconcile_services"),
        patch.object(sys, "setswitchinterval"),
        patch.object(tick_stop, "run", begins),
        patch.object(authority_context, "for_tick", lambda store: nullcontext(store.slugs())),
        patch.object(operator_env, "classifier"),
        patch.object(documentation_session, "schedule_retry"),
        patch.object(herdr_gc, "run", return_value=[]),
    ):
        command(_store(slug), slug)
    return seen


def _kept(command: Callable[[Any, str], None], folder: Path) -> bool:
    """Whether the command gives the proof its own ledger, a real swarm the live one and an unnamed proof a refusal."""
    from scripts.swarm.store import SwarmError

    places = [folder / name for name in ("proof", "real", "unnamed")]
    for place in places:
        place.mkdir(parents=True)
    own = {proof_own_ledger.FOLDER: str(folder / "own-ledger")}
    proof = _settings(command, places[0], PROOF, own)
    real = _settings(command, places[1], NORMAL, {})
    try:
        _settings(command, places[2], PROOF, {})
    except SwarmError as reason:
        refused = proof_own_ledger.FOLDER in str(reason) and LIVE not in str(reason)
    else:
        refused = False
    taken = proof.get(proof_own_ledger.FOLDER) == own[proof_own_ledger.FOLDER] and not set(ADDRESSES) & set(proof)
    return refused and taken and all(real.get(name) == LIVE for name in ADDRESSES)


def holds() -> bool:
    """Whether both tick commands keep a proof on its own ledger and a real swarm on the live one."""
    with tempfile.TemporaryDirectory(prefix="proof-tick-ledger-") as folder:
        return _kept(_one, Path(folder) / "one") and _kept(_host, Path(folder) / "host")
