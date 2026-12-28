"""The swarm's own starters in the play of the power cut.

A hub, a hive endpoint, a controller and a worker's join run as the real commands on the played servers, and beside
them a hive that runs agents on real tasks. They end with the servers at the cut, each with every process it
started, and start again with them under a supervisor that waits after each exit as a kubelet does, ten seconds
doubling up to five minutes. A starter that gives up before the records are back is so seen by its exit, and felt in
the seconds until it is at work again. The hive is at work once every task has an agent launched since its start.

The hub of the play keeps a local ledger. Such a hub needs no record to start and serves while the gate is still
held, so its early seconds are no hole of the wait. The hosted hub, which waits for the records at its credential
step, needs a database and is not played here.

`python -m tests.chaos.starters URL INVITE` mints the member the worker of the play joins as, on the records the
home of its environment names, and writes the worker's invite for the hive endpoint at URL.
"""

import asyncio
import json
import os
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tests.chaos.journal import now_ms as journal_now_ms
from tests.inbox import records_process

RESTART_S = (10.0, 20.0, 40.0, 80.0, 160.0, 300.0)
GRACE_S, WORKS_S, LOOKS_S, MINTS_S = "5", 90.0, 0.2, 60
PASSED, TAIL = '"outcome": "ok"', 2000
COMMAND = [sys.executable, "-m", "scripts.entry"]


@dataclass
class Starter:
    """One command of the swarm in the environment of its own home. `works` says whether it is at work; one that
    `ends` is done once it ended with zero, as a worker's join is."""

    name: str
    argv: list[str]
    env: dict[str, str]
    log: Path
    works: Callable[["Starter"], bool]
    ends: bool = False
    process: subprocess.Popen[bytes] | None = None
    since: int = 0
    exits: int = 0
    again_at: float | None = None

    def start(self) -> None:
        self.since = self.log.stat().st_size if self.log.exists() else 0
        with self.log.open("ab") as out:
            self.process = subprocess.Popen(
                self.argv, env=self.env, stdout=out, stderr=subprocess.STDOUT, start_new_session=True
            )

    def code(self) -> int | None:
        return None if self.process is None else self.process.poll()

    def said(self) -> str:
        """What the starter wrote since its last start."""
        if not self.log.exists():
            return ""
        with self.log.open("rb") as log:
            log.seek(self.since)
            return log.read().decode(errors="replace")

    def end(self) -> None:
        """End the starter and every process it started as a power cut does, without a word to any of them."""
        if self.process is None:
            return
        with suppress(ProcessLookupError):
            os.killpg(self.process.pid, signal.SIGKILL)
        self.process.wait(30)


def listens(port: int) -> bool:
    with suppress(OSError), socket.create_connection(("127.0.0.1", port), timeout=0.2):
        return True
    return False


class Starters:
    """The four starters of one play and the supervisor that starts each again after it ended."""

    def __init__(self, folder: Path, url: str, port: int) -> None:
        self.folder, self.url, self.port = folder, url, port
        self.serving = folder / "hub" / "serving"
        self.invite = folder / "worker" / "hive.env"
        self.ledger_dir = folder / "ledger"
        self.tasks_swarm, self.tasks_hive = "chaos-tasks", "chaos-hive"
        self.tasks_repo = folder / "tasks-repo"
        self.tasks_journal = folder / "tasks.jsonl"
        self.task_ids: list[str] = []
        self._tasks_since_ms = 0
        self.tasks = self.one(
            "tasks",
            ["run", "--url", url, "--swarm", self.tasks_swarm, "--hive", self.tasks_hive],
            lambda _: self._tasks_at_work(),
            {"LEDGER_DIR": str(self.ledger_dir)},
            command=[sys.executable, "-m", "tests.chaos.tasks"],
        )
        self.tasks.argv += ["--journal", str(self.tasks_journal)]
        self.all = [
            self.one("hub", ["hub", "run"], lambda _: self.serving.exists(), self.hub()),
            self.one(
                "endpoint",
                ["hive", "serve", "--port", str(port)],
                lambda _: listens(port),
                {"SWARM_HIVE_ID": self.tasks_hive},
            ),
            self.one("controller", ["controller", "run"], lambda one: PASSED in one.said(), {"SWARM_HIVE_ID": "play"}),
            self.tasks,
        ]
        self.worker = Starter(
            "worker",
            [*COMMAND, "hive", "join", "--wait", str(self.invite)],
            {**os.environ, "AGENTIHOOKS_HOME": str(self.invite.parent), "HOME": str(self.invite.parent)},
            folder / "worker.log",
            lambda one: one.code() == 0,
            ends=True,
        )
        self.began = 0.0
        self.watching: asyncio.Task[None] | None = None
        self.exits, self.at_work = list[dict[str, Any]](), dict[str, float]()
        self.before: list[dict[str, Any]] | None = None

    def hub(self) -> dict[str, str]:
        return {
            "AGENTIHOOKS_BUS": "nats",
            "AGENTIHOOKS_BUS_URL": self.url,
            "HOSTNAME": "hub-a",
            "AGENTIHOOKS_HUB_SERVING_FILE": str(self.serving),
            "LEDGER_DIR": str(self.ledger_dir),
        }

    def one(
        self,
        name: str,
        argv: list[str],
        works: Callable[[Starter], bool],
        more: dict[str, str],
        command: list[str] | None = None,
    ) -> Starter:
        home = self.folder / name
        home.mkdir(parents=True, exist_ok=True)
        env = {
            **os.environ,
            **records_process.child_environ(home, self.url),
            "HOME": str(home),
            "AGENTIHOOKS_DEPLOYMENT": "local",
            "AGENTIHOOKS_CONTROLLER_REDIS_GRACE_S": GRACE_S,
            "AGENTIHOOKS_SERENA": "false",
            **more,
        }
        return Starter(name, [*(command or COMMAND), *argv], env, self.folder / f"{name}.log", works)

    def _tasks_at_work(self) -> bool:
        """Whether every task has an agent the hive launched since it was last started and that still runs."""
        from tests.chaos import tasks

        found = tasks.history(self.tasks_journal, self.task_ids, self._tasks_since_ms)
        return bool(found) and all(
            one["successors_after_the_cut"] and one["working_at_the_end"] for one in found.values()
        )

    def provision_tasks(self) -> list[str]:
        """Creates the chaos swarm and its local ledger with ready tasks for the tasks starter to take; their ids,
        kept on ``self.task_ids`` for the play's report."""
        from tests.chaos import tasks

        env = {**os.environ, "LEDGER_DIR": str(self.ledger_dir)}
        made = subprocess.run(
            [
                sys.executable,
                "-m",
                "tests.chaos.tasks",
                "provision",
                "--url",
                self.url,
                "--swarm",
                self.tasks_swarm,
                "--repo",
                str(self.tasks_repo),
                "--count",
                str(tasks.TASK_COUNT),
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=tasks.PROVISION_S,
            check=False,
        )
        if made.returncode:
            raise RuntimeError(f"the chaos tasks were not provisioned: {made.stderr[-TAIL:]}")
        self.task_ids = json.loads(made.stdout)
        self.tasks.argv += ["--fresh", self.task_ids[0]]
        return self.task_ids

    async def work(self) -> None:
        """Start every starter on the open records and return once each is at work: the chaos swarm and its ledger
        are provisioned first, so the tasks starter has ready tasks to take; the worker's member is minted once the
        hive endpoint answers, and its join is the last to start."""
        self.provision_tasks()
        self.start(self.all)
        if not await self.working(WORKS_S):
            raise RuntimeError(f"the starters did not all work before the cut: {self.short()}")
        self.invite.parent.mkdir(parents=True, exist_ok=True)
        endpoint = self.all[1]
        minted = subprocess.run(
            [sys.executable, "-m", "tests.chaos.starters", f"http://127.0.0.1:{self.port}", str(self.invite)],
            env=endpoint.env,
            capture_output=True,
            text=True,
            timeout=MINTS_S,
            check=False,
        )
        if minted.returncode:
            raise RuntimeError(f"the worker's member was not minted: {minted.stderr[-TAIL:]}")
        self.all.append(self.worker)
        self.worker.start()
        if not await self.working(WORKS_S):
            raise RuntimeError(f"the worker did not join before the cut: {self.short()}")

    def start(self, starters: list[Starter] | None = None) -> None:
        """Start the starters, all of them again after a cut, and watch them from now on."""
        self.began, self.exits, self.at_work = time.monotonic(), [], {}
        self.serving.unlink(missing_ok=True)
        self._tasks_since_ms = journal_now_ms()
        for one in starters or self.all:
            one.exits, one.again_at = 0, None
            one.start()
        self.watching = self.watching or asyncio.get_running_loop().create_task(self.watch())

    def cut(self) -> None:
        """End every starter at once and stop watching; the first time, keep the exits seen before this cut."""
        if self.before is None:
            self.before = list(self.exits)
        if self.watching is not None:
            self.watching.cancel()
            self.watching = None
        for one in self.all:
            one.end()

    def look(self) -> None:
        """One look of the supervisor: note who is at work, note every exit, and start a starter again once the pause
        after its exit is over."""
        now = time.monotonic()
        for one in self.all:
            if one.name not in self.at_work and one.works(one):
                self.at_work[one.name] = round(now - self.began, 1)
            code = one.code()
            if code is None or (one.ends and code == 0):
                continue
            if one.again_at is None:
                after = round(now - self.began, 1)
                self.exits.append({"starter": one.name, "after_s": after, "code": code, "said": one.said()[-TAIL:]})
                one.again_at = now + RESTART_S[min(one.exits, len(RESTART_S) - 1)]
                one.exits += 1
            elif now >= one.again_at:
                one.again_at = None
                one.start()

    async def watch(self) -> None:
        while True:
            self.look()
            await asyncio.sleep(LOOKS_S)

    async def working(self, within_s: float) -> bool:
        """Whether every starter is at work within the time."""
        stop = time.monotonic() + within_s
        while len(self.at_work) < len(self.all) and time.monotonic() < stop:
            await asyncio.sleep(LOOKS_S)
        return len(self.at_work) == len(self.all)

    def short(self) -> dict[str, str]:
        """The last words of every starter that is not at work."""
        return {one.name: one.said()[-TAIL:] for one in self.all if one.name not in self.at_work}

    async def back(self, within_s: float) -> dict[str, Any]:
        """What the play reports of the starters after the cut: every exit since the servers started again, the
        seconds after which each was at work, and the last words of each that is not."""
        await self.working(max(0.0, within_s - (time.monotonic() - self.began)))
        return {
            "exits": self.exits,
            "exits_before_the_cut": self.before or [],
            "at_work_after_s": dict(self.at_work),
            "not_at_work": self.short(),
        }


def main(argv: list[str]) -> int:
    from scripts.hive import auth, cli

    url, invite = argv
    member = auth.mint(cli.redis_client(), "worker")
    Path(invite).write_text(auth.env_text(url, {"id": member["id"], "ledger_credential": member["ledger_credential"]}))
    print(json.dumps({"member": member["id"]}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
