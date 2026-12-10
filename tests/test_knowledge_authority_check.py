"""The live check of the seat knowledge authority feature over the shipped scripts.swarm.cli handlers and over
handlers that drop a refusal, the master's write or the order of the two."""

import argparse
import contextlib
import io
import runpy
from collections.abc import Callable
from typing import Any

import pytest

from scripts.feature_checks import knowledge_authority as check
from scripts.swarm import cli
from scripts.swarm.store import MASTER, SwarmError

pytestmark = pytest.mark.unit

PARTS = ("promote to canon", "retire", "culture set", "culture add")
HELD = [f"the {part} command holds its authority" for part in PARTS]
WORKER, STRANGER, WRITE = "the refusal of a worker", "the refusal of an unknown caller", "the master's write"
Check = Callable[[Any, argparse.Namespace, str], str]


def _lines(capsys: pytest.CaptureFixture[str]) -> list[str]:
    return capsys.readouterr().out.splitlines()


def _failing(what: str, parts: tuple[int, ...] = (0, 1, 2, 3)) -> list[str]:
    return [f"FAIL: the {part} command lacks {what}" if at in parts else HELD[at] for at, part in enumerate(PARTS)]


def _everyone(store: Any, args: argparse.Namespace, message: str) -> str:
    return args.name


def _known_workers_only(store: Any, args: argparse.Namespace, message: str) -> str:
    agent = next((agent for agent in store.agents(args.slug) if agent.name == args.name), None)
    if agent is not None and agent.lane != MASTER:
        raise SwarmError(message)
    return args.name


def _nobody(store: Any, args: argparse.Namespace, message: str) -> str:
    raise SwarmError(message)


def _other_words(store: Any, args: argparse.Namespace, message: str) -> str:
    if args.name != check.LEAD:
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
        (_nobody, WRITE),
        (_other_words, f"{WORKER} and {STRANGER}"),
    ],
    ids=["everyone allowed", "unknown callers allowed", "nobody allowed", "another refusal"],
)
def test_an_authority_check_that_misjudges_a_caller_fails_every_command_by_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], allowed: Check, what: str
) -> None:
    monkeypatch.setattr(cli, "_master_or_operator", allowed)

    assert check.main() == 1
    assert _lines(capsys) == _failing(what)


@pytest.mark.feature("seat-knowledge-authority")
@pytest.mark.parametrize(
    "handler,write,parts",
    [
        ("cmd_promote", lambda store: store.memory.promote(), (0,)),
        ("cmd_retire", lambda store: store.memory.retire(), (1,)),
        ("cmd_culture", lambda store: store.culture.add(), (2, 3)),
    ],
    ids=["promote", "retire", "culture"],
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
    assert _lines(capsys) == _failing(f"{WORKER} and {STRANGER} and {WRITE}", parts)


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
    assert _lines(capsys) == _failing(WRITE, (0,))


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
