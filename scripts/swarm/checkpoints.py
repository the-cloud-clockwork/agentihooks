import fcntl
import hashlib
import json
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4


@dataclass(frozen=True)
class Turn:
    record: str
    transcript: str
    offset: int


def directory(slug: str) -> Path:
    from scripts.swarm import runtime

    return runtime.SWARM_HOME / slug / "master" / "checkpoints"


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
    path = pending_path(slug, session)
    path.parent.mkdir(parents=True, exist_ok=True)
    source = Path(transcript) if transcript else None
    offset = source.stat().st_size if source is not None and source.exists() else 0
    path.write_bytes(json.dumps(asdict(Turn(record, transcript, offset))).encode())


def forget(slug: str, session: str) -> None:
    pending_path(slug, session).unlink(missing_ok=True)


def finish(slug: str, session: str, answer: str) -> None:
    turn = pending(slug, session)
    if turn is None:
        return
    with (directory(slug) / turn.record).open("ab") as target:
        target.write(f"\n## Master\n{answer}\n".encode())
    forget(slug, session)


def latest(slug: str, limit: int = 3) -> str:
    return "\n\n".join(records(slug, limit))


def records(slug: str, limit: int | None = 3) -> list[str]:
    paths = sorted(directory(slug).glob("*.md"), reverse=True)[:limit]
    return [path.read_bytes().decode() for path in paths]
