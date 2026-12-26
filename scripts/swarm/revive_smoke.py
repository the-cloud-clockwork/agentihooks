"""A dead front door master brought back by its slave, played live: master up on a throwaway swarm with real Codex
sessions, every process of the master killed once its slave sits and its own launch is over, then the tick has to wake
the slave with the one item that names the revive command, and the next master has to start before the two minutes
after which the tick revives the seat itself. Only a start before them proves the slave did it. A master that ends
inside its launch is a failed launch, which the tick starts again by itself.

It runs on the throwaway computer of ``hand_start_smoke`` with the same settings: its own home, herdr server, store,
ledger server and hive daemon, the Codex quota tokens and no mail, brain, secret store or claude ai login. So no live
swarm, pane or setting is touched, its masters run on Codex and the Claude case is not seen here. A stage that does not
come makes the run red.
"""

import argparse
import contextlib
import json
import os
import signal
import sys
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from functools import partial
from typing import Any, cast

from scripts.inbox.store import CLOSED
from scripts.swarm import hand_start_smoke as cut
from scripts.swarm import seat_words_smoke as smoke
from scripts.swarm.seat_words_smoke import Red, wait
from scripts.swarm.store import MASTER, SLAVE
from scripts.swarm_v2.slave_seats import REVIVE_GRACE_MS

SLUG = "proof-5ea700-revive-1"
MODULE = "scripts.swarm.revive_smoke"
TICK_DID_IT = "so the tick revived the seat itself"
SEATED_S, WOKEN_S, BACK_S, CLOSED_S = 600, 360, 240, 180


def look(store: Any, slug: str) -> dict[str, Any]:
    """What ``hand_start_smoke.look`` reads, with the masters whose launch is not over, the down record of the front
    door seat and the state of every wake item for that seat in the inbox of its slave seat."""
    from scripts.inbox.seats import seat_address
    from scripts.inbox.store import InboxStore
    from scripts.swarm_v2 import slave_seats

    front = seat_address(slug, MASTER)
    slave, wake = slave_seats.slave_seat_address(slug, front), slave_seats.WAKE_ITEM.format(master=front, slug=slug)
    items: list[Any] = [item for world in InboxStore(store.redis).worlds() for item in world.inbox(slave)]
    return {
        **cut.look(store, slug),
        "launching": launching(store, slug, int(time.time() * 1000)),
        "down": slave_seats.down_records(store, slug).get(front, {}),
        "wakes": {item.id: item.state for item in items if item.text == wake},
    }


def launching(store: Any, slug: str, now_ms: int) -> list[str]:
    """The masters whose launch is not over: the launch check waits, the start is pending or the start deadline has
    not passed. The tick takes the end of such a master as a failed launch and starts the next one itself."""
    from scripts.swarm import launch_check, master_start

    checks = cast("Mapping[str, Any]", launch_check.pending(store, slug))  # pyright: ignore[reportUnknownMemberType]
    pending = cast("Mapping[str, Any]", master_start.read(store, slug))  # pyright: ignore[reportUnknownMemberType]
    masters: list[Any] = [agent for agent in store.agents(slug) if agent.lane == MASTER]
    return [
        agent.name
        for agent in masters
        if agent.name in checks
        or agent.name == pending.get("name")
        or now_ms < max(agent.started_at, agent.launched_at) + master_start.deadline_ms(agent)
    ]


def sits(master: Mapping[str, Any]) -> bool:
    """Whether the record shows a master at work in a pane. A master that ``master up`` starts whole on this computer
    names no hive and no execution, so ``hand_start_smoke.whole`` is not asked of it."""
    return master["state"] == "working" and bool(master["pane_id"])


class Swarm(ABC):
    """The throwaway swarm of one run: how its master is started and ended, and what it shows."""

    @abstractmethod
    def up(self) -> None:
        """Start the front door master, whole, and then the ticks."""

    @abstractmethod
    def end(self, master: str) -> None:
        """End every process of that master on this computer, and nothing else."""

    @abstractmethod
    def seen(self) -> dict[str, Any]:
        """What ``look`` reads now."""


class Live(cut.Live, Swarm):
    """The swarm on the throwaway computer."""

    slug, module = SLUG, MODULE

    def up(self) -> None:
        self.rig.cli("swarm", self.slug, "master", "up", "--new", timeout=smoke.SEAT_S)
        self.tick()

    def end(self, master: str) -> None:
        for pid in self.running(master):
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)  # NOSONAR
        wait(f"the end of every process of {master}", smoke.START_S, lambda: not self.running(master))

    def running(self, master: str) -> list[int]:
        """The processes of this computer that run as that master."""
        from hooks.proc import processes
        from scripts.terminate_agent import agent_environ

        owner = (self.rig.environ["HOME"], master)
        return [pid for pid in sorted(processes()) if agent_environ(pid, ("HOME", "AGENTIHOOKS_AGENT_NAME")) == owner]


class Play:
    """One run through the stages, with the second each stage came at."""

    def __init__(self, swarm: Swarm, say: Callable[[str], None]) -> None:
        self.swarm, self.say = swarm, say
        self.began, self.stage, self.times = time.time(), "master and slave seated", dict[str, int]()
        self.last: dict[str, Any] = {}
        self.revived: dict[str, Any] = {}

    def came(self, stage: str, coming: str) -> None:
        """Note that the stage came and which one comes next."""
        self.times[stage] = round(time.time() - self.began)
        self.stage = coming
        self.say(f"{self.times[stage]:5} s {stage}")

    def see(self) -> dict[str, Any]:
        """What the swarm shows now with what the run found of the revive, kept for the record of the run."""
        self.last = {**self.swarm.seen(), "revived": self.revived}
        return self.last

    def seated(self) -> bool:
        """Whether one whole master whose launch is over and one slave with a pane stand now."""
        seen = self.see()
        masters, slaves = seen[MASTER], seen[SLAVE]
        return (
            len(masters) == 1
            and sits(masters[0])
            and not seen["launching"]
            and len(slaves) == 1
            and bool(slaves[0]["pane_id"])
        )

    def woken(self, dead: Mapping[str, Any]) -> dict[str, Any]:
        """The down record of the seat once its wake item is the one open wake item of the slave; Red on a second
        open one, and when another master came while no down record was seen."""
        seen = self.see()
        down: dict[str, Any] = seen["down"]
        waking = [item for item, state in seen["wakes"].items() if state not in CLOSED]
        if len(waking) > 1:
            raise Red(f"the slave holds {len(waking)} open wake items for one dead master")
        if down and waking == [down["item"]]:
            return down
        if any(master["name"] != dead["name"] for master in seen[MASTER]):
            raise Red("another master came and no down record was seen: the slave was never woken for it")
        return {}

    def back(self, dead: Mapping[str, Any], since_ms: int) -> dict[str, Any]:
        """The one other master of the seat once it is at work in a pane; Red as soon as its record shows a start
        before the wake, which no slave made, or at or after the two minutes that end the slave's turn."""
        masters: list[dict[str, Any]] = self.see()[MASTER]
        if len(masters) != 1 or masters[0]["name"] == dead["name"]:
            return {}
        found = masters[0]
        late = found["started_at"] - since_ms
        self.revived.update(dead=dead["name"], back=found["name"], harness=found["harness"], seconds=late // 1000)
        if late < 0:
            raise Red(
                f"the next master started {-late // 1000} s before the slave was woken, so the slave did not start it"
            )
        if late >= REVIVE_GRACE_MS:
            raise Red(f"the next master started {late // 1000} s after the slave was woken, {TICK_DID_IT}")
        return found if sits(found) else {}

    def closed(self, item: str) -> bool:
        """Whether the down record is gone and its wake item is done."""
        seen = self.see()
        return not seen["down"] and seen["wakes"].get(item) == "done"

    def holds(self, master: Mapping[str, Any], slave: Mapping[str, Any]) -> None:
        """Red when the seat holds another master, the woken slave left its seat or the page counts another hive."""
        masters, slaves, page = self.last[MASTER], self.last[SLAVE], self.last["page"]
        if [one["name"] for one in masters] != [master["name"]] or not sits(masters[0]):
            raise Red("the next master did not stay whole in the seat")
        if [(one["name"], one["seat"]) for one in slaves] != [(slave["name"], slave["seat"])] or not slaves[0][
            "pane_id"
        ]:
            raise Red("the slave that was woken is not the one in the seat")
        if set(page) != {cut.HIVE} or page[cut.HIVE] < len((*masters, *slaves)):
            raise Red(f"the page does not count master and slave under {cut.HIVE} alone")

    def run(self) -> None:
        """Every stage in order; Red at the first that does not come."""
        self.swarm.up()
        wait("a whole master past its launch and its slave with a pane", SEATED_S, self.seated, every=cut.STEP_S)
        dead, slave = self.last[MASTER][0], self.last[SLAVE][0]
        self.came("master and slave seated", "master ended")
        self.swarm.end(dead["name"])
        self.came("master ended", "slave woken")
        down = wait(
            "the down record and its wake item at the slave", WOKEN_S, lambda: self.woken(dead), every=cut.STEP_S
        )
        self.came("slave woken", "master back by its slave")
        found = wait("the next master, whole", BACK_S, lambda: self.back(dead, down["since_ms"]), every=cut.STEP_S)
        self.came("master back by its slave", "seat held and episode closed")
        wait(
            "the closed down record and the done wake item",
            CLOSED_S,
            lambda: self.closed(down["item"]),
            every=cut.STEP_S,
        )
        self.holds(found, slave)
        self.came("seat held and episode closed", "")


staged = partial(cut.staged, live=Live, stages=Play)


def main(argv: list[str]) -> int:
    """python -m scripts.swarm.revive_smoke: play the live run and print its record; 1 when it is red. The other word
    is the look at the swarm that the run takes on its own computer."""
    parser = argparse.ArgumentParser(prog=f"python -m {MODULE}")
    parser.add_argument("what", nargs="?", choices=("play", "look"), default="play")
    parser.add_argument("slug", nargs="?", default=SLUG)
    args = parser.parse_args(argv)
    if args.what == "look":
        from scripts.swarm.store import connect

        print(json.dumps(look(connect(), args.slug)))
        return 0
    record = cut.play(os.environ, lambda text: print(text, file=sys.stderr, flush=True), staged)
    print(json.dumps(record, indent=1))
    return 0 if record["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
