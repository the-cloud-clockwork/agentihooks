"""Live check that the swarm config the ledger page reads names the model a Claude master launches on, asked of the
installed ledger server over a swarm held in memory."""

import json
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

SLUG = "panel-master-model-probe"
WORKERS = "opus"


def shown() -> bool:
    """Whether the page's config gives Fable for an automatic master model, the set one as it is stored now, and Fable
    for a model of another harness, and leaves the workers' model as it is."""
    from scripts.swarm import default_models
    from scripts.swarm.store import SwarmConfig
    from scripts.swarm_ledger import ledger_server

    automatic = default_models.MASTER_DEFAULTS["claude"]
    published = SwarmConfig(SLUG, "/repo", 1, 1, claude_model=WORKERS)
    last_tick = json.dumps({"status": {"config": published.__dict__}})

    def last_published(_key: str) -> str:
        return last_tick

    def key(slug: str, name: str) -> str:
        return f"{slug}:{name}"

    def read(stored: str) -> tuple[Any, Any]:
        def config(_slug: str) -> SwarmConfig:
            return replace(published, lanes={"master": {"model": stored}})

        store = SimpleNamespace(redis=SimpleNamespace(get=last_published), key=key, config=config)
        with patch.object(ledger_server, "swarm_store", lambda: store):
            answer = ledger_server.swarm_part(SLUG, "config")["config"]
        return answer.get("master_model"), answer.get("claude_model")

    expected = {"auto": automatic, "": automatic, "sonnet": "sonnet", "gpt-6.1-sol": automatic}
    return all(read(stored) == (model, WORKERS) for stored, model in expected.items())
