"""Play of the installed claim fence on message servers that answer about the claims alone: it reads the claim without the
view of the swarm, whose event and dead letter streams it never needs."""

import json
import os
from types import SimpleNamespace
from unittest.mock import patch

SLUG = "probe"


class ClaimsOnly:
    """A bus that opens the claims of one swarm and never answers about its other streams."""

    def __init__(self, revision: int) -> None:
        self.value = json.dumps({"state": "started", "claim_revision": revision})

    def swarm_state(self, swarm: str, bucket: str) -> "ClaimsOnly":
        if (swarm, bucket) != (SLUG, "spoke-work"):
            raise TimeoutError(f"the server did not name {bucket} of {swarm} in time")
        return self

    def get(self, key: str) -> SimpleNamespace:
        return SimpleNamespace(value=self.value, revision=9)

    def for_swarm(self, swarm: str) -> None:
        raise TimeoutError("the server did not name the event stream in time")

    def close(self) -> None:
        pass


def told() -> bool:
    """Whether the fence knows a held and a lost claim there, and the bus of the message servers opens one store."""
    from hooks.context import claim_fence
    from scripts.events.nats import NatsBus

    with (
        patch.dict(os.environ, {claim_fence.SWARM: SLUG}),
        patch.object(claim_fence, "open_bus", return_value=ClaimsOnly(7)),
    ):
        answers = [claim_fence.owned(json.dumps({"key": "claim", "revision": pinned})) for pinned in (7, 8)]
    return answers == [True, False] and hasattr(NatsBus, "swarm_state")
