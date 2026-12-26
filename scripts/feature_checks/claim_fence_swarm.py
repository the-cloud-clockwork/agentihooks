"""Play of the installed claim fence on a made up claim that a scoped bus holds: it keeps the worker while the claim is
its own, and knows a claim that was taken over."""

import json
import os
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

SLUG = "probe"


class _Scoped:
    """A bus that, like a hive member's, opens no state before a swarm is selected."""

    def __init__(self, revision: int) -> None:
        self.entry = SimpleNamespace(value=json.dumps({"state": "started", "claim_revision": revision}), revision=9)

    def state(self, bucket: str) -> Any:
        raise PermissionError("select a swarm before opening scoped state")

    def for_swarm(self, swarm: str) -> Any:
        rows = {"claim": self.entry} if swarm == SLUG else {}
        return SimpleNamespace(state=lambda bucket: SimpleNamespace(get=rows.get))

    def close(self) -> None:
        pass


def _held(revision: int) -> bool | None:
    from hooks.context import claim_fence

    with (
        patch.dict(os.environ, {claim_fence.SWARM: SLUG}),
        patch.object(claim_fence, "open_bus", return_value=_Scoped(revision)),
        patch.object(claim_fence, "report"),
    ):
        return claim_fence.owned(json.dumps({"key": "claim", "revision": 7}))


def told() -> bool:
    """Whether the fence says held for its own claim and lost for one a successor took."""
    return _held(7) is True and _held(8) is False
