"""Hive rollout halts: the shared rollout leases a hive's own acquire never confirmed healthy, for the master to see."""

import json
import math
import subprocess
import time
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from scripts.hive import registry
from scripts.hive.rollout import CHECKING_MARK, DEFAULT_COOL_OFF_SECONDS, RELEASE_FAILED_ANNOTATION, expired, healthy_at

if TYPE_CHECKING:
    from scripts.swarm.store import RedisStore

ENV = "AGENTIHOOKS_HIVE_ROLLOUT_LEASES"
COOL_OFF_ENV = "AGENTIHOOKS_HIVE_ROLLOUT_COOL_OFF_SECONDS"
TIMEOUT_S = 10


def _lease(namespace: str, name: str) -> dict[str, Any] | None:
    """Read one Lease by kubectl; a lease kubectl cannot read, or reads as unparsable, is reported as None, not a
    halt."""
    try:
        result = subprocess.run(
            ["kubectl", "get", "lease", name, "-n", namespace, "-o", "json", "--request-timeout=10s"],
            capture_output=True,
            text=True,
            timeout=TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0 or not result.stdout.strip():
        return None
    try:
        return json.loads(result.stdout)
    except ValueError:
        return None


def halted(store: "RedisStore", slug: str, environ: Mapping[str, str]) -> list[dict[str, str]]:
    """List each rollout lease named in AGENTIHOOKS_HIVE_ROLLOUT_LEASES held past its duration with no confirmed
    healthy release, or marked release-failed by something other than an in-progress check before that duration is
    up, whose holder, a release namespace and name, runs a hive that serves ``slug``, each made under the release or
    under the release, a dash and its own name, which its shown name no longer tells; an unset AGENTIHOOKS_HIVE_ROLLOUT_LEASES reads no lease and calls no live
    command."""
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
        metadata: dict[str, Any] = lease.get("metadata") or {}
        annotations: dict[str, Any] = metadata.get("annotations") or {}
        marker: str | None = annotations.get(RELEASE_FAILED_ANNOTATION)
        genuine_failure = bool(marker) and marker != CHECKING_MARK
        if not holder or not (expired(spec, time.time()) or genuine_failure):
            continue
        release = holder.partition("/")[2]
        held = [
            hive
            for hive in registry.hives(client)
            if f"{hive.get('made_as') or hive['name']}-".startswith(f"{release}-")
        ]
        if not any(slug in (hive.get("master_swarms") or []) for hive in held):
            continue
        found.append({"namespace": namespace, "name": name, "holder": holder})
    return found


def lease_state(lease: dict[str, Any], now: float, cool_off_seconds: float) -> str:
    """Describe a rollout lease at now: its state and holder, then when its last healthy release was and, inside
    cool_off_seconds after it, the cool off seconds left."""
    spec: dict[str, Any] = lease.get("spec") or {}
    metadata: dict[str, Any] = lease.get("metadata") or {}
    annotations: dict[str, Any] = metadata.get("annotations") or {}
    holder = spec.get("holderIdentity") or ""
    healthy = healthy_at(lease)
    age = None if healthy is None else now - healthy
    marker = annotations.get(RELEASE_FAILED_ANNOTATION)
    if holder and marker and marker != CHECKING_MARK:
        state = "release-failed"
    elif holder:
        state = "halted" if expired(spec, now) else "rolling"
    else:
        state = "cooling-off" if age is not None and age < cool_off_seconds else "free"
    line = f"{state}\tholder={holder or 'none'}"
    if age is not None:
        line += f"\thealthy {int(age)} s ago"
    if state == "cooling-off" and age is not None:
        line += f"\tcool off {math.ceil(cool_off_seconds - age)} s left"
    return line


def lease_lines(environ: Mapping[str, str], now: float) -> list[str]:
    """One hive list line per rollout lease named in AGENTIHOOKS_HIVE_ROLLOUT_LEASES, unreadable when kubectl
    cannot read it, measuring the cool off by AGENTIHOOKS_HIVE_ROLLOUT_COOL_OFF_SECONDS, the hives'
    workers.rollout.coolOffSeconds, default 1800; an unset AGENTIHOOKS_HIVE_ROLLOUT_LEASES reads no lease and calls
    no live command."""
    try:
        cool_off = float(environ.get(COOL_OFF_ENV) or DEFAULT_COOL_OFF_SECONDS)
    except ValueError:
        cool_off = DEFAULT_COOL_OFF_SECONDS
    configured = environ.get(ENV)
    if not configured:
        return []
    lines: list[str] = []
    for pair in configured.split(","):
        namespace, _, name = pair.strip().partition("/")
        if not name:
            continue
        lease = _lease(namespace, name)
        state = "unreadable" if lease is None else lease_state(lease, now, cool_off)
        lines.append(f"rollout {namespace}/{name}\t{state}")
    return lines
