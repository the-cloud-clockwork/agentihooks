"""The master loop digest: the computed duties of a swarm's master seat, sent as one inbox item every twenty minutes.

From one pass snapshot it lists the focus records whose tasks are all claimed, in a pull request or done, the open
urgent tasks, the blockers of every focused open pull request, the green unqueued pull requests of focused or urgent
tasks and the pull request tasks whose owner is gone. It reports evidence only and changes nothing.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from scripts.swarm.ledger_events import PullRequest
from scripts.swarm.store import AgentRecord
from scripts.tick.deadline import Deadline
from scripts.tick.ports.contracts import Inbox

STEP = "master loop"
MARK = "master-loop-sent"
WINDOW_MS = 1_200_000
UNKNOWN = "pull request view unknown"
NONE = "none"
SECTIONS = (
    "Focus records ready to move on, every task claimed, in a pull request or done",
    "Urgent tasks",
    "Open pull requests of focused tasks and their blockers",
    "Green unqueued pull requests of focused or urgent tasks",
    "Pull request tasks whose owner is gone",
)


@dataclass(frozen=True)
class Snapshot:
    doc: dict[str, Any]
    pulls: Mapping[str, PullRequest | None]
    agents: Sequence[AgentRecord]
    live: frozenset[str]
    hget: Callable[[str, str], Any]
    now_ms: int


@dataclass(frozen=True)
class Focus:
    target: str
    members: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class Urgent:
    task: str
    state: str
    owner: str


@dataclass(frozen=True)
class Pull:
    task: str
    url: str
    blockers: tuple[str, ...]


@dataclass(frozen=True)
class Green:
    task: str
    url: str


@dataclass(frozen=True)
class Gone:
    task: str
    url: str
    owner: str


@dataclass(frozen=True)
class Digest:
    focus: tuple[Focus, ...]
    urgent: tuple[Urgent, ...]
    pulls: tuple[Pull, ...]
    green: tuple[Green, ...]
    gone: tuple[Gone, ...]


def digest(snap: Snapshot) -> Digest:
    """The five sections of the master seat's duties computed from the pass snapshot ``snap``."""
    return Digest((), (), (), (), ())


def text(slug: str, found: Digest) -> str:
    """The inbox item text for swarm ``slug`` holding every section of ``found``."""
    return ""


def due(last: str | None, now_ms: int) -> bool:
    """Whether a window is due at ``now_ms``: none was sent, or twenty minutes passed since the ``last`` sent."""
    return False


def item_id(slug: str, last: str | None) -> str:
    """The item id fixed by swarm ``slug`` and the window that follows the ``last`` sent one."""
    return ""


def ref(slug: str, last: str | None) -> str:
    """The item ref naming swarm ``slug``, this step and the window that follows the ``last`` sent one."""
    return ""


def deliver(inbox: Inbox, deadline: Deadline, slug: str, last: str | None, body: str) -> tuple[bool, str]:
    """Send ``body`` to the master seat of ``slug`` and return whether the store holds this window's item, with
    the action line."""
    return False, ""
