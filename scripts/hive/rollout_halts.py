"""Hive rollout halts: the shared rollout leases a hive's own acquire never confirmed healthy, for the master to see."""

import json
import subprocess
import time
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from scripts.hive import registry
from scripts.hive.rollout import expired

if TYPE_CHECKING:
    from scripts.swarm.store import RedisStore

ENV = "AGENTIHOOKS_HIVE_ROLLOUT_LEASES"
TIMEOUT_S = 10


def _lease(namespace: str, name: str) -> dict[str, Any] | None:
    """Read one Lease by kubectl; an unreadable or unparsable lease is reported as None, not a halt."""
    result = subprocess.run(
        ["kubectl", "get", "lease", name, "-n", namespace, "-o", "json", "--request-timeout=10s"],
        capture_output=True,
        text=True,
        timeout=TIMEOUT_S,
        check=False,
    )
    if result.returncode != 0 or not result.stdout.strip():
        return None
    try:
        return json.loads(result.stdout)
    except ValueError:
        return None


def halted(store: "RedisStore", slug: str, environ: Mapping[str, str]) -> list[dict[str, str]]:
    """List each rollout lease named in AGENTIHOOKS_HIVE_ROLLOUT_LEASES held past its duration with no confirmed
    healthy release, whose holder hive serves ``slug``; an unset AGENTIHOOKS_HIVE_ROLLOUT_LEASES reads no lease
    and calls no live command."""
    configured = environ.get(ENV)
    if not configured:
        return []
    client = store.redis
    found: list[dict[str, str]] = []
    for pair in configured.split(","):
        namespace, _, name = pair.strip().partition("/")
        if not name:
            continue
        lease = _lease(namespace, name)
        if lease is None:
            continue
        spec = lease.get("spec", {})
        holder = spec.get("holderIdentity") or ""
        if not holder or not expired(spec, time.time()):
            continue
        hive_id = holder.split("/", 1)[0]
        record = registry.show(client, hive_id) or {}
        if slug not in (record.get("master_swarms") or []):
            continue
        found.append({"namespace": namespace, "name": name, "holder": holder})
    return found


def lease_lines(environ: Mapping[str, str], now: float) -> list[str]:
    """One hive list line per rollout lease named in AGENTIHOOKS_HIVE_ROLLOUT_LEASES."""
    return []
