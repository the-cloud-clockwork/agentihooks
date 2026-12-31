import json
import socket
import tempfile
from dataclasses import asdict
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

from scripts.codex_session.binding import RECORDS, VIEWERS, TransportRecord
from scripts.hive import auth
from scripts.inbox import cli
from scripts.inbox.store import InboxError
from scripts.scheduler import pane_hosts, pane_probe
from scripts.scheduler.pane_watch import Watch
from scripts.swarm import naming


class Herdr:
    def __init__(self) -> None:
        self.actions = 0
        self.notices = 0

    def machines(self) -> list[str]:
        return ["local"]

    def observe(self, machine: str) -> list[dict[str, Any]]:
        return [
            {
                "slug": "probe",
                "agent": naming.build("engineer", "a1b2c3", 1),
                "execution": "probe",
                "pane": "probe-pane",
                "terminal": "probe-terminal",
                "owned": True,
                "present": True,
                "agent_alive": True,
                "viewer_alive": False,
                "last_lines": "viewer ended",
            }
        ]

    def act(self, machine: str, row: dict[str, Any], action: str) -> None:
        if action != "reopen":
            raise RuntimeError("unexpected pane mutation")
        self.actions += 1

    def notify(self, slug: str, reason: str) -> None:
        self.notices += 1

    def current_targets(self, machine: str) -> dict[str, str] | None:
        return None

    def refresh(self, targets: dict[str, str]) -> None:
        raise RuntimeError("unexpected machine mutation")

    def slugs(self) -> list[str]:
        return ["probe"]


def departed_viewer() -> bool:
    record = TransportRecord(
        "execution",
        1,
        "seat",
        naming.build("engineer", "a1b2c3", 1),
        "task",
        "unix:///socket",
        server_pid=1,
        server_start_identity=1,
        host_id=socket.gethostname(),
    )
    saved = {
        f"probe:{VIEWERS}": {"pane": json.dumps([record.execution_id, "terminal"])},
        f"probe:{RECORDS}": {record.execution_id: json.dumps(asdict(record))},
    }
    store = Mock()
    store.slugs.return_value = ["probe"]
    store.agents.return_value = []

    def key(slug: str, part: str) -> str:
        return f"{slug}:{part}"

    def values(key: str, fields: list[str]) -> list[str | None]:
        return [saved[key].get(field) for field in fields]

    def value(key: str, field: str) -> str | None:
        return saved[key].get(field)

    def all_values(key: str) -> dict[str, str]:
        return saved[key]

    store.key.side_effect = key
    store.redis.hmget.side_effect = values
    store.redis.hget.side_effect = value
    store.redis.hgetall.side_effect = all_values

    def call(argv: list[str], environ: dict[str, str]) -> dict[str, Any]:
        if argv[:2] == ["pane", "list"]:
            return {"panes": [{"pane_id": "pane", "terminal_id": "terminal"}]}
        return {"process_info": {"foreground_processes": [{"name": "bash", "pid": 1}]}}

    with (
        patch.object(pane_probe, "call", call),
        patch.object(pane_probe.herdr_panes, "load", return_value=[]),
        patch.object(pane_probe, "process_table", return_value={}),
        patch.object(pane_probe.supervisor, "start_time", return_value=None),
    ):
        rows = pane_probe.observe({}, store)
    return len(rows) == 1 and rows[0].get("execution") == record.execution_id and rows[0]["agent_alive"] is False


def background_notice() -> bool:
    with (
        patch.object(pane_hosts, "run", return_value="") as sent,
        patch.object(cli, "registered_name", return_value=""),
    ):
        pane_hosts.Hosts({}).notify("probe", "agent process ended")
        try:
            return cli.identity(sent.call_args.args[1]) in cli.NOTICE_SENDERS
        except InboxError:
            return False


def probe() -> bool:
    backend = Herdr()
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        for now in (1000, 1120, 1240, 1360, 1480):
            Watch(root, backend).run_pass(now)
        evidence = Watch(root, backend).last_day(1480)
        return (
            departed_viewer()
            and background_notice()
            and "swarm:pane-watch" in auth.writable_keys("watch-proof")
            and backend.actions == 3
            and backend.notices == 1
            and any(row["action"] == "reopen" and row["outcome"] == "success" for row in evidence)
        )
