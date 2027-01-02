"""One played machine of the front door drill: a hive that runs the real order consumer, fence, session report and front
door lease over the drill's own store, and sessions that do a master's duties. Only the terminal and the model are
played, so nothing here reaches a live hive, a login or a mail server."""

import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, cast

BEAT_S, STEP_S, REPORT_S = 5, 2, 30
ACCOUNT = "drill"
HIVE_ID, FOLDER, NAME, SEAT = "SWARM_HIVE_ID", "FRONT_DOOR_DRILL", "AGENTIHOOKS_AGENT_NAME", "AGENTIHOOKS_SEAT"
MAIL = "progress email"


def folder() -> Path:
    """The folder of the drill; refuses a store or a home outside it."""
    root = Path(os.environ[FOLDER])
    inside = Path(os.environ["HOME"]).is_relative_to(root)
    if not inside or not os.environ["AGENTIHOOKS_BUS_URL"].startswith("nats://127.0.0.1:"):
        raise SystemExit("the drill runs on its own store and home only")
    return root


def note(kind: str, **row: Any) -> None:
    """Keep one line of what this machine did, on its own disk."""
    line = json.dumps({"at": int(time.time() * 1000), "hive": os.environ[HIVE_ID], "kind": kind, **row})
    with (folder() / f"{os.environ[HIVE_ID]}.jsonl").open("a") as log:
        log.write(line + "\n")


class Terminal:
    """The sessions of one hive as plain processes, with the calls the hive makes of its terminal."""

    def __init__(self) -> None:
        self.children: dict[str, subprocess.Popen[bytes]] = {}

    def spawn(self, config: Any, lane: str, name: str, task: dict[str, Any]) -> Any:
        from scripts.swarm.tick import Placed

        named = {
            "AGENTIHOOKS_SWARM": config.slug,
            NAME: name,
            SEAT: task["seat"],
            "AGENTIHOOKS_SWARM_LANE": lane,
            "AGENTIHOOKS_SWARM_TASK": task["id"],
        }
        with (folder() / f"{name.replace('@', '-')}.log").open("ab") as log:
            child = subprocess.Popen(
                [sys.executable, "-m", "front_door_drill.machine", "session"],
                env={**os.environ, **named},
                stdout=log,
                stderr=log,
            )
        self.children[name] = child
        note("launched", name=name, seat=task["seat"])
        assigned = task["launch_assignment"]
        return Placed(
            f"pane-{name}",
            assigned["harness"],
            assigned["account"],
            profile=assigned["profile"],
            model=assigned["model"],
            effort=assigned["effort"],
            profile_decision={"validation": {"pid": child.pid}},
            launched_at=int(time.time() * 1000),
            route_kind=task["route_kind"],
        )

    def live_names(self, *, others: bool = True) -> set[str]:
        return {name for name, child in self.children.items() if child.poll() is None}

    def reported(self, agent: Any) -> bool:
        return agent.name in self.live_names()

    def bindings(self, agents: list[Any]) -> dict[str, Any]:
        from scripts.swarm.live_binding import assignment

        live = self.live_names()
        return {agent.name: {**assignment(agent), "hooks": True} for agent in agents if agent.name in live}

    def observe(self, agent: Any) -> Any:
        from scripts.swarm.pane import PaneObservation

        return PaneObservation("working" if self.reported(agent) else "dead")

    def conversations(self) -> dict[str, Any]:
        return {}

    def herdr(self, arguments: Sequence[str]) -> dict[str, Any]:
        return {"panes": [{"pane_id": f"pane-{name}"} for name in self.live_names()]}

    def nudge(self, agent: Any, text: str) -> str | None:
        return None

    def refusal(self, agent: Any) -> dict[str, Any]:
        return {"process": 0, "refusal": "it still runs"}

    def reap_name(self, name: str) -> bool:
        child = self.children.get(name)
        if child is not None and child.poll() is None:
            child.terminate()
            child.wait(timeout=10)
            note("ended", name=name)
        return True

    def retire(self, agent: Any, homes: Sequence[Path] = ()) -> bool:
        return self.reap_name(agent.name)

    def retire_pane(self, agent: Any, homes: Sequence[Path] = ()) -> bool:
        return self.reap_name(agent.name)

    def retire_process(self, agent: Any, pid: int, homes: Sequence[Path] = (), start: int = 0) -> bool:
        return self.reap_name(agent.name)


def beat(redis: Any, hive: str, terminal: Terminal, consumer: Any) -> None:
    """One round of the hive: its record, the fence, the orders it was sent and the report of its sessions."""
    from scripts.hive import daemon, headroom, orders, registry, reports, starts

    now = int(time.time() * 1000)
    orders.alive(redis, hive)
    daemon.fence(redis, hive, consumer.runtime)
    login = {"harness": "claude", "account": ACCOUNT, "slot": 1, "week_left": 90.0}
    fields: dict[str, Any] = {
        "heartbeat_at": now,
        "repos": [os.environ["DRILL_REPO"]],
        "slots": [{"harness": "claude", "account": ACCOUNT, "kind": "subscription", "cap": 9}],
        "interactive": {"claude": "", "codex": ""},
        "master_logins": [login],
        "master_login": {"claude": ACCOUNT},
        "master_login_enabled": "yes",
        "version": "drill",
        starts.FIELD: now,
    }
    redis.sadd(registry.INDEX, hive)
    registry.beat(redis, hive, fields)
    registry.join(redis, hive, registry.member_name(), now, started=False, version="")
    reading = {"cpus": 8, "load5": 0.0, "available_mb": 100_000, "total_mb": 100_000, "pending": 0}
    redis.set(headroom.key(hive), json.dumps({**reading, "measured_at": now}), px=headroom.STALE_MS)
    consumer.poll_commands()
    for slug in consumer.store.slugs():
        for start in starts.placed(consumer.store, slug).values():
            if start.hive == hive:
                consumer.begin(start)
    report = daemon.execution_report(redis, hive, cast(Any, terminal))
    redis.set(reports.key(hive), json.dumps(report), ex=REPORT_S)
    registry.finished(redis, hive, int(time.time() * 1000))


def hive() -> None:
    """Run the hive of this machine until it is ended. A store it cannot reach costs the round, never the sessions."""
    from scripts import mcp_daemon, serena_router_daemon
    from scripts.hive import daemon, registry
    from scripts.hive.orders import Consumer
    from scripts.swarm.store import redis_client
    from scripts.swarm_v2.runtime.local import LocalHerdrRuntime

    cast(Any, serena_router_daemon).ensure = cast(Any, mcp_daemon).ensure = lambda *_: True
    name, terminal = os.environ[HIVE_ID], Terminal()
    leasing: threading.Thread | None = None
    while True:
        try:
            redis = redis_client()
            consumer = Consumer(redis, name, LocalHerdrRuntime(cast(Any, terminal)))
            registry.update(redis, name, ["ui=yes"])
            while True:
                beat(redis, name, terminal, consumer)
                if leasing is None or not leasing.is_alive():
                    given = (redis, redis_client(), name, threading.Event())
                    leasing = threading.Thread(target=daemon.publish_headroom, args=given, daemon=True)
                    leasing.start()
                time.sleep(BEAT_S)
        except Exception as error:
            note("no store", error=f"{type(error).__name__}: {error}"[:300])
            time.sleep(BEAT_S)


class Session:
    """A master or a slave that takes its mail and does its duties, but only while its own machine says it may."""

    def __init__(self) -> None:
        self.slug, self.name = os.environ["AGENTIHOOKS_SWARM"], os.environ[NAME]
        self.seat, self.lane = os.environ[SEAT], os.environ["AGENTIHOOKS_SWARM_LANE"]
        self.said: tuple[Any, ...] = ()

    def may_act(self) -> tuple[bool, str]:
        """What the front lease gate of this machine answers; only the front door pair asks it."""
        from scripts.gates.base import Who
        from scripts.gates.front_lease import in_front
        from scripts.swarm_v2 import stand_in

        if not in_front(cast(Any, Who).from_env(os.environ)):
            return True, ""
        here = stand_in.may_act_here(self.slug)
        return here.may, here.why

    def step(self, store: Any) -> bool:
        """One round; False once the session ends."""
        from scripts.swarm import idle, seat_fence

        if refused := seat_fence.refusal(store.redis, self.name, self.slug):
            note("replaced", name=self.name, seat=self.seat, why=refused[:80])
            return False
        idle.beat(store.redis, self.slug, self.name, idle.WORKING, int(time.time() * 1000))
        return self.mail(store) if self.may_act()[0] else True

    def mail(self, store: Any) -> bool:
        from scripts.inbox.store import InboxStore

        inbox = InboxStore(store.redis)
        for item in [*inbox.open_items(self.seat), *inbox.open_items(self.name)]:
            inbox.deliver(item.id, self.name)
            note("took", name=self.name, seat=self.seat, item=item.id, text=item.text[:60])
            if "hand off" in item.text and self.lane == "master" and item.sender in ("operator", "swarm"):
                self.hand_off()
                return False
            if self.lane == "slave" and MAIL in item.text.lower():
                self.status_mail(store)
            inbox.close(item.id, self.name, "done", "played")
        return True

    def status_mail(self, store: Any) -> None:
        """Write the status mail to the drill's own outbox, when the shared record says it is due, gives the lock and
        approves the mail a played second reader reviewed."""
        from scripts.swarm import progress_email

        repo, home, now = Path(os.environ["DRILL_REPO"]).name, Path.home(), time.time()
        change: Callable[..., Any] = progress_email.change
        if not progress_email.may_send(store):
            return
        if not change(store, repo, home, lambda kept: progress_email.lock(kept, self.name, now)):
            return
        report: dict[str, Any] = {"left": 1, "commits": [], "digest": f"drill {now}"}
        proven = [{"fact": "one line is left", "verdict": "right", "looked_at": "the drill"}]
        review = {**report, "facts": proven, "verdict": "ok", "doc_at": now, "left_at": now}
        change(store, repo, home, lambda kept: progress_email.review_save(kept, review, now, "drill reader"))
        change(store, repo, home, lambda kept: progress_email.approve(kept, report, now, self.name))
        kept = progress_email.read(store, repo, home)
        to = kept["state"]["recipient"] if kept else ""
        with (folder() / "outbox.jsonl").open("a") as outbox:
            outbox.write(json.dumps({"to": to, "by": self.name, "seat": self.seat, "at": now}) + "\n")
        change(store, repo, home, lambda kept: progress_email.sent(kept, report, time.time(), (self.seat, self.name)))
        note("sent", name=self.name, seat=self.seat, to=to)

    def hand_off(self) -> None:
        """Leave the seat with a handoff through the command every master uses."""
        body = "".join(
            f"## {head}\nPlayed by the front door drill.\n\n"
            for head in ("Intent", "Done", "Stopped at", "Decisions and promises", "Next")
        )
        document = folder() / f"{self.name.replace('@', '-')}-handoff.md"
        document.write_text(f"# Handoff v2\n{body}## Read first\n- inbox:master\n\n<!-- handoff complete -->\n")
        command = ("swarm", self.slug, "handoff", str(document), "--reason", "operator")
        done = subprocess.run([sys.executable, "-m", "scripts.install", *command], capture_output=True, text=True)
        note(
            "handed off", name=self.name, seat=self.seat, code=done.returncode, said=(done.stdout + done.stderr)[-300:]
        )

    def tell(self, *now: Any) -> None:
        """Note what this machine lets the session do, each time it changes."""
        if now != self.said:
            self.said = now
            note("may act", name=self.name, seat=self.seat, may=now[0], why=now[1])

    def run(self) -> None:
        from scripts.swarm.store import connect

        note("session", name=self.name, seat=self.seat)
        parent = os.getppid()
        while os.getppid() == parent:
            self.tell(*self.may_act())
            try:
                if not self.step(connect()):
                    break
            except Exception as error:
                print(f"{time.time():.0f} {type(error).__name__}: {error}", file=sys.stderr, flush=True)
            time.sleep(STEP_S)
        note("left", name=self.name, seat=self.seat)


if __name__ == "__main__":
    folder()
    {"hive": hive, "session": lambda: Session().run()}[sys.argv[1]]()
