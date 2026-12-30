import json
import sqlite3
from contextlib import closing, nullcontext
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock, patch

from hooks.prompt_budget import PromptBudget
from scripts.swarm import naming
from scripts.swarm_ledger import ledger_hook, storage
from scripts.swarm_ledger.repository import rows, sqlite

FORBIDDEN = "handled-history-and-unrelated-progress"


def bounded_timing() -> bool:
    me = naming.build("engineer", "abcdef", 1)
    peer = naming.build("engineer", "abcdef", 2)
    slug = cast(Any, naming).proof_slug({"AGENTIHOOKS_AGENT_NAME": me, "AGENTIHOOKS_SWARM_TASK": "prompt-gate-timing"})
    state: dict[str, Any] = {
        "phases": [{"id": "p1"}],
        "_meta": {
            "members": {
                me: {"handled_rev": 1, "tools_since_progress": 7},
                peer: {"role": "member", "claims": [], "progress": FORBIDDEN},
            },
            "events": [],
        },
    }
    loads = json.loads

    def decoded(value: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(value, str) and FORBIDDEN in value:
            raise ValueError("the prompt gate decoded unrelated history")
        return loads(value, *args, **kwargs)

    try:
        with closing(sqlite3.connect(":memory:")) as connection:
            connection.executescript(sqlite.SCHEMA + sqlite.ROWS_SCHEMA)
            connection.execute("INSERT INTO ledgers VALUES (?, 0, 0, '', '{}', 0)", (slug,))
            flat = cast("dict[str, tuple[Any, ...]]", cast(Any, rows).flatten(state))
            for table in rows.TABLES:
                connection.executemany(
                    f"INSERT INTO {table} VALUES (?, ?, ?, ?, ?, ?, ?)",
                    [(slug, path, *row[1:]) for path, row in flat.items() if row[0] == table],
                )
            events = [
                {"rev": 1, "by": "operator", "kind": "comment", "target": "chat", "text": FORBIDDEN},
                {"rev": 2, "by": "operator", "kind": "sync requested", "target": "chat"},
            ]
            connection.executemany(
                "INSERT INTO events VALUES (?, ?, ?, ?, ?)",
                [(slug, str(index), event["rev"], index, json.dumps(event)) for index, event in enumerate(events)],
            )
            connection.commit()
            directory = SimpleNamespace(read_only=lambda: nullcontext(connection))
            log = Mock()
            with (
                patch.object(storage, "store", return_value=directory),
                patch.object(json, "loads", side_effect=decoded),
                patch("hooks.prompt_budget.log", log),
            ):
                found = ledger_hook.gate_state(slug, me)
                PromptBudget(start=0.0, soft=5, hard=5, clock=lambda: 0.25).report()
            log.assert_called_once_with("prompt hook budget", {"elapsed_s": 0.25, "cut": "", "skipped": [], "slow": {}})
            return (
                found is not None
                and found["_meta"]["members"][me]["tools_since_progress"] == 7
                and found["_meta"]["members"][peer] == {"role": "member", "claims": []}
                and found["_meta"]["events"] == events[1:]
            )
    except (AssertionError, KeyError, TypeError, ValueError):
        return False
