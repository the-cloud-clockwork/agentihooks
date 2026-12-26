"""Play of the installed claim fence on a store that does not answer: it starts TLS at once, lets the call pass, ends
nobody and leaves one count row in the swarm's gate log."""

import json
import os
import tempfile
from importlib import import_module
from typing import Any
from unittest.mock import patch

SLUG = "probe"


def told() -> bool:
    """Whether one check without an answer passes, asks for TLS at once each time and is counted."""
    from hooks.context import claim_fence
    from scripts.events.config import BusConfig

    log: Any = import_module("scripts.gates.log")
    tried: list[bool] = []

    def away(config: BusConfig) -> None:
        tried.append(config.tls_first)
        raise ConnectionError("away")

    with tempfile.TemporaryDirectory() as home:
        settings = {
            "HOME": home,
            "AGENTIHOOKS_HOME": f"{home}/.agentihooks",
            "AGENTIHOOKS_BUS": "nats",
            "AGENTIHOOKS_BUS_URL": "tls://probe.invalid:4222",
            "AGENTIHOOKS_BUS_CREDENTIALS": "",
            "AGENTIHOOKS_AGENT_NAME": "engineer@a1b2c3-0004",
            claim_fence.SWARM: SLUG,
            claim_fence.VARIABLE: json.dumps({"key": "claim", "revision": 7}),
        }
        with (
            patch.dict(os.environ, settings),
            patch.object(claim_fence, "open_bus", away),
            patch.object(claim_fence, "sleep"),
            patch.object(claim_fence, "terminate") as ended,
        ):
            passed = claim_fence.check({"hook_event_name": "PreToolUse", "tool_name": "Bash"}) is None
            kinds = [row["kind"] for row in log.recent(SLUG)]
    return passed and not ended.called and tried == [True] * claim_fence.ATTEMPTS and kinds == ["count"]
