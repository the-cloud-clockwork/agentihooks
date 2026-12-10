"""The hive_rollout_halt steps of the tick."""

import hashlib
from typing import Any, cast

from scripts.tick import registry
from scripts.tick.deadline import Deadline
from scripts.tick.ports.tools import Tools
from scripts.tick.step import Lane
from scripts.tick.steps import CallStep
from scripts.tick.steps.host import Get, held


def _item_id(namespace: str, name: str, holder: str) -> str:
    """Stable inbox dedupe key for one halted lease and its holder, so each gets only one fyi item."""
    return hashlib.sha256(f"hive-rollout-halt:{namespace}:{name}:{holder}".encode()).hexdigest()[:12]


def _hive_rollout_halt(cli: Any, get: Get) -> list[str]:
    """Tell this swarm's master of each shared hive rollout lease held past its duration with no confirmed
    healthy release, once per lease and holder, reading the halts through the host port and sending through
    the inbox port."""
    tools: Tools | None = get("tools")
    if tools is None:
        return []
    deadline: Deadline = get("deadline")
    slug: str = get("slug")
    halts = cast("list[dict[str, str]]", tools.host.run({"job": "hive rollout halts", "slug": slug}, deadline=deadline))
    lines: list[str] = []
    for halt in halts or []:
        text = (
            f"hive rollout halted: lease {halt['namespace']}/{halt['name']} is still held by {halt['holder']} "
            "with no confirmed healthy release; fix that hive, then clear the lease before any later hive rolls"
        )
        item_id = _item_id(halt["namespace"], halt["name"], halt["holder"])
        tools.inbox.send(f"master@{slug}", text, deadline=deadline, fyi=True, item_id=item_id)
        lines.append(text)
    return lines


registry.register(
    CallStep(
        "hive rollout halt",
        "wrapper events",
        held(_hive_rollout_halt),
        needs=frozenset(),
        reads=frozenset(),
        writes=frozenset(),
        lane=Lane("slow"),
        effects=frozenset({"host", "inbox"}),
        feature="hive-rollout-halt-alert",
    )
)
