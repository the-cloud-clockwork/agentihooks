"""Every command typed for a proof swarm works on the ledger folder of the proof, never on the live ledger that the env
files or the shell name; every other swarm keeps the live one."""

import argparse
import json
import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from hooks.context import account_sessions, broadcast
from scripts.swarm import cli, restore_parts, snapshot
from scripts.swarm.store import MASTER, AgentRecord, RedisStore, SwarmConfig, SwarmError
from scripts.swarm_ledger import ledger_link, storage
from scripts.swarm_ledger.storage_migration import hosted
from scripts.swarm_v2 import proof_swarm
from tests.store_double import StoreDouble
from tests.swarm.test_tick import FakeRuntime
from tests.test_proof_own_ledger import LIVE, LIVE_DATABASE, LIVE_URL, NORMAL, PROOF, SETTING, _machine
from tests.test_proof_tick_ledger import _look

SERVED_KEY = "served-ledger"
COMMANDS = [
    ["start"],
    ["pause"],
    ["stop"],
    ["stop", "--now"],
    ["restore"],
    ["close"],
    ["close", "--now"],
    ["reopen"],
    ["set", "active=on", "lane-weights=60,20,20"],
    ["snapshot"],
]
EACH = pytest.mark.parametrize("command", COMMANDS, ids=[" ".join(words) for words in COMMANDS])
CLOSES = ["summary", "active", "copy", "tasks", "closed", "notice"]
READS = {
    "start": ["tasks", "tick", "page"],
    "pause": ["tick"],
    "stop": ["active", "copy", "tick", "notice"],
    "stop --now": ["active", "copy", "tasks", "notice"],
    "restore": ["write back", "tick"],
    "close": CLOSES,
    "close --now": CLOSES,
    "reopen": ["reopened", "tick"],
    "set active=on lane-weights=60,20,20": ["set active"],
    "snapshot": ["active", "copy"],
}


@dataclass
class Machine:
    """A computer whose env files name the live ledger: the ledger in force at each ledger access of a command, and the
    settings in force whenever it works on what the whole computer shares."""

    store: RedisStore
    environ: dict[str, str]
    looks: list[tuple[str, dict[str, Any]]] = field(default_factory=lambda: [])
    shared: list[tuple[str, dict[str, str]]] = field(default_factory=lambda: [])

    def ledger(self, what: str, answer: Any = None) -> Callable[..., Any]:
        def access(*_: object, **__: object) -> Any:
            self.looks.append((what, _look()))
            return answer

        return access

    def services(self, what: str, answer: Any = None) -> Callable[..., Any]:
        def work(*_: object, **__: object) -> Any:
            self.shared.append((what, dict(os.environ)))
            return answer

        return work

    def run(self, slug: str, command: list[str], named: dict[str, str], filed: str = "") -> int:
        (Path(self.environ["AGENTIHOOKS_HOME"]) / "ledger.env").write_text(filed)
        with patch.dict(os.environ, {**self.environ, **named}, clear=True):
            return cli.main([slug, *command])

    def saved(self, slug: str) -> Path:
        """Leaves the snapshot a restore of the swarm reads."""
        with patch.dict(os.environ, self.environ, clear=True):
            taken = snapshot.take(self.store, slug, 1)
        self.looks.clear()
        return taken


class _Ledger:
    def __init__(self, machine: Machine) -> None:
        self.tasks = machine.ledger("tasks", [])
        self.notify = machine.ledger("notice")
        self.summarize = machine.ledger("summary")
        self.mark_closed = machine.ledger("closed")
        self.reopen = machine.ledger("reopened")
        self.set_active = machine.ledger("set active")
        self.closed = machine.ledger("whether closed", False)


class _Repository:
    def __init__(self, machine: Machine) -> None:
        self.export_document = machine.ledger("copy", {"tasks": []})
        self.restore = machine.ledger("write back")

    def exists(self, slug: str) -> bool:
        return True


@pytest.fixture
def machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Machine:
    made = Machine(RedisStore(StoreDouble()), _machine(tmp_path))

    def active(slug: str) -> bool:
        made.looks.append(("active", _look()))
        return False

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "connect", lambda: made.store)
    monkeypatch.setattr(cli, "LedgerClient", lambda service=False: _Ledger(made))
    monkeypatch.setattr(cli, "HerdrRuntime", FakeRuntime)
    monkeypatch.setattr(cli, "run_tick", made.ledger("tick", []))
    monkeypatch.setattr(cli.timer, "ensure", made.services("machine services", True))
    monkeypatch.setattr(cli.seat_crons, "on_start", made.services("seat crons"))
    monkeypatch.setattr(cli.seat_crons, "on_stop", made.services("seat crons"))
    monkeypatch.setattr(ledger_link, "page_line", made.ledger("page", "the page"))
    monkeypatch.setattr(hosted, "server_secret", lambda: "made-up")
    monkeypatch.setattr(storage, "default", lambda: _Repository(made))
    monkeypatch.setattr(snapshot, "active_ledger", active)
    monkeypatch.setattr(snapshot, "worktrees", lambda repo, names, run=None: {})
    return made


def _made(machine: Machine, slug: str = PROOF, scratch: bool = True, served: bool = False) -> Path:
    machine.store.create(SwarmConfig(slug, "/repo", 1, 0, scratch=scratch, state="running"))
    if served:
        machine.store.redis.set(machine.store.key(slug, SERVED_KEY), "1")
    return machine.saved(slug)


def _own(folder: Path) -> dict[str, Any]:
    return {
        "folder": str(folder),
        "address": "http://127.0.0.1:9871",
        "hosted": "",
        "database": None,
        "writer": "refused",
    }


@pytest.mark.feature("proof-commands-own-ledger")
@EACH
@pytest.mark.parametrize("inherited", [{}, LIVE], ids=["env files name it", "the shell names it too"])
def test_a_command_on_a_proof_opens_the_ledger_folder_of_the_proof(
    tmp_path: Path, machine: Machine, command: list[str], inherited: dict[str, str]
) -> None:
    _made(machine)
    folder = tmp_path / "own-ledger"
    named = {**inherited, "LEDGER_DIR": str(folder), "LEDGER_PORT": "9871"}
    assert machine.run(PROOF, command, named) == 0
    assert machine.looks == [(what, _own(folder)) for what in READS[" ".join(command)]]


@pytest.mark.feature("proof-commands-own-ledger")
@EACH
@pytest.mark.parametrize("kind", ["real swarm", "made on the shared ledger", "made by the controller", "says served"])
def test_a_command_on_every_other_swarm_opens_the_live_ledger(machine: Machine, command: list[str], kind: str) -> None:
    slug = NORMAL if kind == "real swarm" else PROOF
    _made(machine, slug, kind in ("made by the controller", "says served"), kind == "made by the controller")
    assert machine.run(slug, command, {**LIVE, **({SETTING: "served"} if kind == "says served" else {})}) == 0
    assert [what for what, _ in machine.looks] == READS[" ".join(command)]
    for _, look in machine.looks:
        assert (look["address"], look["hosted"], look["database"]) == (LIVE_URL, LIVE_URL, LIVE_DATABASE)
        assert look["writer"] == "asked"


@pytest.mark.feature("proof-commands-own-ledger")
@EACH
@pytest.mark.parametrize("named", ["nothing", "shared folder", "folder of the env files"])
def test_a_command_on_a_proof_that_names_no_ledger_refuses_and_changes_nothing(
    tmp_path: Path, machine: Machine, capsys: pytest.CaptureFixture[str], command: list[str], named: str
) -> None:
    _made(machine)
    shared = {"LEDGER_DIR": str(tmp_path / "machine" / "development-ledger")}
    filed = f"LEDGER_DIR={tmp_path / 'kept-ledger'}\n" if named == "folder of the env files" else ""
    assert machine.run(PROOF, command, {**LIVE, **(shared if named == "shared folder" else {})}, filed) == 1
    said = capsys.readouterr().err
    assert PROOF in said and "LEDGER_DIR" in said and f"{SETTING}=served" in said
    assert LIVE_URL not in said and LIVE_DATABASE not in said
    assert (machine.looks, machine.shared) == ([], [])
    assert machine.store.config(PROOF).state == "running"


@pytest.mark.feature("proof-commands-own-ledger")
def test_the_note_of_a_master_that_stops_a_proof_now_goes_to_the_ledger_of_the_proof(
    tmp_path: Path, machine: Machine
) -> None:
    _made(machine)
    machine.store.create(SwarmConfig(NORMAL, "/repo", 1, 0))
    name = machine.store.next_name(NORMAL, MASTER)
    machine.store.put_agent(NORMAL, AgentRecord(name, MASTER, MASTER, pane_id="w1:m1", started_at=5))
    named = {**LIVE, "LEDGER_DIR": str(tmp_path / "own-ledger"), "LEDGER_PORT": "9871", "AGENTIHOOKS_AGENT_NAME": name}
    assert machine.run(PROOF, ["stop", "--now"], named) == 0
    assert machine.looks[0][0] == "notice"
    assert [look for _, look in machine.looks] == [_own(tmp_path / "own-ledger")] * len(machine.looks)


@pytest.mark.feature("proof-commands-own-ledger")
@pytest.mark.parametrize(
    ("command", "worked"),
    [
        (["start"], ["machine services", "seat crons"]),
        (["stop"], ["seat crons"]),
        (["stop", "--now"], ["seat crons"]),
        (["close"], ["seat crons"]),
        (["reopen"], ["machine services"]),
    ],
    ids=["start", "stop", "stop --now", "close", "reopen"],
)
def test_what_a_command_does_for_the_whole_computer_keeps_the_settings_of_the_shell(
    tmp_path: Path, machine: Machine, command: list[str], worked: list[str]
) -> None:
    _made(machine)
    named = {**LIVE, "AGENTIHOOKS_DEPLOYMENT": "distributed", "LEDGER_DIR": str(tmp_path / "own-ledger")}
    assert machine.run(PROOF, command, named) == 0
    assert [what for what, _ in machine.shared] == worked
    for _, environ in machine.shared:
        assert {name: environ.get(name) for name in named} == named
        assert SETTING not in environ and "AGENTIHOOKS_SWARM" not in environ


@pytest.mark.feature("proof-commands-own-ledger")
def test_the_settings_of_the_proof_return_after_the_work_for_the_whole_computer_failed(
    tmp_path: Path, machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: object) -> None:
        raise SwarmError("no crons here")

    _made(machine)
    monkeypatch.setattr(cli.seat_crons, "on_stop", broken)
    left: dict[str, str] = {}
    monkeypatch.setattr(cli, "failed", lambda *_: left.update(os.environ) or 1)
    assert machine.run(PROOF, ["stop"], {**LIVE, "LEDGER_DIR": str(tmp_path / "own-ledger")}) == 1
    assert (left["LEDGER_DIR"], left[SETTING]) == (str(tmp_path / "own-ledger"), "own")


@pytest.mark.feature("proof-commands-own-ledger")
@pytest.mark.parametrize("given", [False, True], ids=["newest snapshot", "a named snapshot"])
@pytest.mark.parametrize("kind", ["own", "made on the shared ledger", "made by the controller"])
def test_a_restore_of_a_proof_whose_store_is_lost_reads_its_kind_from_the_snapshot(
    tmp_path: Path, machine: Machine, kind: str, given: bool
) -> None:
    saved = _made(machine, PROOF, kind != "made on the shared ledger", kind == "made by the controller")
    command = ["restore"]
    if given:
        command += ["--from", str(saved.rename(tmp_path / "kept.json"))]
    machine.store.redis.flushall()
    named = {**LIVE, **({"LEDGER_DIR": str(tmp_path / "own-ledger"), "LEDGER_PORT": "9871"} if kind == "own" else {})}
    assert machine.run(PROOF, command, named) == 0
    assert [what for what, _ in machine.looks] == READS["restore"]
    opened = _own(tmp_path / "own-ledger")["address"] if kind == "own" else LIVE_URL
    assert {look["address"] for _, look in machine.looks} == {opened}


@pytest.mark.feature("proof-commands-own-ledger")
def test_a_restore_of_a_lost_proof_that_names_no_ledger_is_refused_and_writes_nothing(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    _made(machine)
    machine.store.redis.flushall()
    assert machine.run(PROOF, ["restore"], LIVE) == 1
    assert "LEDGER_DIR" in capsys.readouterr().err
    assert (machine.looks, machine.store.slugs()) == ([], [])


@pytest.mark.feature("proof-commands-own-ledger")
@pytest.mark.parametrize("half", [True, False], ids=["restored part way", "never made"])
def test_a_start_of_a_proof_with_no_config_says_why_and_reads_no_ledger(
    machine: Machine, capsys: pytest.CaptureFixture[str], half: bool
) -> None:
    if half:
        machine.store.redis.set(machine.store.key(PROOF, restore_parts.UNFINISHED), "")
    assert machine.run(PROOF, ["start"], LIVE) == 1
    expected = restore_parts.HALF.format(slug=PROOF, source="") if half else f"no swarm {PROOF}"
    assert expected in capsys.readouterr().err
    assert machine.looks == []


class _Unready:
    def __init__(self) -> None:
        self.state = lambda slug, environ: "live"

    def migrate(self, *_: object) -> None:
        raise SystemExit("the ledger service is away")


@pytest.mark.feature("proof-commands-own-ledger")
def test_a_proof_of_the_controller_is_marked_before_a_step_that_can_fail() -> None:
    store = RedisStore(StoreDouble())
    asked = {"agent": "engineer@323133-1068", "task": "t351", "parent": "external-parent"}
    environ = {"AGENTIHOOKS_CONTROL_PROOF": json.dumps(asked), "AGENTIHOOKS_LAUNCH_PROJECTS": "github.com/a/b"}
    ledger: Any = _Unready()
    with pytest.raises(SwarmError):
        proof_swarm.reconcile(environ, store, PROOF, ledger)
    assert store.redis.exists(store.key(PROOF, SERVED_KEY))


def _asked(action: Any) -> str:
    return str(next(iter(action.choices))) if action.choices else "1"


def _lines(parser: argparse.ArgumentParser) -> Iterator[list[str]]:
    """Every command line of a parser with only what it demands, its subcommands spelled out."""
    said: list[str] = []
    nested: dict[str, argparse.ArgumentParser] = {}
    required = {
        vars(group)["_group_actions"][0]
        for group in vars(parser)["_mutually_exclusive_groups"]
        if group.required
    }
    for action in vars(parser)["_actions"]:
        if isinstance(action.choices, dict):
            nested = action.choices
        elif action.option_strings:
            if action.required or action in required:
                said.append(action.option_strings[0])
                if action.nargs != 0:
                    said.append(_asked(action))
        elif action.nargs not in ("?", "*"):
            said.append(_asked(action))
    if not nested:
        yield said
    for name, inner in nested.items():
        yield from ([*said, name, *rest] for rest in _lines(inner))


EVERY = [line[1:] for line in _lines(cli.build_parser())]
SETTLED = [line for line in EVERY if line[0] not in ("tick", "remove", "proof-control")]
WALK = pytest.mark.parametrize("command", SETTLED, ids=[" ".join(line) for line in SETTLED])


@pytest.fixture
def begun(machine: Machine, monkeypatch: pytest.MonkeyPatch) -> Machine:
    """A machine where the work of a command is only a look at the ledger in force as it begins."""
    parse = cli.build_parser().parse_args

    def parse_args(argv: list[str]) -> argparse.Namespace:
        args = parse(argv)
        args.handler = machine.ledger("begins")
        return args

    monkeypatch.setattr(cli, "build_parser", lambda: argparse.Namespace(parse_args=parse_args))
    return machine


@pytest.mark.feature("proof-commands-own-ledger")
@WALK
def test_every_command_of_the_parser_begins_on_the_ledger_of_the_proof(
    tmp_path: Path, begun: Machine, command: list[str]
) -> None:
    _made(begun)
    folder = tmp_path / "own-ledger"
    assert begun.run(PROOF, command, {**LIVE, "LEDGER_DIR": str(folder), "LEDGER_PORT": "9871"}) == 0
    assert begun.looks[0] == ("begins", _own(folder))
    assert [look for _, look in begun.looks] == [_own(folder)] * len(begun.looks)


@pytest.mark.feature("proof-commands-own-ledger")
@WALK
def test_no_command_of_the_parser_begins_on_a_proof_that_names_no_ledger(
    begun: Machine, capsys: pytest.CaptureFixture[str], command: list[str]
) -> None:
    _made(begun)
    assert begun.run(PROOF, command, LIVE) == 1
    assert "LEDGER_DIR" in capsys.readouterr().err
    assert begun.looks == []


@pytest.mark.feature("proof-commands-own-ledger")
@pytest.mark.parametrize("command", EVERY, ids=[" ".join(line) for line in EVERY])
def test_every_command_of_the_parser_begins_on_the_live_ledger_for_a_real_swarm(
    begun: Machine, command: list[str]
) -> None:
    _made(begun, NORMAL, scratch=False)
    assert begun.run(NORMAL, command, LIVE) == 0
    assert begun.looks[0][0] == "begins"
    assert {look["address"] for _, look in begun.looks} == {LIVE_URL}


@pytest.mark.feature("proof-commands-own-ledger")
@pytest.mark.parametrize("half", [False, True], ids=["whole", "restored part way"])
def test_a_removal_of_a_proof_opens_no_ledger(machine: Machine, half: bool) -> None:
    if half:
        machine.store.redis.set(machine.store.key(PROOF, restore_parts.UNFINISHED), "")
    else:
        _made(machine)
    assert machine.run(PROOF, ["remove"], LIVE) == 0
    assert (machine.looks, machine.store.slugs()) == ([], [])


@pytest.mark.feature("proof-commands-own-ledger")
@pytest.mark.parametrize("known", [True, False], ids=["in this store", "in another store"])
def test_the_control_of_a_proof_keeps_the_swarm_and_the_ledger_of_the_engineer_who_made_it(
    machine: Machine, monkeypatch: pytest.MonkeyPatch, known: bool
) -> None:
    if known:
        _made(machine, served=True)
    monkeypatch.setattr(cli, "cmd_proof_control", machine.services("control"))
    named = {**LIVE, "AGENTIHOOKS_SWARM": NORMAL, "AGENTIHOOKS_AGENT_NAME": "engineer@323133-1068"}
    assert machine.run(PROOF, ["proof-control", "--request", "asked.json"], named) == 0
    [(_, environ)] = machine.shared
    assert {name: environ.get(name) for name in named} == named


@pytest.mark.feature("proof-commands-own-ledger")
def test_the_control_of_a_proof_that_brings_its_own_ledger_is_refused(
    tmp_path: Path, machine: Machine, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _made(machine)
    monkeypatch.setattr(cli, "cmd_proof_control", machine.services("control"))
    named = {**LIVE, "LEDGER_DIR": str(tmp_path / "own-ledger"), "AGENTIHOOKS_SWARM": NORMAL}
    assert machine.run(PROOF, ["proof-control", "--request", "asked.json"], named) == 1
    assert "brings its own ledger" in capsys.readouterr().err
    assert machine.shared == []


@pytest.mark.feature("proof-commands-own-ledger")
@pytest.mark.parametrize("command", [["reopen"], ["take-master"], ["master", "up"]], ids=" ".join)
@pytest.mark.parametrize("kind", ["own", "made on the shared ledger", "made by the controller"])
def test_a_command_that_brings_a_lost_proof_back_reads_its_kind_from_the_snapshot(
    tmp_path: Path, begun: Machine, command: list[str], kind: str
) -> None:
    _made(begun, PROOF, kind != "made on the shared ledger", kind == "made by the controller")
    begun.store.redis.flushall()
    named = {**LIVE, **({"LEDGER_DIR": str(tmp_path / "own-ledger"), "LEDGER_PORT": "9871"} if kind == "own" else {})}
    begun.run(PROOF, command, named)
    assert begun.looks[0][0] == "begins"
    assert begun.looks[0][1]["address"] == ("http://127.0.0.1:9871" if kind == "own" else LIVE_URL)


@pytest.mark.feature("proof-commands-own-ledger")
def test_a_reopen_of_a_lost_proof_brings_it_back_on_its_own_ledger(tmp_path: Path, machine: Machine) -> None:
    _made(machine)
    machine.store.redis.flushall()
    named = {**LIVE, "LEDGER_DIR": str(tmp_path / "own-ledger"), "LEDGER_PORT": "9871"}
    assert machine.run(PROOF, ["reopen"], named) == 0
    assert machine.looks == [(what, _own(tmp_path / "own-ledger")) for what in READS["reopen"]]
    assert machine.store.config(PROOF).state == "running"


@pytest.mark.feature("proof-commands-own-ledger")
@pytest.mark.parametrize("own", [True, False], ids=["own", "shared"])
def test_a_proof_is_created_on_the_ledger_folder_in_force(tmp_path: Path, begun: Machine, own: bool) -> None:
    folder = tmp_path / "own-ledger" if own else Path.home() / "development-ledger"
    named = {**LIVE, "LEDGER_DIR": str(folder), "LEDGER_PORT": "9871"}
    assert begun.run(PROOF, ["create", "--repo", str(tmp_path)], named) == 0
    assert [look["address"] for _, look in begun.looks] == ["http://127.0.0.1:9871" if own else LIVE_URL]


@dataclass
class _Seated:
    master: str = "master@323133-9"


@pytest.mark.feature("proof-commands-own-ledger")
@pytest.mark.parametrize("command", [["take-master"], ["master", "up", "--new"]], ids=["take-master", "master up"])
def test_seating_the_master_of_a_stopped_proof_starts_the_services_with_the_settings_of_the_shell(
    tmp_path: Path, machine: Machine, monkeypatch: pytest.MonkeyPatch, command: list[str]
) -> None:
    def ends_here(*_: object) -> None:
        raise SwarmError("the services were asked for")

    _made(machine)
    machine.store.update(PROOF, state="stopped")
    record = AgentRecord("master@323133-9", MASTER, MASTER)
    monkeypatch.setattr(cli.take_master, "take", machine.ledger("seat", (record, None)))
    monkeypatch.setattr(cli.master_launch, "up", machine.ledger("seat", _Seated()))
    monkeypatch.setattr(cli, "primed", ends_here)
    folder = tmp_path / "own-ledger"
    machine.run(PROOF, command, {**LIVE, "LEDGER_DIR": str(folder), "LEDGER_PORT": "9871"})
    assert {look["address"] for _, look in machine.looks} == {"http://127.0.0.1:9871"}
    assert [what for what, _ in machine.shared] == ["machine services"]
    assert machine.shared[0][1]["LEDGER_URL"] == LIVE_URL
    assert SETTING not in machine.shared[0][1]


@pytest.mark.feature("proof-commands-own-ledger")
@pytest.mark.parametrize("told", ["by the shell", "by the session record"])
def test_a_session_of_another_swarm_does_not_become_the_operator_on_a_proof(
    tmp_path: Path, machine: Machine, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], told: str
) -> None:
    def recorded(_: int) -> str:
        return NORMAL

    def unnamed(_: int) -> str:
        return ""

    _made(machine)
    named = {**LIVE, "LEDGER_DIR": str(tmp_path / "own-ledger")}
    if told == "by the shell":
        named["AGENTIHOOKS_SWARM"] = NORMAL
    else:
        monkeypatch.setattr(account_sessions, "agent_pid", lambda: 1)
        monkeypatch.setattr(broadcast, "session_name", unnamed)
        monkeypatch.setattr(broadcast, "session_swarm", recorded)
    assert machine.run(PROOF, ["reindex"], named) == 1
    assert "master or operator" in capsys.readouterr().err
