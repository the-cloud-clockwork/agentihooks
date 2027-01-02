"""Live check that the own text of each swarm role, compiled from the linked bundle, fits the limit of a role text, and
that every numbered section of the master's profiles answers whole through the doctrine CLI's ``read`` subcommand."""

import io
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any, cast

LANES = ("master", "eng", "ci", "plan", "slave")
Chain = list[tuple[str, Path]]


def _origins(bundle: Path, chain: Chain) -> list[Any]:
    from scripts.profiles import render

    return cast(list[Any], cast(Any, render)._origins(bundle, chain))


def _fits(bundle: Path, chain: Chain) -> bool:
    """Whether the chain compiles to a role text within the limit; the compiler refuses a longer one itself."""
    from hooks.doctrine import budget
    from hooks.doctrine.schema import DoctrineError
    from scripts.profiles import compiled

    try:
        text = compiled.build(_origins(bundle, chain), chain).role
    except DoctrineError:
        return False
    return bool(text.strip()) and budget.measure("role", text) is None


def _numbered(bundle: Path, chain: Chain) -> dict[str, str]:
    """Each numbered section the chain's profiles cut from a document of their own, with its text in that document."""
    from hooks.doctrine import slicer

    folders = {folder for _, folder in chain}
    found: dict[str, str] = {}
    for origin in _origins(bundle, chain):
        held = origin.doctrine
        for name, section in held.sections.items() if origin.file.parent in folders else ():
            if section.document in held.documents:
                text = held.documents[section.document].path.read_text()
                found[name] = slicer.slice(text, name.removeprefix(f"{section.document}."))
    return found


def _told(home: Path, name: str) -> str:
    """What the read command prints for a document of a home, or nothing when it refuses."""
    from scripts.doctrine import cli

    printed = io.StringIO()
    with redirect_stdout(printed):
        refused = cli.main(["read", name, "--home", str(home)])
    return "" if refused else printed.getvalue()


def _answers(bundle: Path, chain: Chain) -> bool:
    """Whether a home of the chain, kept in a scratch folder, has numbered sections and gives each whole, with the
    notice of a held correction where a home writes one."""
    from hooks.context import quarantine
    from scripts.instruction_register import operator_rules
    from scripts.profiles import doctrine, render

    ended = operator_rules.lapsed(bundle)
    sections = {name: quarantine.passages(ended.drop(text)) for name, text in _numbered(bundle, chain).items()}
    with tempfile.TemporaryDirectory() as scratch:
        home = Path(scratch)
        plan = render.native_plan(chain, home, on=True)
        if plan is None:
            return False
        doctrine.write(home, plan)
        return bool(sections) and all(_told(home, name) == text for name, text in sections.items())


def readable() -> bool:
    """Whether the roles of the master, engineer, CI, planner and slave seats fit the limit of a role text and the
    master's numbered sections can be read."""
    from scripts.profiles import render
    from scripts.swarm.templates import DEFAULT_PROFILES

    private = cast(Any, render)
    bundle = cast(Path | None, private._bundle())
    if bundle is None:
        return False
    chains = {name: cast(Chain, private._chain(name)) for name in {DEFAULT_PROFILES[lane] for lane in LANES}}
    return all(_fits(bundle, chain) for chain in chains.values()) and _answers(bundle, chains["master"])
