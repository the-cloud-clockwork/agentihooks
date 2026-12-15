"""Live check of the seat knowledge authority feature: promoting a learned note to canon, retiring a note, demoting
a note, setting, adding to or removing from the swarm culture and writing a canon note are refused for a worker and for a caller
the swarm does not know before anything is written or printed, and run for the master and for its slave. The store's
own culture write refuses a worker, an unknown caller and no caller before the write begins, and lets the operator,
the master and the slave reach it. It prints one line per command and one for the store's write, reads the null device
as the culture file and the local correction index, and writes nothing."""

import argparse
import contextlib
import io
import os
import sys
from types import SimpleNamespace
from typing import Any

from scripts.swarm import cli, learned_cli
from scripts.swarm.store import MASTER, ONLY_MASTER_CULTURE, SLAVE, RedisStore, SwarmError

SLUG = "sw"
LEAD = "master@a1b2c3-0001"
AIDE = "slave@a1b2c3-0001"
WORKER = "engineer@a1b2c3-0001"
STRANGER = "engineer@unknown-0001"
ROSTER = {
    SLUG: [
        SimpleNamespace(name=LEAD, lane=MASTER, seat=f"master@{SLUG}", state="working"),
        SimpleNamespace(name=AIDE, lane=SLAVE, seat=f"slave@{SLUG}", state="working"),
        SimpleNamespace(name=WORKER, lane="eng", seat=f"eng-1@{SLUG}", state="working"),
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
    (
        "culture remove",
        "culture",
        cli.ONLY_MASTER_CULTURE,
        cli.ONLY_MASTER_CULTURE,
        {"action": "remove", "number": 1},
    ),
)
REFUSED = ("the refusal of a worker", "the refusal of an unknown caller")
WRITES = ((LEAD, "the master's write"), (AIDE, "the slave's write"))
HELD = "the {part} command holds its authority"
LACKS = "FAIL: the {part} command lacks {what}"
ACTIONS = ("set", "add", "remove")
WRITTEN: dict[str, str | int] = {"set": "say it plainly", "add": "say it plainly", "remove": 1}
TURNED = ((WORKER, REFUSED[0]), (STRANGER, REFUSED[1]), ("", "the refusal of no caller"))
ADMITTED = (("operator", "the operator's write"), *WRITES)
STORE_HELD = "the store's culture write holds its authority"
STORE_LACKS = "FAIL: the store's culture write lacks {what}"


class _Store:
    """A swarm of one master, its slave and one engineer whose seat memory and culture count the writes asked."""

    def __init__(self) -> None:
        self.writes = 0
        self.memory = SimpleNamespace(promote=self._wrote, retire=self._wrote, learn=self._wrote, demote=self._demoted)
        self.culture = SimpleNamespace(set=self._set, add=self._wrote, remove=self._wrote)
        self.names = SimpleNamespace(resolve=str)

    def config(self, slug: str) -> None:
        return None

    def agents(self, slug: str) -> list[Any]:
        return ROSTER[slug]

    def _wrote(self, *given: Any, **fields: Any) -> dict[str, str]:
        self.writes += 1
        return ENTRY

    def _set(self, *given: Any, **fields: Any) -> list[Any]:
        self._wrote()
        return []

    def _demoted(self, *given: Any, **fields: Any) -> dict[str, Any]:
        self._wrote()
        return {"demotions": [{}]}


class _Reached(Exception):
    """Redis was asked for more than the swarm index: the culture's write began."""


class _Redis:
    """A Redis that holds the swarm index the store reads and ends every other command at its first use, so a
    culture that reaches past the index was let through."""

    def __init__(self, slugs: set[str]) -> None:
        self.slugs = slugs

    def smembers(self, key: str) -> set[str]:
        return self.slugs

    def __getattr__(self, name: str) -> Any:
        raise _Reached


def _written(action: str, caller: str) -> str:
    """How the culture the swarm store builds answers this caller's write: its refusal, or `reached` once it asks
    Redis for more than the swarm index. The store is the real one, seated with the roster through its registry."""
    store: Any = RedisStore(_Redis(set(ROSTER)))
    store.execution_registry = SimpleNamespace(agents=ROSTER.__getitem__)
    try:
        getattr(store.culture, action)(SLUG, WRITTEN[action], by=caller)
    except SwarmError as exc:
        return str(exc)
    except _Reached:
        return "reached"
    return "silent"


def _store_write() -> str:
    """The store's culture write: a worker, an unknown caller and no caller are refused before the write begins,
    and the operator, the master and the slave reach it, for set, add and remove."""
    asked = [(action, caller, what, ONLY_MASTER_CULTURE) for action in ACTIONS for caller, what in TURNED]
    asked += [(action, caller, what, "reached") for action in ACTIONS for caller, what in ADMITTED]
    missing = [f"{what} on {action}" for action, caller, what, answer in asked if _written(action, caller) != answer]
    return STORE_LACKS.format(what=" and ".join(missing)) if missing else STORE_HELD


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
    """Check caller refusals before writes and the permitted master and slave writes."""
    refusals = ((WORKER, message, REFUSED[0]), (STRANGER, unknown, REFUSED[1]))
    writes = WRITES
    if handler == "promote":
        refusals += ((AIDE, message, "the refusal of the slave"),)
        writes = WRITES[:1]
    missing = [what for caller, said, what in refusals if _answer(handler, caller, fields) != (said, 0, False)]
    missing += [what for caller, what in writes if _answer(handler, caller, fields) != ("", 1, True)]
    return LACKS.format(part=part, what=" and ".join(missing)) if missing else HELD.format(part=part)


def lines() -> list[str]:
    """Report each command authority check and the store culture write check."""
    return [*(_command(*command) for command in COMMANDS), _store_write()]


def main() -> int:
    found = lines()
    for line in found:
        print(line)
    return int(any(line.startswith("FAIL: ") for line in found))


if __name__ == "__main__":
    sys.exit(main())
