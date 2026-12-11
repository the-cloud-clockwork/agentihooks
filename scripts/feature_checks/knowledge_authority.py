"""Live check of the seat knowledge authority feature: promoting a learned note to canon, retiring a note, demoting
a note, setting or adding to the swarm culture and writing a canon note are refused for a worker and for a caller
the swarm does not know before anything is written or printed, and run for the master and for its slave. It prints
one line per command, reads the null device as the culture file and the local correction index, and writes
nothing."""

import argparse
import contextlib
import io
import os
import sys
from types import SimpleNamespace
from typing import Any

from scripts.swarm import cli, learned_cli
from scripts.swarm.store import MASTER, SLAVE, SwarmError

SLUG = "sw"
LEAD = "master@a1b2c3-0001"
AIDE = "slave@a1b2c3-0001"
WORKER = "engineer@a1b2c3-0001"
STRANGER = "engineer@unknown-0001"
ROSTER = {
    SLUG: [
        SimpleNamespace(name=LEAD, lane=MASTER, seat=f"master@{SLUG}"),
        SimpleNamespace(name=AIDE, lane=SLAVE, seat=f"slave@{SLUG}"),
        SimpleNamespace(name=WORKER, lane="eng", seat=f"eng-1@{SLUG}"),
    ]
}
WORDS = 'the operator typed: "caps stay at four"'
NOTE = {"seat": "eng-1", "number": 1}
RAISED = {**NOTE, "maturity": "canon", "reason": "kept", "warrant": WORDS}
ENTRY = {"maturity": "canon"}
LAW = {"text": "caps stay at four because the operator said so", "maturity": "canon", "warrant": WORDS}
LISTED = {"prune": False, "all": False, "retired": False}
OUTSIDE = f"{STRANGER} is not an agent of swarm {SLUG}"
COMMANDS: tuple[tuple[str, str, str, str, dict[str, Any]], ...] = (
    ("promote to canon", "promote", cli.ONLY_MASTER_CANON, cli.ONLY_MASTER_CANON, RAISED),
    (
        "retire",
        "retire",
        cli.ONLY_MASTER_RETIRE,
        cli.ONLY_MASTER_RETIRE,
        {**NOTE, "reason": "stale", "successor": None},
    ),
    ("culture set", "culture", cli.ONLY_MASTER_CULTURE, cli.ONLY_MASTER_CULTURE, {"action": "set", "file": os.devnull}),
    (
        "culture add",
        "culture",
        cli.ONLY_MASTER_CULTURE,
        cli.ONLY_MASTER_CULTURE,
        {"action": "add", "text": "say it plainly"},
    ),
    ("learned canon", "learned", cli.ONLY_MASTER_CANON, OUTSIDE, {**LAW, **LISTED}),
    (
        "demote",
        "demote",
        learned_cli.ONLY_MASTER_DEMOTE,
        learned_cli.ONLY_MASTER_DEMOTE,
        {**NOTE, "maturity": "insight", "reason": "stale"},
    ),
)
REFUSED = ("the refusal of a worker", "the refusal of an unknown caller")
WRITES = ((LEAD, "the master's write"), (AIDE, "the slave's write"))
HELD = "the {part} command holds its authority"
LACKS = "FAIL: the {part} command lacks {what}"


class _Store:
    """A swarm of one master, its slave and one engineer whose seat memory and culture count the writes asked."""

    def __init__(self) -> None:
        self.writes = 0
        self.memory = SimpleNamespace(promote=self._wrote, retire=self._wrote, learn=self._wrote, demote=self._demoted)
        self.culture = SimpleNamespace(set=self._set, add=self._wrote)
        self.names = SimpleNamespace(resolve=str)

    def config(self, slug: str) -> None:
        return None

    def agents(self, slug: str) -> list[Any]:
        return ROSTER[slug]

    def _wrote(self, *given: Any, **fields: Any) -> dict[str, str]:
        self.writes += 1
        return ENTRY

    def _set(self, *given: Any) -> list[Any]:
        self._wrote()
        return []

    def _demoted(self, *given: Any, **fields: Any) -> dict[str, Any]:
        self._wrote()
        return {"maturity": "insight", "demotions": [{"from": "canon", "to": "insight"}]}


def _answer(handler: str, caller: str, fields: dict[str, Any]) -> tuple[str, int, bool]:
    """What the command answers this caller: its refusal, empty when it ran, its writes and whether it printed."""
    store = _Store()
    printed = io.StringIO()
    refused = ""
    try:
        with contextlib.redirect_stdout(printed):
            getattr(cli, f"cmd_{handler}")(store, argparse.Namespace(slug=SLUG, name=caller, **fields))
    except SwarmError as exc:
        refused = str(exc)
    return refused, store.writes, bool(printed.getvalue())


def _command(part: str, handler: str, message: str, unknown: str, fields: dict[str, Any]) -> str:
    """One command: a worker gets its refusal and an unknown caller the answer it gives one, each before any write,
    and the master and the slave each write once."""
    refusals = ((WORKER, message, REFUSED[0]), (STRANGER, unknown, REFUSED[1]))
    missing = [what for caller, said, what in refusals if _answer(handler, caller, fields) != (said, 0, False)]
    missing += [what for caller, what in WRITES if _answer(handler, caller, fields) != ("", 1, True)]
    return LACKS.format(part=part, what=" and ".join(missing)) if missing else HELD.format(part=part)


def lines() -> list[str]:
    """One line per command, failing where the command lacks a refusal, the master's write or the slave's."""
    return [_command(*command) for command in COMMANDS]


def main() -> int:
    found = lines()
    for line in found:
        print(line)
    return int(any(line.startswith("FAIL: ") for line in found))


if __name__ == "__main__":
    sys.exit(main())
