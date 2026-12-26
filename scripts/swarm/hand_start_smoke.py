"""A front door master whose start was cut, played live: master up on a throwaway swarm with a real Codex session, that
command killed once the session runs, then the record made whole by the hive that runs it, its slave and its hive on the
page.

It runs on the throwaway computer of ``seat_words_smoke``, with its own home, herdr server, store, ledger server and hive
daemon, so no live swarm, pane or setting is touched. Of the settings here it gets only what a program needs to run and
the Codex quota tokens its sessions run on: no mail, brain or secret store, so its slave reaches nobody. Its master runs
on Codex, because a Claude front door master takes a stored claude ai login, which a throwaway computer must not share
with a live master; the Claude case is therefore not seen here. A stage that does not come in its rounds makes the run
red.
"""

import argparse
import json
import os
import signal
import sys
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Protocol, cast

from scripts.swarm import seat_words_smoke as smoke
from scripts.swarm.seat_words_smoke import Red, Rig, wait
from scripts.swarm.store import MASTER, SLAVE

HIVE = "root"
SLUG = "proof-5ea700-cut-1"
MODULE = "scripts.swarm.hand_start_smoke"
RECORDED = ("state", "harness", "model", "effort", "hive", "pane_id", "execution_id")
FIELDS = ("name", "seat", *RECORDED, "started_at", "launched_at")
GONE = ("finished", "ended")
HIVE_ROUNDS, TICKS = 1, 2
GIVEN = (
    *("PATH", "HOME", "USER", "LOGNAME", "LANG", "TERM", "TZ", "TMPDIR", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY"),
    *("SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS"),
)
GIVEN_KINDS = ("LC_", "AH_CX_TOKEN_")
ONE_SHOT = frozenset({"exec", "login", "app-server", "mcp-server"})
LOCK_S, STEP_S = 420, 2
RED_SHOWN = 1500


def look(store: Any, slug: str) -> dict[str, Any]:
    """What the store and the page hold of the swarm now: whether a launch holds the master lock, when the hive last
    reported, the live masters and slaves, and the seats the page counts under each hive."""
    from scripts.hive import registry, reports
    from scripts.swarm import master_lock
    from scripts.swarm_ledger.api import monitor

    read: Callable[[Any], list[dict[str, Any]]] = registry.hives
    hives, now_ms = read(store.redis), int(time.time() * 1000)
    live = [hive for hive in hives if registry.live(hive, now_ms)]
    raw: str | None = store.redis.get(reports.key(HIVE))
    agents: list[Any] = [agent for agent in store.agents(slug) if agent.state not in GONE]
    return {
        "locked": bool(store.redis.get(master_lock.key(store, slug))),
        "round": json.loads(raw)["observed_at"] if raw else 0,
        "page": {hive: sum(counts.values()) for hive, _, counts in monitor.seats(store, hives, live)},
        **{
            lane: [{key: getattr(agent, key) for key in FIELDS} for agent in agents if agent.lane == lane]
            for lane in (MASTER, SLAVE)
        },
    }


class Swarm(ABC):
    """The throwaway swarm of one run: how its master is started and cut, and what it shows."""

    @abstractmethod
    def cut(self) -> None:
        """Start the front door master and end only the command that starts it, once the session runs."""

    @abstractmethod
    def seen(self) -> dict[str, Any]:
        """What ``look`` reads now."""

    @abstractmethod
    def ticks(self) -> int:
        """How many ticks of the swarm ended since the cut."""


class Live(Swarm):
    """The swarm on the throwaway computer."""

    slug, module = SLUG, MODULE

    def __init__(self, rig: Rig) -> None:
        self.rig = rig
        self.ticked = rig.folder / "ticks"
        rig.environ["SWARM_HIVE_ID"] = HIVE

    def ground(self) -> None:
        """Start the store, the ledger server and the hive daemon, and found the swarm."""
        rig = self.rig
        smoke.serve_store(rig)
        rig.cli("ledger", "serve", "--ensure")
        rig.run(sys.executable, "-c", smoke.FOUND, self.slug, str(rig.folder / "project"))
        self.hooks(Path(rig.environ["HOME"]) / ".codex")
        rig.cli("swarm", self.slug, "set", "master-agent=codex", "master-effort=medium", "slave-effort=medium")
        rig.serve("hive", sys.executable, "-m", MODULE, "hive")
        wait("a round of the hive daemon", smoke.START_S, lambda: self.seen()["round"], every=STEP_S)

    @staticmethod
    def hooks(home: Path) -> None:
        """Give the Codex home of this computer the hooks of this code, which a profile render links and trusts."""
        from scripts.targets import codex_target

        home.mkdir(parents=True)
        wrapper = home / codex_target.wrapper_name()
        wrapper.write_text(codex_target.wrapper_text({}, sys.executable))
        wrapper.chmod(0o755)
        entry = [{"hooks": [{"type": "command", "command": codex_target.hook_command(wrapper)}]}]
        (home / "hooks.json").write_text(json.dumps({"hooks": dict.fromkeys(codex_target.CODEX_HOOK_EVENTS, entry)}))

    def cut(self) -> None:
        program = str(self.rig.folder / "bin" / "agentihooks")
        self.rig.serve("master-up", program, "swarm", self.slug, "master", "up", "--new")
        command = self.rig.started[-1]

        def session() -> bool:
            if command.poll() is not None:
                raise Red("master up ended before its session could be cut from it")
            return self._session()

        wait("the session of the new master", smoke.SEAT_S, session, every=0.1)
        os.kill(command.pid, signal.SIGKILL)
        command.wait()
        self.tick()

    def tick(self) -> None:
        """Start the ticks of the swarm, one after each pause, each noted when it ends."""
        program = str(self.rig.folder / "bin" / "agentihooks")
        ticking = f"while sleep {smoke.TICK_S}; do {program} swarm {self.slug} tick; echo done >> {self.ticked}; done"
        self.rig.serve("tick", "bash", "-c", ticking)

    def _session(self) -> bool:
        """Whether a Codex session of this computer's master runs, the one shot calls of the account router left out."""
        from hooks.proc import processes
        from scripts.terminate_agent import agent_environ

        for process in processes().values():
            named = {process.comm, *(Path(value).name for value in process.argv[:1])}
            if "codex" not in named or ONE_SHOT & set(process.argv):
                continue
            home, name = agent_environ(process.pid, ("HOME", "AGENTIHOOKS_AGENT_NAME"))
            if home == self.rig.environ["HOME"] and name.startswith(f"{MASTER}@"):
                return True
        return False

    def seen(self) -> dict[str, Any]:
        printed = self.rig.run(sys.executable, "-m", self.module, "look", self.slug)
        return cast("dict[str, Any]", json.loads(printed.splitlines()[-1]))

    def ticks(self) -> int:
        return len(self.ticked.read_text().splitlines()) if self.ticked.exists() else 0


class Play:
    """One run through the stages, with the second each stage came at."""

    def __init__(self, swarm: Swarm, say: Callable[[str], None]) -> None:
        self.swarm, self.say = swarm, say
        self.began, self.stage, self.times = time.time(), "start cut", dict[str, int]()
        self.last: dict[str, Any] = {}

    def came(self, stage: str, coming: str) -> None:
        """Note that the stage came and which one comes next."""
        self.times[stage] = round(time.time() - self.began)
        self.stage = coming
        self.say(f"{self.times[stage]:5} s {stage}")

    def see(self) -> dict[str, Any]:
        """What the swarm shows now, kept for the record of the run."""
        self.last = self.swarm.seen()
        return self.last

    def master(self) -> dict[str, Any]:
        """The record of the one live master; Red when there is none or a second."""
        masters: list[dict[str, Any]] = self.last[MASTER]
        if len(masters) != 1:
            raise Red(f"the swarm holds {len(masters)} live masters")
        return masters[0]

    def completed(self) -> bool:
        """Whether the record of the live master is whole now."""
        self.see()
        return whole(self.master())

    def unlocked(self) -> bool:
        """Whether the lock of the cut launch ended; Red when the record was written while it stood."""
        locked = self.see()["locked"]
        if locked and whole(self.master()):
            raise Red("the record was written while the launch still held its lock")
        return not locked

    def rounds(self, what: str, allowed: int, count: Callable[[], int], found: Callable[[], bool]) -> None:
        """Wait until ``found``; Red once ``allowed`` whole rounds ended without it, or when the rounds stop. The round
        that was running when the wait began does not count, and each count is read before the look it judges."""
        first, ended = count(), set[int]()

        def judged() -> bool:
            ended.update({count()} - {first})
            if found():
                return True
            if len(ended) > allowed:
                raise Red(f"not within {allowed} whole rounds: {what}")
            return False

        wait(what, LOCK_S, judged, every=STEP_S)

    def run(self) -> None:
        """Every stage in order; Red at the first that does not come."""
        self.swarm.cut()
        self.see()
        cut = self.master()
        if cut["launched_at"] or cut["execution_id"] or cut["harness"]:
            raise Red("the launch finished the record before it was cut, so this run proves nothing")
        self.came("start cut", "lock of the cut launch ended")
        wait("the end of the cut launch's lock", LOCK_S, self.unlocked, every=STEP_S)
        self.came("lock of the cut launch ended", "record whole")
        self.rounds("a whole record", HIVE_ROUNDS, lambda: self.last["round"], self.completed)
        master = self.master()
        if master["name"] != cut["name"] or master["launched_at"] != cut["started_at"]:
            raise Red("another launch wrote the record, not the hive that runs the cut session")
        self.came("record whole", "slave seated")
        self.rounds("a slave of the master", TICKS, self.swarm.ticks, lambda: bool(self.see()[SLAVE]))
        self.came("slave seated", "still whole two rounds later")
        ticks, hive = self.swarm.ticks(), self.last["round"]
        wait(
            "two more ticks and a later hive round",
            LOCK_S,
            lambda: self.swarm.ticks() >= ticks + TICKS and self.see()["round"] > hive,
            every=STEP_S,
        )
        self.stays(master)
        self.came("still whole two rounds later", "")

    def stays(self, master: dict[str, Any]) -> None:
        """Red when the master or its slave left, a value of the record changed or the page counts another hive."""
        found, slaves = self.master(), self.last[SLAVE]
        if {key: found[key] for key in ("name", *RECORDED)} != {key: master[key] for key in ("name", *RECORDED)}:
            raise Red("the record did not stay whole")
        if len(slaves) != 1 or not slaves[0]["pane_id"] or slaves[0]["seat"] != f"{SLAVE}@{SLUG}":
            raise Red("the master has no slave in its own seat")
        if set(self.last["page"]) != {HIVE} or self.last["page"][HIVE] < len((found, *slaves)):
            raise Red(f"the page does not count master and slave under {HIVE} alone")


def whole(record: Mapping[str, Any]) -> bool:
    """Whether the record of a master holds everything a seat needs, on the hive of this computer."""
    return record["state"] == "working" and record["hive"] == HIVE and all(record[key] for key in RECORDED)


class Run(Protocol):
    """One run through its stages: the stage it stands at, the second each stage came at and the last thing it saw."""

    stage: str
    times: dict[str, int]
    last: dict[str, Any]

    def run(self) -> None:
        """Every stage in order; Red at the first that does not come."""


def staged(
    rig: Rig,
    say: Callable[[str], None],
    live: type[Live] = Live,
    stages: Callable[[Any, Callable[[str], None]], Run] = Play,
) -> Run:
    """The run of the stages on the grounded swarm of the computer; the cut run when nothing else is named."""
    swarm = live(rig)
    swarm.ground()
    return stages(swarm, say)


def play(
    base: Mapping[str, str], say: Callable[[str], None], stages: Callable[[Rig, Callable[[str], None]], Run] = staged
) -> dict[str, Any]:
    """The record of one live run of the stages on a throwaway computer: whether it passed, the second each stage came
    at, the last thing it saw, and for a red one the stage that did not come and why."""
    from hooks.secrets import redact

    record: dict[str, Any] = {"passed": False, "stage": "throwaway computer", "times": {}, "at": int(time.time())}
    given = {key: value for key, value in base.items() if key in GIVEN or key.startswith(GIVEN_KINDS)}
    try:
        with smoke.computer("cut", given) as rig:
            try:
                run = stages(rig, say)
                try:
                    run.run()
                    record["passed"] = True
                finally:
                    record |= {"stage": run.stage, "times": run.times, "seen": run.last}
            except smoke.BROKEN:
                record["logs"] = logs(rig.folder)
                raise
    except smoke.BROKEN as error:
        record["why"] = str(redact(str(error), mode="strict"))[:900]
        say(f"red at {record['stage']}: {record['why'][:300]}")
    return record


def logs(folder: Path) -> dict[str, str]:
    """The end of every log of the computer, without the secrets it may show."""
    from hooks.secrets import redact

    return {
        log.name: str(redact(log.read_text(errors="replace"), mode="strict"))[-RED_SHOWN:]
        for log in sorted(folder.glob("*.log"))
    }


def main(argv: list[str]) -> int:
    """python -m scripts.swarm.hand_start_smoke: play the live run and print its record; 1 when it is red. The two
    other words are what the run starts on its own computer: the hive daemon, and one look at the swarm."""
    parser = argparse.ArgumentParser(prog=f"python -m {MODULE}")
    parser.add_argument("what", nargs="?", choices=("play", "hive", "look"), default="play")
    parser.add_argument("slug", nargs="?", default=SLUG)
    args = parser.parse_args(argv)
    if args.what == "hive":
        from scripts.hive import daemon
        from scripts.swarm.store import redis_client

        daemon.run(lambda: daemon.clients(redis_client()))
        return 0
    if args.what == "look":
        from scripts.swarm.store import connect

        print(json.dumps(look(connect(), args.slug)))
        return 0
    record = play(os.environ, lambda text: print(text, file=sys.stderr, flush=True))
    print(json.dumps(record, indent=1))
    return 0 if record["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
