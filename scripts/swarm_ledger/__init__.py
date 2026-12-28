"""Swarm ledger: a live plan page an operator and a crew of agents share. Standard library only."""

import importlib
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOLS = {
    "new": ("scripts.swarm_ledger.new_ledger", []),
    "storage": ("scripts.swarm_ledger.storage_migration.__main__", []),
    "serve": ("scripts.swarm_ledger.ledger_server", []),
    "watch": ("scripts.swarm_ledger.watch_ledger", []),
    "chat": ("scripts.swarm_ledger.chat_ledger", []),
    "proof": ("scripts.swarm_ledger.proof_ledger", []),
    "time-writes": ("scripts.swarm_ledger.write_timing", []),
    "writer": ("scripts.swarm_ledger.warm_writer", []),
}


def run(argv: list[str], prog: str = "ledger") -> object:
    """Dispatch a ``ledger`` or ``api`` subcommand to its module, under the invoked program name."""
    from scripts.swarm_ledger import composition

    composition.wire()
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    known = bool(argv) and argv[0] in TOOLS
    module, prefix = TOOLS[argv[0]] if known else ("scripts.swarm_ledger.ledger", [])
    saved = sys.argv
    sys.argv = [
        f"agentihooks {prog} {argv[0]}" if known else f"agentihooks {prog}",
        *prefix,
        *(argv[1:] if known else argv),
    ]
    try:
        return importlib.import_module(module).main()
    finally:
        sys.argv = saved
