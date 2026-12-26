"""The intent verdicts of the tick on the machine of the agent they judge.

The tick puts the judged verdicts of the pull requests of each held task on the shared progress mark of the holder. The
machine that runs the holder copies them to gates/intent-tick/<agent> on its beat, where the intent gate reads them. A
copy nobody renews lapses, so a machine that cannot reach the store refuses nothing.
"""

import json
import time
from pathlib import Path
from typing import Any, cast

from scripts.gates.progress import HELD, Progress
from scripts.gates.verdicts import Verdicts

NAME = "intent-tick"
COPY_LASTS_MS = 3 * 60_000
FIELDS = ("url", "head", "verdict", "reason", "at", "inputs", "coach_rounds")


def _sent(raw: str) -> dict[str, Any]:
    return json.loads(raw) if raw else {"sent": 0, "pulls": []}


def _judged(slug: str, task: dict[str, Any], home: Path | None) -> list[dict[str, Any]]:
    """The verdict of each pull request of ``task`` that names the head it judged, none while an unsplit task waits for
    a new one."""
    from scripts.gates import intent
    from scripts.swarm import done_gate

    own: Any = Verdicts(slug, intent.NAME, home)
    current: dict[str, Any] | None = own.read(task["id"])
    if not task.get("split") and (current is None or current["verdict"] == intent.PENDING):
        return []
    urls = cast("list[str]", done_gate._pulls(task))  # pyright: ignore[reportPrivateUsage, reportUnknownMemberType]
    records = [intent.pull_verdict(slug, task["id"], url, home) for url in urls]
    return [
        {"task": task["id"], **{field: record[field] for field in FIELDS if field in record}}
        for record in records
        if record and record.get("head")
    ]


def publish(store: Any, slug: str, doc: dict[str, Any], now_ms: int, home: Path | None = None) -> None:
    """Put the judged verdicts of each held task's pull requests on its holder's mark, once per change; a mark a later
    pass wrote stays."""
    held: dict[str, list[dict[str, Any]]] = {}
    for task in doc["tasks"]:
        if task.get("state") in HELD and task.get("claimed_by") and task.get("pr_url"):
            held.setdefault(task["claimed_by"], []).append(task)
    marks = Progress(store.redis, slug)
    for name, mark in marks.read_each(sorted(held)).items():
        before = _sent(mark.intent)
        pulls = [pull for task in held[name] for pull in _judged(slug, task, home)]
        if before["sent"] <= now_ms and pulls != before["pulls"]:
            marks.judged(name, json.dumps({"sent": now_ms, "pulls": pulls}))


def keep(slug: str, name: str, task: str, carried: str, now_ms: int, home: Path | None = None) -> None:
    """Copy the verdicts of ``task`` on the mark of agent ``name`` to this machine; a copy of a later pass stays."""
    copies: Any = Verdicts(slug, NAME, home)
    sent, before = _sent(carried), copies.read(name)
    if before and before["at"] > sent["sent"]:
        return
    pulls = [pull for pull in sent["pulls"] if pull["task"] == task]
    if pulls:
        copies.write(name, NAME, "", sent["sent"], seen=now_ms, pulls=pulls)
    else:
        copies.clear(name)


def copied(slug: str, name: str, task: str, home: Path | None = None) -> list[dict[str, Any]]:
    """The verdicts of ``task`` the beat copied here for agent ``name``, none once no beat renewed them lately."""
    copies: Any = Verdicts(slug, NAME, home)
    copy: dict[str, Any] | None = copies.read(name)
    if copy is None or time.time() * 1000 - copy["seen"] > COPY_LASTS_MS:
        return []
    return [pull for pull in copy["pulls"] if pull["task"] == task]
