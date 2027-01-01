import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import Mock, patch

from hooks.prompt_budget import PromptBudget
from scripts.swarm import naming
from scripts.swarm_ledger import ledger_hook, storage

FORBIDDEN = "handled-history-and-unrelated-progress"


def bounded_timing() -> bool:
    me = naming.build("engineer", "abcdef", 1)
    peer = naming.build("engineer", "abcdef", 2)
    slug = cast(Any, naming).proof_slug({"AGENTIHOOKS_AGENT_NAME": me, "AGENTIHOOKS_SWARM_TASK": "prompt-gate-timing"})
    events = [
        {"rev": 1, "by": "operator", "kind": "comment", "target": "chat", "text": FORBIDDEN},
        {"rev": 2, "by": "operator", "kind": "sync requested", "target": "chat"},
    ]
    state: dict[str, Any] = {
        "phases": [{"id": "p1"}],
        "_meta": {
            "rev": 2,
            "members": {
                me: {"handled_rev": 1, "tools_since_progress": 7},
                peer: {"role": "member", "claims": ["tasks/t1"], "progress": FORBIDDEN},
            },
            "events": events,
        },
    }
    loads = json.loads

    def decoded(value: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(value, str) and FORBIDDEN in value:
            raise ValueError("the prompt gate decoded unrelated history")
        return loads(value, *args, **kwargs)

    try:
        with TemporaryDirectory(prefix="agentihooks-prompt-proof-") as folder:
            directory = Path(folder)
            cast(Any, storage.build(directory / storage.DATABASE)).import_document(slug, state)
            log = Mock()
            with (
                patch.object(storage, "shared", return_value=None),
                patch.object(ledger_hook, "LEDGER_DIR", directory),
                patch.object(json, "loads", side_effect=decoded),
                patch("hooks.prompt_budget.log", log),
            ):
                found = ledger_hook.gate_state(slug, me)
                PromptBudget(start=0.0, soft=5, hard=5, clock=lambda: 0.25).report()
            log.assert_called_once_with("prompt hook budget", {"elapsed_s": 0.25, "cut": "", "skipped": [], "slow": {}})
            return (
                found is not None
                and found["_meta"]["members"][me]["tools_since_progress"] == 7
                and found["_meta"]["members"][peer] == {"role": "member", "claims": ["tasks/t1"]}
                and found["_meta"]["events"] == events[1:]
            )
    except (AssertionError, KeyError, TypeError, ValueError):
        return False
