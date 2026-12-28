"""Live check that the reload notice of a profile home below a long path stays within its limit and keeps its whole
instruction."""

import shlex
from pathlib import Path
from tempfile import TemporaryDirectory

LIMIT = 1_000
LONG = "a long folder name " * 10
INSTRUCTION = (
    "Read CLAUDE.md of that home again before the next change",
    "agentihooks doctrine read <id> --home <that home>",
    "agentihooks doctrine index --home <that home>",
)


def played(folder: Path) -> bool:
    """Whether a home below a long path gets a short notice that holds its full path and each instruction."""
    from hooks.context import rules_refresh
    from hooks.context.doctrine_triggers import INDEX

    home = folder / LONG.strip() / "claude"
    (home / INDEX).parent.mkdir(parents=True)
    (home / INDEX).write_text("{}")
    notice = rules_refresh.home_rules(home)
    return len(notice) < LIMIT and all(part in notice for part in (shlex.quote(str(home)), *INSTRUCTION))


def holds() -> bool:
    with TemporaryDirectory() as folder:
        return played(Path(folder))
