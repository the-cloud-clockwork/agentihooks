"""JetStream part of the swarm backup: owned streams and KV buckets captured into the archive, restored into an empty
server and verified against their manifest."""

from dataclasses import dataclass
from typing import Any

from hooks.memory import archive

CHUNK = 512
FILL = 1024
NOT_EMPTY = "the restore target already holds an agentihooks stream; restore into an empty server or force it"


@dataclass(frozen=True)
class Server:
    url: str
    credentials: str | None = None


def owned(name: str) -> bool:
    """Return whether a stream belongs to agentihooks: its own streams and every KV bucket."""
    raise NotImplementedError(name)


def canonical(headers: dict[str, str]) -> dict[str, str]:
    """Return the headers a restore republishes, without the publish expectations the server checks."""
    raise NotImplementedError(headers)


def capture(server: Server, store: archive.ObjectStore, now: float) -> str:
    """Capture every owned stream into the archive and return the digest of its manifest."""
    raise NotImplementedError(server, store, now)


def restore(store: archive.ObjectStore, set_id: str, server: Server, force: bool = False) -> list[str]:
    """Restore a captured set into an empty server and return the names of the streams it recreated."""
    raise NotImplementedError(store, set_id, server, force)


def verify(store: archive.ObjectStore, set_id: str, server: Server) -> dict[str, Any]:
    """Compare a server against a captured manifest and report verified, partial or failed."""
    raise NotImplementedError(store, set_id, server)


def drill(store: archive.ObjectStore, set_id: str, server: Server, force: bool = False) -> dict[str, Any]:
    """Restore a captured set and verify it, reporting failed when the restore stops."""
    raise NotImplementedError(store, set_id, server, force)
