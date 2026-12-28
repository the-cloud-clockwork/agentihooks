"""Live check of the restart of a master and its slave whose login the service refused, played in a new process on a
throwaway folder with made up logins, a made up record and a store in memory: the installed hive steps see the refused
slot, the installed tick ends both sessions with a handoff that quotes the words the operator left in the pane, and both
seats start on the other login within two minutes. With no other login that answers both sessions stay. It touches no
real login, no inbox, no swarm record and no OpenBao record."""

import json
import os
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 120
PLAY = "--play"
SLUG = "play"
RULE = "─" * 40
SENT = "first line he sent\n## and a second line"
UNSENT = "a line he never sent"
DEAD = "● OAuth token revoked · Please run /login\n\n" + RULE + "\n❯ " + UNSENT + "\n" + RULE + "\n"
LIVE = "● Reading the ledger\n\n" + RULE + "\n❯ \n" + RULE + "\n"
REFUSED_SLOT, GOOD_SLOT = 3, 2
OK = "ok: master and slave of the refused slot run on the other login and the waiting words are in the handoff"
FAIL = "FAIL: the play did not hold"


def _email(number: int) -> str:
    return f"slot{number}@play.invalid"


def _grant(number: int, now: float) -> dict[str, object]:
    ends = int((now + 7200) * 1000)
    return {"accessToken": f"play-access-{number}", "refreshTokenExpiresAt": 9_000_000_000_000, "expiresAt": ends}


def _records(now: float) -> dict[str, dict[str, str]]:
    """The stored record of both slots, the refused one with the mark of its login."""
    from scripts import master_claude_login as login

    found: dict[str, dict[str, str]] = {}
    for number in (GOOD_SLOT, REFUSED_SLOT):
        grant = _grant(number, now)
        found[login.creds(number)] = {
            "grant": json.dumps({**grant, "refreshToken": f"play-renewal-{number}"}),
            "account": json.dumps({"emailAddress": _email(number)}),
            "renewer": "another-machine",
        }
    refused = login.digest(_grant(REFUSED_SLOT, now))
    found[login.creds(REFUSED_SLOT)][login.REFUSED] = refused
    return found


def _slot(number: int, now: float) -> None:
    from scripts import master_claude_login as login

    target = login.home(number)
    target.mkdir(parents=True, exist_ok=True)
    (target / login.CONFIG).write_text(json.dumps({login.ACCOUNT: {"emailAddress": _email(number)}}))
    (target / login.CREDENTIALS).write_text(json.dumps({login.GRANT: _grant(number, now)}))


class Runtime:
    """Stands in for herdr: the live sessions, what their panes show and the login slot each one started on."""

    def __init__(self) -> None:
        self.live: set[str] = set()
        self.panes: dict[str, str] = {}
        self.slots: dict[str, int] = {}
        self.tasks: dict[str, dict[str, Any]] = {}

    def spawn(self, config: Any, lane: str, name: str, task: dict[str, Any]) -> Any:
        from scripts import master_claude_login as login
        from scripts.swarm import slave_login
        from scripts.swarm.store import SLAVE
        from scripts.swarm.tick import Placed

        if lane == SLAVE:
            number = slave_login.slot(task["launch_assignment"]["account"])
        else:
            number = login.in_order(login.logins(), time.time())[0]
        self.start(name, number)
        self.tasks[name] = dict(task)
        account = login.login_account(number)
        return Placed(pane_id=name, harness="claude", account=account, model="opus", effort="high")

    def start(self, name: str, number: int, shown: str = LIVE) -> None:
        from scripts import master_claude_login as login

        self.live.add(name)
        self.panes[name], self.slots[name] = shown, number
        path = login.root(number) / login.OWNER
        held = json.loads(path.read_text())["holders"] if path.is_file() else {}
        path.write_text(json.dumps({"epoch": 1, "holders": {**held, name: os.getpid()}}))

    def live_names(self, *, others: bool = True) -> set[str]:
        return set(self.live)

    def pane_tail(self, pane_id: str, lines: int) -> str:
        return self.panes[pane_id]

    def retire(self, agent: Any, homes: object = ()) -> bool:
        self.live.discard(agent.name)
        return True

    def has_capacity(self, config: Any) -> bool:
        return True

    def reported(self, agent: Any) -> bool:
        return agent.name in self.live

    def observe(self, agent: Any) -> Any:
        from scripts.swarm.pane import PaneObservation

        return PaneObservation("idle")

    def name_pane(self, agent: Any) -> bool:
        return False

    def nudge(self, agent: Any, text: str) -> None:
        return None

    def refusal(self, agent: Any) -> dict[str, object]:
        return {"process": 0, "refusal": "stuck"}


class _Ledger:
    def __getattr__(self, name: str) -> Any:
        from scripts.swarm.store import SwarmError

        def refuse(*_given: Any, **_named: Any) -> Any:
            raise SwarmError("the play has no ledger")

        return refuse

    def task(self, slug: str, task_id: str) -> None:
        return None


def _patched(now: float, runtime: Runtime, answers: bool) -> ExitStack:
    """The seams to the world outside the throwaway folder, each answered here."""
    from hooks.context import operator_words
    from scripts import herdr_host, master_claude_login, openbao_kv
    from scripts.routing import claude_ai, login_expiry, login_schedule, native_login
    from scripts.swarm import master_move, master_stall

    records = _records(now)

    def read(_bao: object, path: str) -> tuple[dict[str, str], int]:
        return dict(records.get(path, {})), 1

    def update(_bao: object, path: str, change: Any) -> int:
        records.setdefault(path, {}).update(change(dict(records.get(path, {}))))
        return 1

    def none(*_given: Any, **_named: Any) -> list[str]:
        return []

    def told(*_given: Any, **_named: Any) -> bool:
        return True

    def tasks(*_given: Any) -> dict[str, list[object]]:
        return {"tasks": []}

    def styled(pane_id: str, *_given: Any) -> str:
        return runtime.panes[pane_id]

    def answered(environ: dict[str, str], account: str) -> bool:
        return answers and account == master_claude_login.login_account(GOOD_SLOT)

    def session(_environ: object, _target: Path, _found: str) -> dict[str, str]:
        return {}

    patches = ExitStack()
    for target, name, stand_in in (
        (openbao_kv, "from_env", lambda environ: SimpleNamespace()),
        (openbao_kv, "read", read),
        (openbao_kv, "update", update),
        (login_schedule, "running", none),
        (login_expiry, "_deliver", told),
        (native_login, "answered", answered),
        (claude_ai, "session", session),
        (herdr_host, "styled", styled),
        (operator_words, "_publish_pending", none),
        (master_stall, "pass_state", tasks),
        (master_move, "account_moved", none),
    ):
        patches.enter_context(patch.object(target, name, stand_in))
    return patches


def _seat(store: Any, runtime: Runtime, lane: str, now_ms: int) -> Any:
    """A session of ``lane`` that runs in its seat on the refused slot and shows the dead login line."""
    from scripts import master_claude_login as login
    from scripts.swarm.store import AgentRecord

    name, seat = store.next_name(SLUG, lane, now_ms), f"{lane}@{SLUG}"
    record = AgentRecord(
        name,
        lane,
        lane,
        pane_id=name,
        started_at=now_ms - 3_600_000,
        launched_at=now_ms - 3_600_000,
        state="working",
        seat=seat,
        harness="claude",
        model="opus",
        effort="high",
        account=login.login_account(REFUSED_SLOT),
    )
    store.put_agent(SLUG, record)
    store.seats.occupy(seat, name, now_ms)
    runtime.start(name, REFUSED_SLOT, DEAD)
    return record


def world(now: float, answers: bool = True) -> tuple[Any, Runtime, ExitStack]:
    """A swarm in memory whose master and slave sit on the refused slot, with a second stored login beside it. The
    operator sent the master one message a moment ago and left another in its input line."""
    from hooks.context import operator_words
    from scripts.feature_checks import successor_remote_slot
    from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient
    from scripts.swarm import idle, typed_time
    from scripts.swarm.store import MASTER, SLAVE, RedisStore, SwarmConfig

    runtime, now_ms = Runtime(), int(now * 1000)
    patches = _patched(now, runtime, answers)
    for number in (GOOD_SLOT, REFUSED_SLOT):
        _slot(number, now)
    records = cast(Any, successor_remote_slot)._Records()
    records.put(GATE, ON_RECORDS.encode())
    store = RedisStore(StoreClient(lambda: records))
    store.create(SwarmConfig(SLUG, "/repo", max_eng=0, max_ci=0))  # pyright: ignore[reportUnknownMemberType]
    master = _seat(store, runtime, MASTER, now_ms)
    _seat(store, runtime, SLAVE, now_ms)
    operator_words.record(master.name, SENT, now - 5, SLUG)
    typed_time.keep(SLUG, master.name, now_ms - 5000)
    idle.prompted(store.redis, SLUG, master.name, now_ms - 5000)  # pyright: ignore[reportUnknownMemberType]
    return store, runtime, patches


def hive_beat(store: Any, runtime: Runtime, now: float) -> None:
    """The keeper pass and the login step of one hive beat."""
    from scripts.hive import login_screens, master_login_recovery

    master_login_recovery.refresh({})
    login_screens.beat(store.redis, runtime, now)


def tick_pass(store: Any, runtime: Runtime, now: float) -> list[str]:
    """What one pass of the tick does for the seats: the reap step, then the start of the master and of its slave."""
    from scripts.swarm.store import MASTER
    from scripts.swarm_v2 import masters, slave_seats
    from scripts.tick.steps import agents
    from scripts.tick.steps import masters as master_steps

    now_ms, config = int(now * 1000), store.config(SLUG)
    actions = cast(Any, agents)._reap(SLUG, store, _Ledger(), runtime, {}, now_ms)
    actions += cast(Any, master_steps)._master(SLUG, config, store, runtime, now_ms)
    held = masters.held(store.redis, SLUG, store.agents(SLUG))
    name = held.get(f"{MASTER}@{SLUG}")
    if name in runtime.live and f"slave@{SLUG}" not in slave_seats.taken_slave_seats(store, SLUG, runtime.live_names()):
        actions.append(slave_seats.launch(SLUG, config, store, runtime, "slave", {"master": name}, now_ms))
    return actions


def _restarted(now: float) -> list[str]:
    store, runtime, patches = world(now)
    with patches:
        before = {agent.lane: agent.name for agent in store.agents(SLUG)}
        for second in (0, 15, 30, 45, 60):
            hive_beat(store, runtime, now + second)
        tick_pass(store, runtime, now + 60)
        hive_beat(store, runtime, now + 75)
        tick_pass(store, runtime, now + 119)
        after = {agent.lane: agent.name for agent in store.agents(SLUG) if agent.name in runtime.live}
    moved = all(
        lane in after and after[lane] != name and runtime.slots[after[lane]] == GOOD_SLOT
        for lane, name in before.items()
    )
    task = runtime.tasks.get(after.get("master", ""), {})
    text = str((task.get("transfer") or {}).get("handoff", ""))
    quoted = all(f"> {line}" in text for line in [*SENT.splitlines(), UNSENT])
    cause = f"master login slot {REFUSED_SLOT}" in text
    first = "Answer the operator" in str((task.get("transfer") or {}).get("next", ""))
    return [
        f"{'moved' if moved else 'FAIL'}: master and slave run on slot {GOOD_SLOT} after two passes",
        f"{'quoted' if quoted else 'FAIL'}: the words he sent and the ones he typed are in the handoff",
        f"{'cause' if cause else 'FAIL'}: the handoff names the refused slot",
        f"{'first' if first else 'FAIL'}: the first action of the new master answers him",
    ]


def _kept(now: float) -> list[str]:
    store, runtime, patches = world(now, answers=False)
    with patches:
        before = set(runtime.live)
        for second in (0, 60, 120):
            hive_beat(store, runtime, now + second)
            tick_pass(store, runtime, now + second)
    return [f"{'stays' if runtime.live == before else 'FAIL'}: both sessions while no other login answers"]


PLAYS = {"kept": _kept, "restarted": _restarted}


def _played(name: str) -> subprocess.CompletedProcess[str]:
    """One play in a process and a home of its own, with nothing of this session's settings, so it reaches no server."""
    command = [sys.executable, "-m", "scripts.feature_checks.refused_login_seats", PLAY, name]
    with TemporaryDirectory() as home:
        environ = {"PATH": os.environ.get("PATH", ""), "AGENTIHOOKS_HOME": home, "HOME": home}
        return subprocess.run(command, cwd=ROOT, env=environ, capture_output=True, text=True, timeout=SECONDS)


def restarted() -> bool:
    """Whether both plays held on the installed package."""
    return not any(_played(name).returncode for name in PLAYS)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if PLAY in argv:
        lines = PLAYS[argv[-1]](time.time())
        print("\n".join(lines))
        return int(any(line.startswith("FAIL") for line in lines))
    done = [_played(name) for name in PLAYS]
    print("".join(one.stdout for one in done), end="")
    print("".join(one.stderr for one in done), end="", file=sys.stderr)
    failed = any(one.returncode for one in done)
    print(FAIL if failed else OK)
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
