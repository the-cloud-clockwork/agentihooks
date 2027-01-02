"""The front door drill: a scratch swarm on two played hives loses its home hive and gets it back, once with master two
alive and once with the front door as the only master, and the failover grader reads and grades each outage.

The home hive reaches the store through a relay of its own. The outage cuts the relay and nothing else, so its sessions
run on and what its own machine lets them do is kept on its disk."""

import argparse
import json
import os
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any, cast

HOME, AWAY, CENTER = "root", "spare", "controller"
SLUGS = {"stand-in": "proof-5ea700-stand-1", "failover": "proof-5ea700-lone-1"}
ADDRESS = "front-door-drill@nobody.invalid"
GRACE_S, READ_S, TICK_S, STAGE_S, TAKEN_S = 150, 3, 10, 420, 90
STOPS = ("may act", "replaced", "ended", "left")
KINDS = ("launched", "sent", *STOPS)
ROOT = Path(__file__).resolve().parents[3]


class Red(Exception):
    """A stage of the drill that did not come."""


class Relay:
    """The only road from the home hive to the store."""

    def __init__(self, target: int) -> None:
        self.target, self.open = target, True
        self.pipes: set[socket.socket] = set()
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port = int(self.server.getsockname()[1])
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        while True:
            near, _ = self.server.accept()
            if not self.open:
                near.close()
                continue
            try:
                far = socket.create_connection(("127.0.0.1", self.target))
            except OSError:
                near.close()
                continue
            self.pipes |= {near, far}
            for one, other in ((near, far), (far, near)):
                threading.Thread(target=self._pump, args=(one, other), daemon=True).start()

    def _pump(self, one: socket.socket, other: socket.socket) -> None:
        with suppress(OSError):
            while data := one.recv(65536):
                other.sendall(data)
        self._close(one, other)

    def _close(self, *pipes: socket.socket) -> None:
        for pipe in pipes:
            with suppress(OSError):
                pipe.shutdown(socket.SHUT_RDWR)
            pipe.close()
            self.pipes.discard(pipe)

    def cut(self) -> None:
        self.open = False
        self._close(*list(self.pipes))

    def mend(self) -> None:
        self.open = True


class Drill:
    """One outage of one scratch swarm on a store, a ledger and two hives of its own."""

    def __init__(self, state: str, folder: Path, short: bool = False) -> None:
        self.state, self.slug, self.folder, self.short = state, SLUGS[state], folder / state, short
        self.started: list[subprocess.Popen[bytes]] = []
        self.record = self.folder / "record.json"
        self.repo = self.folder / f"front-door-drill-{state}"
        self.said: list[str] = []

    def say(self, text: str) -> None:
        self.said.append(f"{time.strftime('%H:%M:%S', time.gmtime())} {self.state}: {text}")
        print(self.said[-1], flush=True)

    def environ(self, machine: str, port: int) -> dict[str, str]:
        home = self.folder / machine
        (home / ".agentihooks").mkdir(parents=True, exist_ok=True)
        kept = {key: os.environ[key] for key in ("LANG", "TZ") if key in os.environ}
        return {
            **kept,
            "PATH": f"{os.environ['PATH']}:{self.folder / 'tools'}",
            "HOME": str(home),
            "AGENTIHOOKS_HOME": str(home / ".agentihooks"),
            "GH_CONFIG_DIR": str(home / "gh"),
            "AGENTIHOOKS_BUS": "nats",
            "AGENTIHOOKS_BUS_URL": f"nats://127.0.0.1:{port}",
            "AGENTIHOOKS_SWARM_STORE": "records",
            "AGENTIHOOKS_SWARM_STORE_CREATE": "1",
            "AGENTIHOOKS_DEPLOYMENT": "compose" if machine == CENTER else "local",
            "AGENTIHOOKS_SERENA": "false",
            "SWARM_HIVE_ID": machine,
            "LEDGER_DIR": str(self.folder / "ledgers"),
            "LEDGER_URL": f"http://127.0.0.1:{self.ledger_port}",
            "LEDGER_HOST": "127.0.0.1",
            "LEDGER_PORT": str(self.ledger_port),
            "HERDR_SOCKET_PATH": str(home / "herdr.sock"),
            "FRONT_DOOR_DRILL": str(self.folder),
            "DRILL_REPO": str(self.repo),
            "PYTHONPATH": f"{ROOT}:{ROOT / 'tests' / 'integration'}",
        }

    def serve(self, name: str, command: list[str], environ: dict[str, str]) -> None:
        with (self.folder / f"{name}.log").open("ab") as log:
            self.started.append(subprocess.Popen(command, env=environ, cwd=self.repo, stdout=log, stderr=log))

    def ground(self) -> None:
        """Start the store, the ledger, the hives and the tick, and found the swarm."""
        from scripts.swarm import seat_crons
        from scripts.swarm.seat_words_smoke import listening, nats_binary
        from tests.held_port import held_port

        self.repo.mkdir(parents=True)
        (self.folder / "tools").mkdir()
        for tool in {tool for cron in seat_crons.CRONS for tool in cron.tools}:
            (self.folder / "tools" / tool).write_text("#!/bin/sh\nexit 1\n")
            (self.folder / "tools" / tool).chmod(0o755)
        port, self.ledger_port = held_port(), held_port()
        store = [nats_binary(self.folder), "-js", "-a", "127.0.0.1", "-p", str(port), "-sd", str(self.folder / "store")]
        self.relay = Relay(port)
        self.center = self.environ(CENTER, port)
        subprocess.run(["git", "init", "--quiet", str(self.repo)], check=True, env=self.center)
        self.serve("store", store, self.center)
        self.wait("the store", 30, lambda: listening(port))
        ledger = {**self.center, "AGENTIHOOKS_DEPLOYMENT": "local", "SWARM_RELOAD": "0"}
        self.serve("ledger", [sys.executable, "-m", "scripts.install", "ledger", "serve", "--serve"], ledger)
        self.wait("the ledger", 60, lambda: listening(self.ledger_port))
        self.child("found")
        module = [sys.executable, "-m", "front_door_drill.machine", "hive"]
        self.serve("hive-home", module, self.environ(HOME, self.relay.port))
        self.serve("hive-away", module, self.environ(AWAY, port))
        self.wait("both hives", 60, lambda: self.seen()["hives"] == sorted((HOME, AWAY)))
        self.serve("tick", [sys.executable, "-m", "front_door_drill.drill", "tick", self.state], self.center)

    def child(self, action: str, *given: str) -> dict[str, Any]:
        """What one action on the center machine printed last."""
        command = [sys.executable, "-m", "front_door_drill.drill", action, self.state, *given]
        done = subprocess.run(command, env=self.center, cwd=self.repo, capture_output=True, text=True, timeout=120)
        if done.returncode:
            raise Red(f"{action} ended with {done.returncode}: {(done.stderr or done.stdout)[-900:]}")
        return json.loads(done.stdout.splitlines()[-1])

    def seen(self) -> dict[str, Any]:
        return self.child("look")

    def read(self, phase: str) -> dict[str, Any]:
        return self.child("read", phase, str(self.record))

    def wait(self, what: str, seconds: float, found: Callable[[], Any], every: float = READ_S) -> Any:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if answer := found():
                self.say(f"came: {what}")
                return answer
            time.sleep(every)
        raise Red(f"not within {seconds:g} seconds: {what}; seen: {json.dumps(self.seen())[-900:]}")

    def during(
        self, what: str, seconds: float, found: Callable[[dict[str, Any]], Any], every: float = READ_S
    ) -> dict[str, Any]:
        """Read the swarm into the record until a reading shows it."""
        return self.wait(what, seconds, lambda: (now := self.read("during")) and (now if found(now) else None), every)

    def settled(self) -> bool:
        """Whether every seat of the state is held by a working session, each on its hive."""
        seats = {"master": HOME, "slave": HOME}
        if self.state == "stand-in":
            seats |= {"master-2": AWAY, "slave-2": AWAY}
        return self.seen()["working"] == {f"{seat}@{self.slug}": hive for seat, hive in seats.items()}

    def run(self) -> dict[str, Any]:
        self.ground()
        front = f"master@{self.slug}"
        self.wait("every seat at work", STAGE_S, self.settled)
        self.wait("the front door at home", 90, lambda: self.seen()["leased"] == HOME)
        self.read("before")
        self.child("mail-on")
        self.say("the home hive is cut off")
        self.relay.cut()
        self.during("nobody may act", GRACE_S, lambda now: not now["may_act"] and not now["front_sessions"])
        acting = f"master-2@{self.slug}" if self.state == "stand-in" else front

        def away(now: dict[str, Any]) -> bool:
            return now["may_act"] == [acting] and now["hive"] == AWAY and now["acting_sessions"] == [AWAY]

        self.during(f"{acting} acts on {AWAY}", STAGE_S, away)
        if not self.short:
            until = every_cron(time.time())
            self.during("a slot of every cron", until - time.time() + 60, lambda _: time.time() > until, every=20)
        self.during("the duties still away", 60, away)
        self.say("the home hive is back")
        self.relay.mend()
        if self.state == "failover":
            self.wait("the home hive beats", 120, lambda: HOME in self.seen()["hives"])
            self.wait("the lost front door ended", 120, lambda: not self.seen()["fenced"])
            self.child("move-home")
            self.during("the front door away has ended", STAGE_S, lambda now: not now["front_sessions"])

        def home(_: object = None) -> bool:
            now = self.seen()
            return now["acting"] == front and now["leased"] == HOME and now["working"].get(front) == HOME

        self.wait("the front door acts at home", STAGE_S, home)
        time.sleep(GRACE_S / 10)
        self.read("after")
        kept = self.home_rows()
        both = both_at_once(json.loads(self.record.read_text()), kept)
        return {**self.child("grade", str(self.record)), "both at once": both, "home machine": kept}

    def home_rows(self) -> list[dict[str, Any]]:
        """What the home machine itself let its sessions do, from its own disk."""
        lines = (self.folder / f"{HOME}.jsonl").read_text().splitlines()
        return [row for row in map(json.loads, lines) if row["kind"] in KINDS]

    def end(self) -> None:
        for process in reversed(self.started):
            process.terminate()
        for process in self.started:
            with suppress(subprocess.TimeoutExpired):
                process.wait(timeout=10)
            process.kill()


def both_at_once(record: dict[str, Any], rows: list[dict[str, Any]]) -> list[str]:
    """The home sessions that their own machine let act while the duties were away, from the time another master took
    them to the time the front door had them back."""
    if record["scenario"] == "failover":
        times = sorted((launch["seated_at"], launch["hive"]) for launch in record["launches"])
    else:
        lines = [line for line in record["history"] if line["epoch"] > record["before"]["epoch"]]
        times = sorted((line["at"], line["hive"]) for line in lines)
    opened, closed = times[0][0], next(at for at, hive in times if hive == HOME)
    since: dict[str, int] = {}
    spans: list[tuple[str, int, int]] = []
    for row in rows:
        if row["kind"] == "may act" and row["may"]:
            since.setdefault(row["name"], row["at"])
        elif row["kind"] in STOPS and row["name"] in since:
            spans.append((row["name"], since.pop(row["name"]), row["at"]))
    spans += [(name, at, record["after"]["at"]) for name, at in since.items()]
    return [f"{name} might act {at} to {end}" for name, at, end in spans if at < closed and end > opened]


def every_cron(since: float) -> float:
    """When every standing seat cron has had a slot since then and the time to take it."""
    from scripts.scheduler.model import next_due
    from scripts.swarm import seat_crons

    return max(next_due(cron.expression, "UTC", since) for cron in seat_crons.CRONS) + TAKEN_S


def found(slug: str, state: str) -> dict[str, Any]:
    """Make the scratch swarm with its ledger and every standing seat cron."""
    from scripts.swarm import seat_crons
    from scripts.swarm.store import SwarmConfig, connect
    from scripts.swarm_ledger.new_ledger import create
    from scripts.swarm_v2.masters import MasterSeats

    store, repo = connect(), os.environ["DRILL_REPO"]
    create(slug, {"title": "Front door drill", "phases": [{"title": "Lose the home hive"}], "tasks": []}, "swarm")
    store.create(
        SwarmConfig(slug, repo, 0, 0, max_plan=0, scratch=True, master_hives=[HOME, AWAY], master_move_grace=GRACE_S)
    )
    MasterSeats(store.redis).set_count(slug, 2 if state == "stand-in" else 1)
    mail(time.time() + 24 * 3600)
    readings = Path.home() / ".agentihooks" / "swarm" / slug / "master" / "resource-check.log"
    readings.parent.mkdir(parents=True)
    readings.write_text("played\n")
    store.update(slug, state="running")
    seat_crons.on_start(store, slug)
    held = {cron.name for cron in seat_crons.CRONS for view in views(store, slug) if view == cron.expression}
    if missing := sorted({cron.name for cron in seat_crons.CRONS} - held):
        raise Red(f"the scratch swarm has no {', '.join(missing)} cron")
    return {"slug": slug, "crons": sorted(held)}


def views(store: Any, slug: str) -> list[str]:
    """The schedules of the crons the scratch swarm holds."""
    from scripts.scheduler import commands
    from scripts.swarm import seat_crons

    entries = cast("list[dict[str, Any]]", cast(Any, commands).entries(seat_crons.document(store, slug), "cron"))
    return [entry["expression"] for entry in entries]


def look(slug: str) -> dict[str, Any]:
    from scripts.hive import registry
    from scripts.hive.join_report import host
    from scripts.swarm import master_move
    from scripts.swarm.store import connect
    from scripts.swarm_v2 import stand_in

    store, now = connect(), int(time.time() * 1000)
    agents: list[Any] = store.agents(slug)
    hives = cast("list[dict[str, Any]]", cast(Any, registry).hives(store.redis))
    return {
        "hives": sorted(hive["id"] for hive in hives if registry.live(hive, now) and hive["id"] in (HOME, AWAY)),
        "working": {agent.seat: host(agent) for agent in agents if agent.state == "working"},
        "agents": [[agent.name, agent.seat, agent.state, host(agent)] for agent in agents],
        "acting": stand_in.acting_seat(store.redis, slug),
        "leased": stand_in.leased_by(store.redis, slug),
        "fenced": store.redis.hlen(master_move.fenced(HOME)),
    }


def mail(due: float) -> dict[str, Any]:
    """Set the status mail to be due then, to an address nobody has."""
    from scripts.swarm import progress_email
    from scripts.swarm.store import connect

    given: dict[str, Any] = {"enabled": True, "cadence_hours": 4, "recipient": ADDRESS}
    change: Callable[..., Any] = progress_email.change
    repo = Path(os.environ["DRILL_REPO"]).name
    change(connect(), repo, Path.home(), lambda kept: progress_email.settings(kept, given, due))
    return {"recipient": ADDRESS, "due": due}


def tick(slug: str) -> None:
    """Pass the real tick over the swarm for as long as the drill runs."""
    from scripts.swarm.cli import run_tick
    from scripts.swarm.store import connect

    parent = os.getppid()
    while os.getppid() == parent:
        began = time.time()
        try:
            for line in run_tick(connect(), slug, scheduled=True):
                print(f"{began:.0f} {line}", flush=True)
        except Exception as error:
            print(f"{began:.0f} pass failed: {type(error).__name__}: {error}", flush=True)
        time.sleep(TICK_S)


def action(name: str, state: str, given: list[str]) -> dict[str, Any]:
    from scripts.packaging import failover_evidence
    from scripts.swarm import master_move
    from scripts.swarm.store import connect

    slug = SLUGS[state]
    if name == "found":
        return found(slug, state)
    if name == "look":
        return look(slug)
    if name == "mail-on":
        return mail(time.time())
    if name == "move-home":
        return master_move.order(connect(), slug, HOME, int(time.time() * 1000))
    if name == "read":
        phase, record = given
        source = failover_evidence.DRILL_SOURCE
        return failover_evidence.collect(Path(record), phase, slug, state=state, source=source)
    return failover_evidence.grade(json.loads(Path(given[0]).read_text()))


def play(state: str, folder: Path, short: bool = False) -> bool:
    """Whether one state went from its start to a grade that names the phone alone as not seen: nobody looks at a phone
    here, so no record of the drill is ever accepted. The result is kept beside its record."""
    drill, result = Drill(state, folder, short), dict[str, Any]()
    try:
        result = drill.run()
    except Exception as error:
        result.update(red=f"{type(error).__name__}: {error}")
    finally:
        drill.end()
    result["stages"] = drill.said
    (drill.folder / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    shown = {key: value for key, value in result.items() if key not in ("stages", "home machine")}
    print(json.dumps({"state": state, **shown}, sort_keys=True), flush=True)
    if "red" in result or result["both at once"] or result["not_seen"] != ["phone"]:
        return False
    return short or result["not_due"] == []


def main() -> int:
    if len(sys.argv) > 2 and sys.argv[1] == "tick":
        tick(SLUGS[sys.argv[2]])
        return 0
    if len(sys.argv) > 2 and sys.argv[1] in ("found", "look", "mail-on", "move-home", "read", "grade"):
        print(json.dumps(action(sys.argv[1], sys.argv[2], sys.argv[3:])))
        return 0
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="a new folder for the records and the logs")
    parser.add_argument("--state", choices=tuple(SLUGS), action="append", help="play only this state")
    parser.add_argument("--short", action="store_true", help="wait for no cron, so the record names them as not due")
    args = parser.parse_args()
    folder = args.output.resolve()
    folder.mkdir(parents=True)
    passed: dict[str, bool] = {}
    states: list[str] = args.state or list(SLUGS)

    def one(state: str) -> None:
        passed[state] = play(state, folder, args.short)

    playing = [threading.Thread(target=one, args=(state,)) for state in states]
    for thread in playing:
        thread.start()
    for thread in playing:
        thread.join()
    return 0 if all(passed.get(state) for state in states) else 1


if __name__ == "__main__":
    raise SystemExit(main())
