"""Live check that what the screen watches of two machines found stands together, asked of the installed watch and
health reading on records in memory."""

import json
import socket
import tempfile
import time
from pathlib import Path
from typing import Any, cast
from unittest.mock import Mock, patch

FOUND = {"desk": "dead-pane-machine", "pod": "dead-pane-ended"}


def _seen(order: tuple[str, ...]) -> dict[str, tuple[str, ...]]:
    """The evidence of each kind once the machines wrote in this order."""
    from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient
    from scripts.scheduler import pane_hosts
    from scripts.swarm import fresh_proof
    from scripts.swarm.health import pane_watch

    records = cast(Any, fresh_proof)._LabRecords()
    records.put(GATE, ON_RECORDS.encode())
    redis = StoreClient(lambda: records)
    backend = Mock()
    backend.machines.return_value = []
    with (
        tempfile.TemporaryDirectory() as folder,
        patch.object(pane_hosts, "Hosts", return_value=backend),
        patch.object(pane_hosts.publications, "connect", return_value=Mock(redis=redis)),
    ):
        for machine in order:
            root = Path(folder) / machine
            root.mkdir()
            row = {"at": time.time(), "machine": "local", "agent": "", "slug": "", "outcome": "observed"}
            (root / "incidents.jsonl").write_text(json.dumps(row | {"kind": FOUND[machine]}) + "\n")
            with (
                patch.object(pane_hosts, "root", return_value=root),
                patch.object(socket, "gethostname", return_value=machine),
            ):
                pane_hosts.once({})
    found: list[Any] = pane_watch.findings(redis, "probe", int(time.time() * 1000))
    return {one.kind: one.evidence for one in found}


def holds() -> bool:
    whole = {kind: (f"{machine}/ seen by {machine}",) for machine, kind in FOUND.items()}
    return _seen(("desk", "pod")) == whole and _seen(("pod", "desk")) == whole
