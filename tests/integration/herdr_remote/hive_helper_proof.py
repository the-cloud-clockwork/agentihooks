from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from scripts.hive.auth import HiveError
from scripts.swarm_v2.herdr import hive_session
from scripts.swarm_v2.herdr.hive_view import Agent, Projection

HIVE = "hive-p7q9"
WAIT_S = 30


def until(what: str, holds: Callable[[], Any]) -> Any:
    last: object = None
    deadline = time.monotonic() + WAIT_S
    while time.monotonic() < deadline:
        try:
            if value := holds():
                return value
        except HiveError as failed:
            last = failed
        time.sleep(0.5)
    raise SystemExit(f"{what} did not hold within {WAIT_S} seconds: {last}")


def main(target: str) -> None:
    runtime = hive_session.Runtime("hive-helper-proof", dict(os.environ))
    typed: list[list[str]] = []

    def worker(*args: str) -> dict[str, Any]:
        done = subprocess.run(
            [*hive_session.ssh(target), "herdr", *args], capture_output=True, text=True, timeout=30, check=True
        )
        return json.loads(done.stdout)["result"] if done.stdout.strip() else {}

    def cli(args: list[str]) -> dict[str, Any]:
        if args[:2] == ["pane", "run"]:
            typed.append(args)
        return runtime.cli(args)

    def viewers() -> dict[str, dict[str, Any]]:
        panes = runtime.cli(["pane", "list"])["panes"]
        return {pane["tokens"]["hive_agent"]: pane for pane in panes if pane.get("tokens", {}).get("hive_agent")}

    source = worker("workspace", "create", "--label", "source", "--no-focus")["root_pane"]
    worker("pane", "report-agent", source["pane_id"], "--source", "proof", "--agent", "codex", "--state", "working")
    agent = Agent("first", "first", "pod-a", target, source["terminal_id"], "codex", "working")
    try:
        runtime.ensure()
        until("the helper session", lambda: "workspaces" in runtime.cli(["workspace", "list"]))
        projection = Projection(HIVE, cli)
        projection.sync([agent])
        shown = viewers()["first"]
        assert shown["agent"] == "codex" and shown["tokens"]["hive_route"] == agent.route, shown
        time.sleep(2 * hive_session.INTERVAL_S)
        projection.sync([replace(agent, state="waiting")])
        projection.sync([agent])
        assert viewers()["first"]["pane_id"] == shown["pane_id"]
        assert len(typed) == 1, f"the viewer line was typed {len(typed)} times"
        listed = {pane["pane_id"]: pane for pane in runtime.panes(target)}
        assert listed[source["pane_id"]]["terminal_id"] == source["terminal_id"], "the worker pane changed"
        worker("pane", "close", source["pane_id"])
        until("the end of a viewer without its terminal", lambda: not viewers())
        projection.sync([])
        assert not viewers()
    finally:
        runtime.close()
    print("one pass marks the pane, the next types nothing, a viewer without its terminal ends: passed")


if __name__ == "__main__":
    main(sys.argv[1])
