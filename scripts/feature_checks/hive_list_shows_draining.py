"""Live check that the installed hive list names a draining hive with its reason and start, over a store in memory."""

import contextlib
import io
import os
import re
import time
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import patch

HIVE, BESIDE, POD, REASON = "draining-probe", "open-probe", "pod", "probe release"
SHOWN = re.compile(rf"\tlive\tdraining since \d{{4}}-\d\d-\d\dT\d\d:\d\d:\d\dZ: {REASON}\tui=")


def listed() -> bool:
    """Whether the line of a hive with a stored draining setting names its reason and start and its member line reads
    draining, while the hive beside it takes agents."""
    from scripts.events import state
    from scripts.hive import both_stores, cli, registry, rollout_halts, scope
    from scripts.swarm import fresh_proof

    lab = cast(Any, fresh_proof)
    redis = lab._lab_client(lab._LabRecords())
    printed = io.StringIO()
    with (
        TemporaryDirectory() as folder,
        patch.dict(os.environ, {"AGENTIHOOKS_HOME": folder}),
        patch.object(state, "backend", return_value="redis"),
        patch.object(both_stores, "buckets", return_value=frozenset()),
        patch.object(scope, "member", return_value=""),
        patch.object(rollout_halts, "lease_lines", return_value=[]),
        patch.object(cli, "redis_client", return_value=redis),
        contextlib.redirect_stdout(printed),
    ):
        now_ms = int(time.time() * 1000)
        for hive in (HIVE, BESIDE):
            registry.update(redis, hive, ["ui=no"])
            registry.beat(redis, hive, {"heartbeat_at": now_ms})
            registry.join(redis, hive, POD, now_ms)
        registry.update(redis, HIVE, ["draining=yes"], drain=registry.Drain("probe", REASON))
        cli._list()  # pyright: ignore[reportPrivateUsage]
    drained, member, beside, other = printed.getvalue().splitlines()
    return (
        drained.startswith(f"{HIVE}\t")
        and SHOWN.search(drained) is not None
        and member.startswith(f"  member {POD}\tdraining\t")
        and beside.startswith(f"{BESIDE}\tlive\tui=")
        and other.startswith(f"  member {POD}\ttaking agents\t")
    )
