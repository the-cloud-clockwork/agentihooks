"""Live check that a stop signal in the middle of a ledger call ends the hub reconciler's pass and the controller's
start check, asked of the installed code in new processes that signal themselves. No ledger is contacted."""

import io
import json
import signal
import sys
import time
from collections.abc import Callable
from contextlib import redirect_stderr
from types import SimpleNamespace
from typing import Any, NoReturn, cast
from unittest.mock import patch

from scripts.feature_checks import ledger_stop_order

SLUG = "proof-000000-t0-1"
ENVIRON = {
    "AGENTIHOOKS_DEPLOYMENT": "distributed",
    "AGENTIHOOKS_CONTROL_SWARM": SLUG,
    "AGENTIHOOKS_CONTROL_PROOF": json.dumps({"agent": "probe", "task": "probe"}),
    "AGENTIHOOKS_LAUNCH_PROJECTS": "probe",
}
PLAY = """
from scripts.feature_checks import stop_order_places

stop_order_places.play({place!r})
"""


def _stop(*_: object) -> NoReturn:
    sys.exit(ledger_stop_order.STOPPED)


def _refuse(*_: object, **__: object) -> NoReturn:
    sys.exit("server refused: 403 probe")


def _silent(*_: object, **__: object) -> NoReturn:
    raise ConnectionRefusedError("probe")


def _cut(*_: object, **__: object) -> None:
    signal.raise_signal(signal.SIGTERM)
    time.sleep(ledger_stop_order.SECONDS)


def _empty(*_: object) -> list[str]:
    return []


def _hub(answer: Callable[..., None]) -> bool:
    """Whether the reconciler passed over the swarm whose ledger read ended in ``answer``."""
    from scripts.hub import reconciler

    skipped: dict[str, str] = {}
    store = SimpleNamespace(execution_registry=SimpleNamespace(live=_empty, newest=_empty))
    list(cast(Any, reconciler)._unsettled(store, SimpleNamespace(tasks_where=answer), SLUG, skipped))
    return SLUG in skipped


def _controller(answer: Callable[..., None]) -> bool:
    """Whether the controller's start check reported the ledger call that ended in ``answer`` and returned."""
    from scripts.swarm_ledger import proof_ledger
    from scripts.swarm_v2 import proof_swarm

    said = io.StringIO()
    with patch.object(proof_ledger, "call", answer), redirect_stderr(said):
        proof_swarm.run(ENVIRON, cast(Any, SimpleNamespace(slugs=_empty)))
    return "the proof ledger route failed" in said.getvalue()


PLACES = {"hub": _hub, "controller": _controller}


def play(place: str) -> None:
    """Answer the ledger call of ``place`` with a refusal and a refused connection, which must end nothing, then cut it
    with a stop signal, which must end this process with the code of the signal handler."""
    signal.signal(signal.SIGTERM, _stop)
    for answer in (_refuse, _silent):
        if not PLACES[place](answer):
            sys.exit(f"the {place} lost a failed ledger call")
    PLACES[place](_cut)


def ended(place: str, before: str = "") -> int:
    """The exit code of a new process that plays ``place`` after running the code ``before``."""
    return ledger_stop_order.ended(before + PLAY.format(place=place))


def kept() -> bool:
    """Whether a failed ledger call ended neither place and the stop signal ended both with its handler's code."""
    return all(ended(place) == ledger_stop_order.STOPPED for place in PLACES)
