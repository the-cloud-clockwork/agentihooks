"""The live check of the seat knowledge authority feature over the shipped scripts.swarm.cli handlers and over
handlers that drop a refusal, the master's write, the slave's write or the order of refusal and write."""

import argparse
import contextlib
import io
import runpy
from collections.abc import Callable
from typing import Any

import pytest

from scripts.feature_checks import knowledge_authority as check
from scripts.swarm import cli
from scripts.swarm.store import MASTER, SLAVE, SwarmError

pytestmark = pytest.mark.unit

PARTS = ("promote to canon", "retire", "culture set", "culture add", "learned canon", "demote")
HELD = [f"the {part} command holds its authority" for part in PARTS]
WORKER, STRANGER = "the refusal of a worker", "the refusal of an unknown caller"
WRITE, AIDE = "the master's write", "the slave's write"
Lanes = frozenset[str]
Check = Callable[[Any, argparse.Namespace, str, Lanes], str]


def _lines(capsys: pytest.CaptureFixture[str]) -> list[str]:
    return capsys.readouterr().out.splitlines()


def _failing(what: str, parts: tuple[int, ...] = (0, 1, 2, 3, 5)) -> list[str]:
    return [f"FAIL: the {part} command lacks {what}" if at in parts else HELD[at] for at, part in enumerate(PARTS)]


def _everyone(store: Any, args: argparse.Namespace, message: str, lanes: Lanes) -> str:
    return args.name


def _known_workers_only(store: Any, args: argparse.Namespace, message: str, lanes: Lanes) -> str:
    agent = next((agent for agent in store.agents(args.slug) if agent.name == args.name), None)
    if agent is not None and agent.lane not in lanes:
        raise SwarmError(message)
    return args.name


def _masters_only(store: Any, args: argparse.Namespace, message: str, lanes: Lanes) -> str:
    agent = next((agent for agent in store.agents(args.slug) if agent.name == args.name), None)
    if agent is None or agent.lane != MASTER:
        raise SwarmError(message)
    return args.name


def _nobody(store: Any, args: argparse.Namespace, message: str, lanes: Lanes) -> str:
    raise SwarmError(message)


def _other_words(store: Any, args: argparse.Namespace, message: str, lanes: Lanes) -> str:
    if args.name not in (check.LEAD, check.AIDE):
        raise SwarmError("no")
    return args.name


@pytest.mark.feature("seat-knowledge-authority")
def test_the_shipped_build_holds_every_command(capsys: pytest.CaptureFixture[str]) -> None:
    assert check.main() == 0
    assert _lines(capsys) == HELD


@pytest.mark.feature("seat-knowledge-authority")
@pytest.mark.parametrize(
    "allowed,what",
    [
        (_everyone, f"{WORKER} and {STRANGER}"),
        (_known_workers_only, STRANGER),
        (_masters_only, AIDE),
        (_nobody, f"{WRITE} and {AIDE}"),
        (_other_words, f"{WORKER} and {STRANGER}"),
    ],
    ids=["everyone allowed", "unknown callers allowed", "the slave refused", "nobody allowed", "another refusal"],
)
def test_an_authority_check_that_misjudges_a_caller_fails_every_command_by_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], allowed: Check, what: str
) -> None:
    monkeypatch.setattr(cli, "_master_or_operator", allowed)

    assert check.main() == 1
    assert _lines(capsys) == _failing(what)


@pytest.mark.feature("seat-knowledge-authority")
@pytest.mark.parametrize(
    "lanes,what",
    [(frozenset({MASTER}), AIDE), (frozenset({MASTER, SLAVE, "eng"}), WORKER)],
    ids=["the slave lane dropped", "the engineer lane let through"],
)
def test_a_changed_set_of_master_lanes_fails_every_command_by_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], lanes: Lanes, what: str
) -> None:
    monkeypatch.setattr(cli, "MASTER_LANES", lanes)

    assert check.main() == 1
    assert _lines(capsys) == _failing(what, (0, 1, 2, 3, 4, 5))


@pytest.mark.feature("seat-knowledge-authority")
def test_every_culture_action_that_writes_is_graded() -> None:
    from scripts.swarm import cli_parser

    def choices(parser: argparse.ArgumentParser) -> dict[str, argparse.ArgumentParser]:
        return next(action.choices for action in parser._actions if isinstance(action, argparse._SubParsersAction))

    culture = choices(choices(cli_parser.build_parser())["culture"])
    graded = {fields["action"] for _, handler, _, _, fields in check.COMMANDS if handler == "culture"}

    assert set(culture) - {"show"} == graded == {"set", "add"}


@pytest.mark.feature("seat-knowledge-authority")
@pytest.mark.parametrize(
    "handler,write,parts",
    [
        ("cmd_promote", lambda store: store.memory.promote(), (0,)),
        ("cmd_retire", lambda store: store.memory.retire(), (1,)),
        ("cmd_culture", lambda store: store.culture.add(), (2, 3)),
        ("cmd_learned", lambda store: store.memory.learn(), (4,)),
        ("cmd_demote", lambda store: store.memory.demote(), (5,)),
    ],
    ids=["promote", "retire", "culture", "learned", "demote"],
)
def test_a_command_that_writes_before_it_refuses_fails_by_name(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    handler: str,
    write: Callable[[Any], Any],
    parts: tuple[int, ...],
) -> None:
    real = getattr(cli, handler)

    def early(store: Any, args: argparse.Namespace) -> None:
        write(store)
        real(store, args)

    monkeypatch.setattr(cli, handler, early)

    assert check.main() == 1
    assert _lines(capsys) == _failing(f"{WORKER} and {STRANGER} and {WRITE} and {AIDE}", parts)


@pytest.mark.feature("seat-knowledge-authority")
def test_a_command_that_prints_before_it_refuses_fails_by_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real = cli.cmd_culture

    def culture(store: Any, args: argparse.Namespace) -> None:
        print("changing the culture")
        real(store, args)

    monkeypatch.setattr(cli, "cmd_culture", culture)

    assert check.main() == 1
    assert _lines(capsys) == _failing(f"{WORKER} and {STRANGER}", (2, 3))


@pytest.mark.feature("seat-knowledge-authority")
def test_a_command_that_runs_silently_for_the_master_fails_by_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real = cli.cmd_promote

    def promote(store: Any, args: argparse.Namespace) -> None:
        with contextlib.redirect_stdout(io.StringIO()):
            real(store, args)

    monkeypatch.setattr(cli, "cmd_promote", promote)

    assert check.main() == 1
    assert _lines(capsys) == _failing(f"{WRITE} and {AIDE}", (0,))


@pytest.mark.feature("seat-knowledge-authority")
@pytest.mark.parametrize("open_to_all", [False, True], ids=["shipped", "everyone allowed"])
def test_run_as_a_program_the_check_exits_with_its_status(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], open_to_all: bool
) -> None:
    if open_to_all:
        monkeypatch.setattr(cli, "_master_or_operator", _everyone)

    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(str(check.__file__), run_name="__main__")

    assert stopped.value.code == int(open_to_all)
    assert _lines(capsys) == (_failing(f"{WORKER} and {STRANGER}") if open_to_all else HELD)


@pytest.mark.feature("seat-knowledge-authority")
def test_the_fake_store_counts_a_demotion_and_answers_its_recorded_step() -> None:
    store = check._Store()

    assert store.memory.demote() == {"maturity": "insight", "demotions": [{"from": "canon", "to": "insight"}]}
    assert store.writes == 1
