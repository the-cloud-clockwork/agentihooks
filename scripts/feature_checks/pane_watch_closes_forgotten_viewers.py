"""Live check that the installed screen watch closes the viewer of an agent that left and whose transport record is
deleted, and only names the screen beside it that nobody recorded."""

import json
import tempfile
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

from scripts.codex_session.binding import RECORDS, VIEWERS
from scripts.scheduler import pane_probe
from scripts.scheduler.pane_watch import Watch
from scripts.swarm import naming


def _store(agent: str) -> Mock:
    saved = {
        f"probe:{VIEWERS}": {"viewer": json.dumps(["execution", "terminal"])},
        f"probe:{RECORDS}": {},
    }

    def key(slug: str, part: str) -> str:
        return f"{slug}:{part}"

    def values(key: str, fields: list[str]) -> list[str | None]:
        return [saved[key].get(field) for field in fields]

    def value(key: str, field: str) -> str | None:
        return saved[key].get(field)

    store = Mock()
    store.slugs.return_value = ["probe"]
    store.agents.return_value = []
    store.key.side_effect = key
    store.redis.hmget.side_effect = values
    store.redis.hget.side_effect = value
    store.redis.lrange.return_value = [
        json.dumps({"name": agent, "execution_id": "execution", "reason": "finished", "ended_at": 1})
    ]
    return store


def holds() -> bool:
    agent = naming.build("engineer", "a1b2c3", 1)
    attach = ["python", "-m", "scripts.codex_session", "attach", "--slug", "probe", "--agent", agent]
    closed: list[str] = []

    def call(argv: list[str], environ: dict[str, str]) -> dict[str, Any]:
        if argv[:2] == ["pane", "list"]:
            return {"panes": [{"pane_id": pane, "terminal_id": "terminal"} for pane in ("viewer", "stranger")]}
        if argv[:2] == ["pane", "close"]:
            closed.append(argv[2])
            return {}
        return {"process_info": {"foreground_processes": [{"name": "python", "pid": 1, "argv": attach}]}}

    def observe(machine: str) -> list[dict[str, Any]]:
        return pane_probe.snapshot({})

    def act(machine: str, row: dict[str, Any], action: str) -> None:
        pane_probe.act(row, action, {})

    backend = Mock()
    backend.machines.return_value = ["local"]
    backend.observe.side_effect = observe
    backend.act.side_effect = act
    with (
        tempfile.TemporaryDirectory() as folder,
        patch.object(pane_probe, "connect", return_value=_store(agent)),
        patch.object(pane_probe, "call", call),
        patch.object(pane_probe, "screen", return_value="last line"),
        patch.object(pane_probe, "process_table", return_value={}),
        patch.object(pane_probe.herdr_panes, "load", return_value=[]),
    ):
        watch = Watch(Path(folder), backend)
        watch.run_pass(1000)
        saved = watch.last_day(1000)
    ended = [row for row in saved if row["pane"] == "viewer"]
    strange = [row for row in saved if row["pane"] == "stranger"]
    return (
        closed == ["viewer"]
        and [row["outcome"] for row in ended] == ["pending", "success"]
        and ended[0]["last_lines"] == "last line"
        and ended[0]["reason"] == "agent left the swarm: finished"
        and [row["action"] for row in strange] == ["leave unchanged"]
    )
