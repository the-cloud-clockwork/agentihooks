"""The quick swarm room: a file of chat lines between seats that do not share a native messaging channel."""

import fcntl
import json
import shutil
from pathlib import Path
from typing import Any

from scripts.quick import paths

Line = dict[str, Any]


def post(folder: Path, sender: str, to: str, text: str, now: int, *, fired: bool = False) -> Line:
    """Append one line from ``sender`` to ``to`` under the room's lock, marked when a schedule ``fired`` it."""
    line: Line = {"at": now, "from": sender, "to": to, "text": text}
    if fired:
        line["fired"] = True
    target = paths.room(folder)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        handle.write(json.dumps(line) + "\n")
    return line


def _lines(folder: Path) -> list[Line]:
    try:
        raw = paths.room(folder).read_text().splitlines()
    except OSError:
        return []
    return [line for line in map(paths.json_object, raw) if line]


def _cursor(folder: Path, seat: str) -> Path:
    return paths.seat_dir(folder, seat) / "room.cursor"


def _read_at(folder: Path, seat: str) -> int:
    try:
        return int(_cursor(folder, seat).read_text().strip() or 0)
    except (OSError, ValueError):
        return 0


def _mine(folder: Path, seat: str) -> tuple[list[Line], int]:
    lines = _lines(folder)
    return [line for line in lines[_read_at(folder, seat) :] if line.get("to") == seat], len(lines)


def waiting(folder: Path, seat: str) -> int:
    """How many lines sent to ``seat`` it has not read yet."""
    return len(_mine(folder, seat)[0])


def waiting_since(folder: Path, seat: str) -> int:
    """When the oldest line sent to ``seat`` that it has not read was posted; zero when none waits."""
    return min((int(line.get("at") or 0) for _, line in _waiting(folder, seat)), default=0)


def places(folder: Path, seat: str) -> list[int]:
    """Where the lines sent to ``seat`` it has not read yet stand in the room, counted from one."""
    return [place for place, _ in _waiting(folder, seat)]


def fired(folder: Path, seat: str) -> list[tuple[int, Line]]:
    """The place and line of every schedule aimed at ``seat`` that fired and that it has not read yet."""
    return [(place, line) for place, line in _waiting(folder, seat) if line.get("fired")]


def _waiting(folder: Path, seat: str) -> list[tuple[int, Line]]:
    read = _read_at(folder, seat)
    return [(place, line) for place, line in enumerate(_lines(folder), 1) if place > read and line.get("to") == seat]


def unread(folder: Path, seat: str) -> list[Line]:
    """The lines sent to ``seat`` since it last read, marking them read."""
    mine, total = _mine(folder, seat)
    cursor = _cursor(folder, seat)
    cursor.parent.mkdir(parents=True, exist_ok=True)
    cursor.write_text(str(total))
    return mine


def close(folder: Path) -> None:
    """Remove the room with every seat's place in it, the line read and the line told last."""
    shutil.rmtree(paths.room(folder).parent, ignore_errors=True)
    for place in folder.glob("seats/*/room.*"):
        place.unlink(missing_ok=True)
