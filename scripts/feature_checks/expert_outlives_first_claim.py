"""Play of the installed terminal server start and claim guard on a claim that moved: a server an engineer's launch
started carries nothing of that engineer, an expert that holds the claim all the same lives, and a worker whose own
claim moved is ended by name."""

import json
import os
import tempfile
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

SLUG = "probe"
WORKER = "engineer@a1b2c3-0004"
EXPERT = "expert@a1b2c3-0005"
CLAIM = json.dumps({"key": "claim", "revision": 7, "name": WORKER})


class _Moved:
    """A bus whose one claim a successor took."""

    def for_swarm(self, swarm: str) -> "_Moved":
        return self

    def state(self, bucket: str) -> "_Moved":
        return self

    def get(self, key: str) -> SimpleNamespace:
        return SimpleNamespace(value=json.dumps({"state": "started", "claim_revision": 8}), revision=9)

    def close(self) -> None:
        pass


def _launch(name: str, lane: str, home: str) -> dict[str, str]:
    return {
        "HOME": home,
        "AGENTIHOOKS_HOME": f"{home}/.agentihooks",
        "AGENTIHOOKS_AGENT_NAME": name,
        "AGENTIHOOKS_SWARM": SLUG,
        "AGENTIHOOKS_SWARM_LANE": lane,
        "AGENTIHOOKS_SWARM_TASK": "t-probe",
        "AGENTIHOOKS_LEDGER_AGENT_TOKEN": "made up",
        "AGENTIHOOKS_CLAIM_FENCE": CLAIM,
    }


def _guard(environ: dict[str, str]) -> tuple[str | None, bool]:
    """What the guard says to a session with these variables, and whether it ended it."""
    from hooks.context import claim_fence

    fence: Any = claim_fence
    with (
        patch.dict(os.environ, environ),
        patch.object(fence, "open_bus", return_value=_Moved()),
        patch.object(fence, "agent_pid", return_value=0),
        patch.object(fence, "terminate") as ended,
    ):
        return fence.check({"hook_event_name": "SessionStart"}), ended.called


def outlives() -> bool:
    """Whether the server drops the engineer, the expert lives and the worker is ended by its name."""
    from scripts import herdr_host

    with tempfile.TemporaryDirectory() as home:
        carried = herdr_host.server_environ(_launch(WORKER, "eng", home))
        lives = _guard(_launch(EXPERT, "expert", home)) == (None, False)
        said, ended = _guard(_launch(WORKER, "eng", home))
    clean = {name for name in carried if name.startswith("AGENTIHOOKS_")} == {"AGENTIHOOKS_HOME"}
    return clean and lives and ended and WORKER in (said or "")
