"""Live check that a comment command of the installed build, a new process with an empty home, compiles no module from
source before its first request: the worker image holds the bytecode of the standard library beside its own."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.feature_checks import hive_image_claude
from scripts.feature_checks.ledger_light_imports import COMMANDS, fresh

FIRST_REQUEST = """
import os, sys

compiled = []

def seen(event, args):
    if event == "compile" and str(args[1]).endswith(".py"):
        compiled.append(str(args[1]))
    if event == "socket.connect":
        print(json.dumps(compiled), flush=True)
        os._exit(0)

sys.addaudithook(seen)
import json

from scripts import entry

sys.argv = ["agentihooks", *sys.argv[1:]]
entry.main()
"""


def compiled(home: Path) -> list[str]:
    """The source files a comment command compiles before its first request."""
    found: list[str] = json.loads(fresh(home, FIRST_REQUEST, *COMMANDS["comment"]))
    return found


def kept() -> bool:
    """Whether the command starts from bytecode alone; CannotTell on a machine that runs no worker image."""
    from scripts.swarm.lab_start_check import CannotTell

    if not hive_image_claude.LOCK.is_file():
        raise CannotTell("cannot tell, this machine does not run the worker image")
    with TemporaryDirectory() as folder:
        return not compiled(Path(folder))
