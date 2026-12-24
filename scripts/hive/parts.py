"""One document the pods of a hive write together. Each pod keeps its own part beside the document, and the document is
joined from the parts of every live pod, so a reader of the hive's key sees one hive. While the pod identity switch is
off there are no parts and the document is what the one pod reports."""

import json
from collections.abc import Callable, Mapping
from typing import Any

from scripts.hive import pod_identity, pod_owner, registry

type Part = dict[str, Any]
type Join = Callable[[Mapping[str, Part | None]], Part]

EXECUTIONS = "_executions"


def key(document: str, pod: str) -> str:
    return f"{document}:pod:{pod}"


def read(redis: Any, document: str, pod: str) -> Part | None:
    raw: str | None = redis.get(key(document, pod))
    return json.loads(raw) if raw else None


def others(redis: Any, hive: str, document: str) -> dict[str, Part | None]:
    """The part of each other live pod of the hive, None for one that wrote none."""
    return {pod: read(redis, document, pod) for pod in sorted(pod_owner.siblings(redis, hive))}


def joined(redis: Any, hive: str, document: str, own: Part, join: Join) -> Part:
    """Keeps ``own`` as this pod's part and answers the whole document. A part outlives a beat held by a long launch;
    only the parts of live pods are joined, so a dead pod's part ends with its heartbeat."""
    pod = pod_identity.name()
    if not pod:
        return own
    redis.set(key(document, pod), json.dumps(own), px=registry.BEAT_WINDOW_MS)
    return join({pod: own, **others(redis, hive, document)})


def summed(found: Mapping[str, Part | None]) -> Part:
    """The session counts of every pod added up, and the executions each account runs on any of them."""
    whole: Part = {}
    executions: dict[str, list[str]] = {}
    for part in found.values():
        for slot, count in (part or {}).items():
            if slot != EXECUTIONS:
                whole[slot] = whole.get(slot, 0) + count
                continue
            for account, runs in count.items():
                executions[account] = sorted({*executions.get(account, []), *runs})
    return {**whole, EXECUTIONS: executions} if executions else whole
