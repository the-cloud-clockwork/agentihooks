"""The time the operator last typed to an agent, kept in a file on the agent's machine until the store has it.

A prompt hook writes the file before it asks the store for anything, so message servers that do not answer never lose
the time; every later hook call and hive heartbeat sends a kept time the store has not taken yet.
"""

from pathlib import Path
from typing import Any

from scripts.swarm import idle

TYPED, SENT = ".typed", ".sent"


def _home() -> Path:
    from hooks import config

    return Path(config.AGENTIHOOKS_HOME) / "swarm"


def _file(slug: str, name: str, kind: str) -> Path:
    return _home() / slug / "typed" / f"{name}{kind}"


def _read(path: Path) -> int | None:
    try:
        return int(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write(path: Path, at: int) -> None:
    from scripts.swarm_ledger.ledger_files import atomic_write  # pyright: ignore[reportUnknownVariableType]

    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, str(at))


def keep(slug: str, name: str, at: int) -> None:
    """Keep ``at`` as the time the operator last typed to ``name`` on this machine."""
    _write(_file(slug, name, TYPED), at)


def last(slug: str, name: str) -> int | None:
    """The time kept on this machine, None when the agent runs elsewhere or he never typed to it."""
    return _read(_file(slug, name, TYPED))


def send(redis: Any, slug: str, name: str, typed: int = 0) -> None:
    """Write the kept time to the store unless the store already took it; ``typed`` stands in for a file that could
    not be written."""
    kept = last(slug, name)
    at = max(kept or 0, typed)
    if not at or at == _read(_file(slug, name, SENT)):
        return
    idle.prompted(redis, slug, name, at)  # pyright: ignore[reportUnknownMemberType]
    _write(_file(slug, name, SENT), at)


def resend(redis: Any) -> None:
    """Send every time kept on this machine that the store has not taken; a refusal of one never keeps back another,
    and names each agent whose time is missing."""
    from scripts.storage.errors import StoreError

    refused: StoreError | None = None
    for path in sorted(_home().glob(f"*/typed/*{TYPED}")):
        name = path.name.removesuffix(TYPED)
        try:
            send(redis, path.parents[1].name, name)
        except StoreError as error:
            refused = refused or error
            refused.add_note(f"the time the operator typed to {name} is not in the store")
    if refused is not None:
        raise refused
