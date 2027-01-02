from __future__ import annotations

import hashlib
import os
import shlex
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from scripts.hive import machine
from scripts.hive.auth import HiveError

SOURCE = "hive-view"
CLI = Callable[[list[str]], dict[str, Any]]


@dataclass(frozen=True)
class Agent:
    key: str
    name: str
    member: str
    target: str
    terminal: str
    kind: str
    state: str

    @property
    def route(self) -> str:
        return hashlib.sha256(f"{self.member}\n{self.target}\n{self.terminal}".encode()).hexdigest()


def viewer(agent: Agent) -> list[str]:
    command = [
        sys.executable,
        "-m",
        "scripts.swarm_v2.herdr.hive_session",
        "view",
        "--target",
        agent.target,
        "--terminal",
        agent.terminal,
    ]
    for flag, variable in (
        ("--identity-file", "HIVE_HERDR_IDENTITY_FILE"),
        ("--known-hosts-file", "HIVE_HERDR_KNOWN_HOSTS_FILE"),
    ):
        if value := os.environ.get(variable):
            command.extend([flag, value])
    return command


class Projection:
    def __init__(self, hive: str, cli: CLI) -> None:
        machine.check_entry_label(hive)
        self.hive, self.cli = hive, cli

    def _ask(self, args: list[str], field: str) -> Any:
        reply = self.cli(args)
        if field not in reply:
            raise HiveError(f"herdr {' '.join(args[:2])}: the answer holds no {field}")
        return reply[field]

    def _workspace(self) -> tuple[str, dict[str, Any] | None]:
        for workspace in self._ask(["workspace", "list"], "workspaces"):
            if workspace["label"] == self.hive:
                return workspace["workspace_id"], None
        created = self._ask(["workspace", "create", "--label", self.hive, "--no-focus"], "root_pane")
        return created["workspace_id"], created

    def _report(self, pane: str, agent: Agent) -> None:
        state = "blocked" if agent.state == "waiting" else agent.state
        if state not in {"working", "idle", "blocked", "unknown"}:
            state = "idle" if state == "done" else "unknown"
        self.cli(["pane", "report-agent", pane, "--source", SOURCE, "--agent", agent.kind, "--state", state])
        self.cli(
            [
                "pane",
                "report-metadata",
                pane,
                "--source",
                SOURCE,
                "--agent",
                agent.kind,
                "--applies-to-source",
                SOURCE,
                "--title",
                agent.name,
                "--state-label",
                f"blocked={'waiting' if agent.state == 'waiting' else 'blocked'}",
                "--token",
                f"hive_agent={agent.key}",
                "--token",
                f"hive_route={agent.route}",
            ]
        )

    def sync(self, agents: Iterable[Agent], held: set[str] | None = None) -> None:
        desired = {agent.key: agent for agent in agents}
        held = held or set()
        workspace, _ = self._workspace()
        panes = self._ask(["pane", "list", "--workspace", workspace], "panes")
        owned: dict[str, dict[str, Any]] = {}
        stale: list[str] = []
        spares: list[dict[str, Any]] = []
        for pane in panes:
            tokens = pane.get("tokens", {})
            key = tokens.get("hive_agent")
            if key is None and not tokens and not pane.get("agent"):
                spares.append(pane)
                continue
            if key is None:
                stale.append(pane["pane_id"])
                continue
            wanted = desired.get(key)
            if (
                key in owned
                or (wanted is None and key not in held)
                or (wanted is not None and tokens.get("hive_route") != wanted.route)
            ):
                stale.append(pane["pane_id"])
            else:
                owned[key] = pane
        for key, agent in desired.items():
            pane = owned.get(key)
            if pane is None:
                if spares:
                    pane = spares.pop(0)
                else:
                    tab = ["tab", "create", "--workspace", workspace, "--label", agent.name, "--no-focus"]
                    pane = self._ask(tab, "root_pane")
                self.cli(["pane", "run", pane["pane_id"], f"exec {shlex.join(viewer(agent))}"])
            self._report(pane["pane_id"], agent)
        stale.extend(pane["pane_id"] for pane in spares if desired or owned)
        for pane_id in stale:
            self.cli(["pane", "close", pane_id])
        for key in held - desired.keys():
            if pane := owned.get(key):
                self.cli(
                    [
                        "pane",
                        "report-agent",
                        pane["pane_id"],
                        "--source",
                        SOURCE,
                        "--agent",
                        pane.get("agent") or "unknown",
                        "--state",
                        "unknown",
                        "--message",
                        "pod unavailable",
                    ]
                )
