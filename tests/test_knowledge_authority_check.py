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
from scripts.inbox.seats import SwarmCulture
from scripts.swarm import cli
from scripts.swarm.store import MASTER, SLAVE, RedisStore, SwarmError

pytestmark = pytest.mark.unit

PARTS = ("promote to canon", "retire", "culture set", "culture add", "learned canon", "demote", "culture remove")
STORE = "the store's culture write holds its authority"
HELD = [*(f"the {part} command holds its authority" for part in PARTS), STORE]
WORKER, STRANGER = "the refusal of a worker", "the refusal of an unknown caller"
WRITE, AIDE = "the master's write", "the slave's write"
TURNED = (WORKER, STRANGER, "the refusal of no caller")
LET = ("the operator's write", WRITE, AIDE)
Lanes = frozenset[str]
Check = Callable[[Any, argparse.Namespace, str, Lanes], str]


def _lines(capsys: pytest.CaptureFixture[str]) -> list[str]:
    return capsys.readouterr().out.splitlines()


def _failing(what: str, parts: tuple[int, ...] = (0, 1, 2, 3, 5, 6)) -> list[str]:
    commands = (f"FAIL: the {part} command lacks {what}" if at in parts else HELD[at] for at, part in enumerate(PARTS))
    return [*commands, STORE]


def _store_failing(whats: tuple[str, ...], actions: tuple[str, ...] = ("set", "add", "remove")) -> list[str]:
    lacks = " and ".join(f"{what} on {action}" for action in actions for what in whats)
    return [*HELD[:-1], f"FAIL: the store's culture write lacks {lacks}"]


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


@pytest.mark.feature("culture-write-authority")
def test_a_store_check_that_lets_everyone_through_fails_the_store_write_by_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def everyone(self: Any, slug: str, by: str) -> None:
        return None

    monkeypatch.setattr(RedisStore, "culture_writer", everyone)

    assert check.main() == 1
    assert _lines(capsys) == _store_failing(TURNED)


@pytest.mark.feature("culture-write-authority")
def test_a_store_check_that_refuses_everyone_fails_the_store_write_by_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def nobody(self: Any, slug: str, by: str) -> None:
        raise SwarmError(cli.ONLY_MASTER_CULTURE)

    monkeypatch.setattr(RedisStore, "culture_writer", nobody)

    assert check.main() == 1
    assert _lines(capsys) == _store_failing(LET)


@pytest.mark.feature("culture-write-authority")
def test_a_culture_that_writes_before_it_asks_fails_the_store_write_by_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def early(self: Any, slug: str, text: str, *, by: str = "") -> None:
        self.redis.set(self.key(slug), text)

    monkeypatch.setattr(SwarmCulture, "set", early)

    assert check.main() == 1
    assert _lines(capsys) == _store_failing(TURNED, ("set",))


@pytest.mark.feature("culture-write-authority")
def test_a_store_that_builds_its_culture_with_no_check_fails_the_store_write_by_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    built = RedisStore.__init__

    def unchecked(self: Any, redis: Any) -> None:
        built(self, redis)
        self.culture = SwarmCulture(redis)

    monkeypatch.setattr(RedisStore, "__init__", unchecked)

    assert check.main() == 1
    assert _lines(capsys) == _store_failing(TURNED)


@pytest.mark.feature("seat-knowledge-authority")
@pytest.mark.parametrize(
    "allowed,what,canon_what",
    [
        (_everyone, f"{WORKER} and {STRANGER}", f"{WORKER} and {STRANGER} and the refusal of the slave"),
        (_known_workers_only, STRANGER, STRANGER),
        (_masters_only, AIDE, ""),
        (_nobody, f"{WRITE} and {AIDE}", WRITE),
        (_other_words, f"{WORKER} and {STRANGER}", f"{WORKER} and {STRANGER} and the refusal of the slave"),
    ],
    ids=["everyone allowed", "unknown callers allowed", "the slave refused", "nobody allowed", "another refusal"],
)
def test_an_authority_check_that_misjudges_a_caller_fails_every_command_by_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], allowed: Check, what: str, canon_what: str
) -> None:
    monkeypatch.setattr(cli, "_master_or_operator", allowed)
    expected = _failing(what)
    expected[0] = f"FAIL: the promote to canon command lacks {canon_what}" if canon_what else HELD[0]

    assert check.main() == 1
    assert _lines(capsys) == expected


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
    assert _lines(capsys) == _failing(what, (1, 2, 3, 4, 5, 6))


@pytest.mark.feature("seat-knowledge-authority")
def test_every_culture_action_that_writes_is_graded() -> None:
    from scripts.swarm import cli_parser

    def choices(parser: argparse.ArgumentParser) -> dict[str, argparse.ArgumentParser]:
        return next(action.choices for action in parser._actions if isinstance(action, argparse._SubParsersAction))

    culture = choices(choices(cli_parser.build_parser())["culture"])
    graded = {fields["action"] for _, handler, _, _, fields in check.COMMANDS if handler == "culture"}

    assert set(culture) - {"show", "check"} == graded == {"set", "add", "remove"}
    assert culture["check"].get_default("handler").__name__ == "check"


@pytest.mark.feature("culture-remove-authority")
def test_a_culture_remove_command_open_to_a_worker_fails_by_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.swarm import instruction_cli

    real = cli.cmd_culture

    def culture(store: Any, args: argparse.Namespace) -> None:
        if args.action == "remove":
            instruction_cli.culture(store, args, cli._read, args.name)
            return
        real(store, args)

    monkeypatch.setattr(cli, "cmd_culture", culture)

    assert check.main() == 1
    assert _lines(capsys) == _failing(f"{WORKER} and {STRANGER}", (6,))


@pytest.mark.feature("culture-remove-authority")
def test_a_store_culture_remove_with_no_check_fails_the_store_write_by_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def unchecked(self: Any, slug: str, number: int, *, by: str = "") -> str:
        return self.get(slug)

    monkeypatch.setattr(SwarmCulture, "remove", unchecked)

    assert check.main() == 1
    assert _lines(capsys) == _store_failing(TURNED, ("remove",))


@pytest.mark.feature("seat-knowledge-authority")
@pytest.mark.parametrize(
    "handler,write,parts",
    [
        ("cmd_promote", lambda store: store.memory.promote(), (0,)),
        ("cmd_retire", lambda store: store.memory.retire(), (1,)),
        ("cmd_culture", lambda store: store.culture.add(), (2, 3, 6)),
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
    missing = f"{WORKER} and {STRANGER} and {WRITE} and {AIDE}"
    if handler == "cmd_promote":
        missing = f"{WORKER} and {STRANGER} and the refusal of the slave and {WRITE}"
    assert _lines(capsys) == _failing(missing, parts)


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
    assert _lines(capsys) == _failing(f"{WORKER} and {STRANGER}", (2, 3, 6))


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
    expected = _failing(f"{WORKER} and {STRANGER}") if open_to_all else HELD
    if open_to_all:
        expected[0] = f"FAIL: the promote to canon command lacks {WORKER} and {STRANGER} and the refusal of the slave"
    assert _lines(capsys) == expected


@pytest.mark.feature("culture-write-authority")
def test_a_culture_write_that_neither_refuses_nor_asks_redis_is_called_silent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def nothing(self: Any, slug: str, text: str, *, by: str = "") -> None:
        return None

    monkeypatch.setattr(SwarmCulture, "set", nothing)

    assert check._written("set", check.LEAD) == "silent"


def _asking(action: str, asked: list[tuple[str, str, str, str]]) -> Callable[..., Any]:
    real = getattr(SwarmCulture, action)

    def spied(self: Any, slug: str, text: str, *given: Any, by: str = "", **more: Any) -> Any:
        asked.append((action, slug, text, by))
        return real(self, slug, text, *given, by=by, **more)

    return spied


@pytest.mark.feature("culture-write-authority")
def test_the_store_write_asks_each_caller_with_the_fixed_swarm_and_text(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[tuple[str, str, str, str]] = []
    for action in ("set", "add"):
        monkeypatch.setattr(SwarmCulture, action, _asking(action, asked))
    turned, let = (check.WORKER, check.STRANGER, ""), ("operator", check.LEAD, check.AIDE)

    assert check._store_write() == STORE
    assert asked == [
        (action, check.SLUG, "say it plainly", caller)
        for callers in (turned, let)
        for action in ("set", "add")
        for caller in callers
    ]
