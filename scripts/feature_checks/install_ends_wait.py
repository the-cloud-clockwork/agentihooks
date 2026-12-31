"""Live check that the installed hourly sweep writes its measured receipt on the task that waits for an installed commit
and ends that wait alone. The checkout, the store, the tasks and the install step are stand ins, and no notice is
sent."""

import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import Mock, patch

SLUG = "probe"
REPO = "https://github.com/example/project"
ABSENT = "f" * 40
TITLE = "Hourly install completion\n"
UNMEASURED = {"init.seconds", "swarm_terminal.seconds", "rules_refresh.seconds"}


def ended() -> bool:
    """Whether the sweep records its times and revision on the task waiting for the installed commit, names the parts it
    did not measure, and leaves the task waiting for another commit as it was."""
    from hooks import config
    from hooks.lifecycle import reinstall
    from scripts.inbox.store import InboxStore, now_ms
    from scripts.swarm import fresh_proof, idle, naming, waits
    from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

    store: Any = RedisStore(fresh_proof.memory_client())
    met, unmet = (naming.build("engineer", "999999", number) for number in (1, 2))
    tasks: dict[str, dict[str, Any]] = {
        name: {"id": name, "state": "claimed", "claimed_by": name, "claim_generation": 1} for name in (met, unmet)
    }

    def read(_slug: str, task: str) -> dict[str, Any]:
        return tasks[task]

    def write(_slug: str, task: str, fields: dict[str, Any], **_guards: Any) -> dict[str, Any]:
        tasks[task].update(fields)
        return tasks[task]

    def held(name: str) -> bool:
        return idle.wait(store.redis, SLUG, name) is not None

    def end() -> None:
        waits.end_pass(store, SLUG, tasks, InboxStore(store.redis), Mock(), now_ms(), Mock())

    ledger = Mock(**cast(Any, {"task.side_effect": read, "update_task.side_effect": write}))
    with TemporaryDirectory() as folder:
        checkout = Path(folder, "checkout")
        commit = _checkout(checkout)
        store.create(SwarmConfig(SLUG, REPO, 2, 0))
        for name, target in ((met, commit), (unmet, ABSENT)):
            at = now_ms()
            store.put_agent(SLUG, AgentRecord(name, "eng", name))
            wait = waits.on("install", f"{REPO}/commit/{target}", task=name)
            waits.declare_wait(store.redis, SLUG, name, at + 3_600_000, "", at, on=wait)
        end()
        waiting = held(met) and held(unmet)
        with (
            patch.object(config, "AGENTIHOOKS_HOME", Path(folder, "home")),
            patch("scripts.swarm.store.connect", return_value=store),
            patch("scripts.swarm.ledger_client.LedgerClient", return_value=ledger),
            patch.object(reinstall, "decide", return_value=reinstall.Decision.UP_TO_DATE),
            patch.object(reinstall, "refresh_packages", return_value=None),
            patch.object(reinstall, "reinstall_once", return_value=True),
            patch.object(reinstall, "send_notice", return_value=True),
        ):
            reinstall.run_sweep(sys.executable, checkout, [checkout], "")
        end()
        written = tasks[met].get("proof", {}).get("output", "")
        receipt: dict[str, Any] = json.loads(written.removeprefix(TITLE)) if written.startswith(TITLE) else {}
        return (
            waiting
            and not held(met)
            and held(unmet)
            and "proof" not in tasks[unmet]
            and receipt.get("revisions") == {str(checkout): commit}
            and receipt["started_at"] <= receipt["ended_at"]
            and receipt["steps_seconds"].keys() >= {"repositories", "packages", "install_and_rules"}
            and set(receipt["missing"]) >= UNMEASURED
        )


def _checkout(folder: Path) -> str:
    """The one commit of a new clean checkout of the made up repository."""

    def git(*words: str) -> str:
        identity = ("-c", "user.name=probe", "-c", "user.email=probe@localhost", "-c", "commit.gpgsign=false")
        command = ["git", *identity, "-c", f"core.hooksPath={folder.parent}", "-C", str(folder), *words]
        done = subprocess.run(command, check=True, capture_output=True, text=True, timeout=30, env=environ)
        return done.stdout.strip()

    environ = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    folder.mkdir()
    (folder / "file.txt").write_text("dev\n")
    git("init", "-q")
    git("remote", "add", "origin", REPO)
    git("add", "-A")
    git("commit", "-q", "-m", "probe")
    return git("rev-parse", "HEAD")
