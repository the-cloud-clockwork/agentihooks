import fcntl
import hashlib
import json
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

SWARM_HOME = Path.home() / ".agentihooks" / "swarm"


@dataclass(frozen=True)
class Turn:
    record: str
    transcript: str
    offset: int


def directory(slug: str) -> Path:
    return SWARM_HOME / slug / "master" / "checkpoints"


def pending_path(slug: str, session: str) -> Path:
    key = hashlib.sha256(session.encode()).hexdigest()
    return directory(slug) / ".pending" / f"{key}.json"


@contextmanager
def locked(slug: str, session: str) -> Generator[None, None, None]:
    path = pending_path(slug, session).with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        yield


def pending(slug: str, session: str) -> Turn | None:
    path = pending_path(slug, session)
    if not path.exists():
        return None
    return Turn(**json.loads(path.read_bytes()))


def begin(slug: str, session: str, words: str, transcript: str = "") -> None:
    stamp = datetime.now(UTC).isoformat(timespec="microseconds")
    root = directory(slug)
    root.mkdir(parents=True, exist_ok=True)
    record = f"{stamp.replace(':', '')}-{uuid4().hex}.md"
    (root / record).write_bytes(f"# Checkpoint {stamp}\n\n## Operator\n{words}\n".encode())
    source = Path(transcript) if transcript else None
    offset = source.stat().st_size if source is not None and source.exists() else 0
    keep(slug, session, Turn(record, transcript, offset))


def keep(slug: str, session: str, turn: Turn) -> None:
    path = pending_path(slug, session)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(json.dumps(asdict(turn)).encode())


def forget(slug: str, session: str) -> None:
    pending_path(slug, session).unlink(missing_ok=True)


def add_answer(slug: str, record: str, answer: str) -> None:
    with (directory(slug) / record).open("ab") as target:
        target.write(f"\n## Master\n{answer}\n".encode())


def finish(slug: str, session: str, answer: str) -> None:
    turn = pending(slug, session)
    if turn is None:
        return
    add_answer(slug, turn.record, answer)
    forget(slug, session)


def latest(slug: str, limit: int = 3) -> str:
    return "\n\n".join(records(slug, limit))


def records(slug: str, limit: int | None = 3) -> list[str]:
    paths = sorted(directory(slug).glob("*.md"), reverse=True)[:limit]
    return [path.read_bytes().decode() for path in paths]


HEADER = "# Checkpoint "
OPERATOR = "## Operator\n"
MASTER = "\n## Master\n"
PASTE = '<pasted_content id="'
PASTE_SHOWN = 120
WORDS_HOURS = 24
WORDS = (
    f"Operator's words typed in this pane in the last {WORDS_HOURS} hours, whole, newest first, pasted blocks cut "
    "to one line. An order among them stays open until his own later words end it:"
)


def shortened(words: str) -> str:
    """The words with each pasted block cut to one line: its line count and the start of its first line."""
    kept: list[str] = []
    rest = words
    while True:
        head, opened, tail = rest.partition(PASTE)
        ident, closed, body = tail.partition('">')
        block, ended, after = body.partition(f'</pasted_content id="{ident}">')
        if not (opened and closed and ended):
            return "".join(kept) + rest
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        kept.append(f"{head}[pasted block, lines {len(lines)}, starts: {''.join(lines[:1])[:PASTE_SHOWN]}]")
        rest = after


def typed(slug: str, since: datetime) -> list[tuple[datetime, str]]:
    """What the operator typed in the master pane from the given time on, newest first, pasted blocks shortened;
    a record that cannot be read or carries no date is left out."""
    found: list[tuple[datetime, str]] = []
    for path in sorted(directory(slug).glob("*.md"), reverse=True):
        try:
            head, _, rest = path.read_bytes().decode().partition("\n")
            at = datetime.fromisoformat(head.removeprefix(HEADER)).astimezone(UTC)
        except (OSError, ValueError):
            continue
        if at >= since and (words := shortened(rest.partition(OPERATOR)[2].partition(MASTER)[0]).strip()):
            found.append((at, words))
    return sorted(found, key=lambda said: said[0], reverse=True)


def spoken(slug: str) -> str:
    """The block of everything the operator typed in the swarm's master pane in the last day, empty when nothing."""
    said = typed(slug, datetime.now(UTC) - timedelta(hours=WORDS_HOURS))
    lines = [f"[{at:%Y-%m-%d %H:%M} UTC] {words}" for at, words in said]
    return "\n".join((WORDS, *lines)) + "\n\n" if lines else ""
