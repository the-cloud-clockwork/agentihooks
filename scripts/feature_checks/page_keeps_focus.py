"""Live check that the estimates of the ledger health probe and the ledger watchdog keep the Doctor phase and the watched
focus of the last full estimate, and that a full one clears them, played by the installed code over a store and a
ledger record held in memory."""

import time
from types import SimpleNamespace
from typing import Any

from scripts.feature_checks import op_context_typed

SLUG = "probe"
WATCHED = ["the focus on probe"]


def kept() -> bool:
    """Whether the focus outlives each probe and watchdog write and ends with the full write that names none."""
    from scripts.doctor import loop, priming
    from scripts.swarm import freeze, ledger_probe, ledger_watchdog, time_left

    meta: dict[str, Any] = {"rev": 0, "stamps": {}, "events": []}
    ledger = SimpleNamespace(metadata=_nothing, time_left=client(meta).time_left)

    def config(slug: str) -> SimpleNamespace:
        return SimpleNamespace(template=priming.TEMPLATE)

    store = SimpleNamespace(redis=SimpleNamespace(get=_nothing), key="{}:{}".format, config=config)

    def full(watched: list[str]) -> None:
        time_left.refresh(SLUG, store, ledger, None, {freeze.WATCHED: watched})

    def left() -> list[tuple[object, object]]:
        """The focus the ledger holds after a probe write, then after the watchdog's writes."""
        inputs = time_left.inputs_of(store, SLUG, None)
        ledger_probe.measure(ledger, SLUG, inputs)
        probed = _focus(meta)
        ledger_watchdog.writes(ledger, SLUG, inputs, time.monotonic)
        return [probed, _focus(meta)]

    full(WATCHED)
    held = left()
    full([])
    return held == [(loop.FIX_PHASE, WATCHED)] * 2 and left() == [(loop.FIX_PHASE, [])] * 2


def _nothing(name: str) -> None:
    return None


def _focus(meta: dict[str, Any]) -> tuple[object, object]:
    inputs = meta["time_left"]["inputs"]
    return inputs.get("fix_phase"), inputs.get("watched")


def client(meta: dict[str, Any]) -> Any:
    """The installed ledger client, its ops applied by the ledger's own time left op to ``meta``."""
    op_context_typed.importable()
    from scripts.swarm.ledger_client import LedgerClient
    from scripts.swarm_ledger import ledger_core, ledger_time_left

    class Client(LedgerClient):
        def _call(self, slug: str, ops: list[dict[str, Any]] | None = None) -> dict[str, Any]:
            for op in ops or []:
                ledger_time_left.check(op)
                doc: dict[str, Any] = {"phases": [], "followups": [], "tasks": []}
                ledger_time_left.apply(doc, op, ledger_core.Context(meta, 1))
            return {}

    return Client()
