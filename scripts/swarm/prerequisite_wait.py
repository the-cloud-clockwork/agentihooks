import json
import re
import subprocess
from argparse import ArgumentParser
from typing import Any

from scripts.swarm import hash_pages, idle, ledger_events, merge_queue, waits
from scripts.swarm.store import PREFIX, AgentRecord, RedisStore, SwarmError

MERGED = "The queued prerequisite merged. Resume the published stack and next step from the block notes."
UNBLOCKED = "Every task this one was blocked behind is done, so the swarm reopened it. Continue from the block notes."


def key(slug: str) -> str:
    return f"{PREFIX}:{slug}:prerequisite-waits"


def arguments(parser: ArgumentParser) -> None:
    parser.add_argument("--on", nargs=2, action="append", metavar=("KIND", "TARGET"))
    parser.add_argument("--final", action="store_true")


def admit(store: RedisStore, slug: str, agent: AgentRecord, held: dict, ledger, at: int, final: bool) -> None:
    store.redis.hdel(key(slug), agent.task)
    if held["kind"] != "merge":
        return
    task = ledger.task(slug, agent.task) if agent.task else None
    target = held["target"]
    generation = task.get("claim_generation", 0) if task else 0
    if task and task.get("claimed_by") != agent.name:
        raise SwarmError("task claim changed; refresh the task before waiting")
    if final:
        if not task or task.get("pr_url") != target:
            raise SwarmError("--final requires the current task pull request")
        return
    if not task:
        return
    pull = ledger_events.view(target)
    if pull is None or not pull.queued:
        return
    try:
        state = merge_queue.operate("state", target)
    except (SwarmError, OSError, subprocess.SubprocessError):
        return
    position = (state["entry"] or {}).get("position")
    if state["state"] != "OPEN" or not state["queued"] or position is None or position <= 5:
        return
    store.redis.hset(
        key(slug),
        agent.task,
        json.dumps({"agent": agent.name, "generation": generation, "target": target}),
    )
    idle.end_wait(store.redis, slug, agent.name, at)
    raise SwarmError(
        f"prerequisite {target} is at queue position {position}; stack the next change on the prerequisite branch "
        "and publish it, or block with this prerequisite URL, the stack and next step in the notes; "
        "the swarm will reopen after it merges. For the task's final deliverable, "
        f"confirm it with wait --on merge {target} --final"
    )


def named(slug: str, note: str, ledger: Any, task: dict[str, Any]) -> dict[str, Any]:
    """The record of the open dependencies of ``task`` its block ``note`` names by id or by title, {} for none. Read
    before the block is written, so a dependency done meanwhile still reopens the task."""
    rows = [ledger.task(slug, dependency) for dependency in task.get("depends_on") or []]
    tasks = [row["id"] for row in rows if row and row.get("state") != "done" and _names(note, row)]
    return {"generation": task.get("claim_generation", 0), "target": ", ".join(tasks), "tasks": tasks} if tasks else {}


def hold(store: RedisStore, slug: str, agent: AgentRecord, note: str, behind: dict[str, Any]) -> None:
    """Record what the written block of ``agent`` waits for: the queued pull request ``note`` names, else ``behind``,
    the answer of ``named``."""
    record = json.loads(store.redis.hget(key(slug), agent.task) or "{}")
    if record.get("agent") == agent.name and record["target"] in waits.PULL_URL.findall(note):
        record["blocked"] = True
    elif not behind:
        return
    if behind and not (record.get("blocked") and record["generation"] == behind["generation"]):
        record = {"agent": agent.name, **behind, "blocked": True}
    store.redis.hset(key(slug), agent.task, json.dumps(record))


def _names(note: str, row: dict[str, Any]) -> bool:
    names = [re.escape(name) for name in (row["id"], row.get("title")) if name]
    return re.search(rf"(?<![\w-])(?:{'|'.join(names)})(?![\w-])", note, re.IGNORECASE) is not None


def _finished(record: dict[str, Any], rows: dict[str, dict[str, Any]]) -> bool:
    if "tasks" in record:
        return all(rows.get(task_id, {}).get("state") == "done" for task_id in record["tasks"])
    pull = ledger_events.view(record["target"])
    return pull is not None and pull.state == "MERGED"


def reopen_pass(slug: str, store: RedisStore, ledger: Any, rows: dict[str, dict[str, Any]]) -> list[str]:
    actions: list[str] = []
    for task_id, raw in hash_pages.fields(store.redis, key(slug)).items():
        record = json.loads(raw)
        if not record.get("blocked"):
            continue
        task = rows.get(task_id, {})
        expected = {"claimed_by": record["agent"], "claim_generation": record["generation"]}
        if task.get("state") != "blocked" or any(task.get(field, 0) != value for field, value in expected.items()):
            store.redis.hdel(key(slug), task_id)
            continue
        if not _finished(record, rows):
            continue
        live = ledger.update_task(
            slug, task_id, {"state": "open", "claimed_by": ""}, if_state=("blocked",), if_match=expected
        )
        rows[task_id].update(live)
        store.redis.hdel(key(slug), task_id)
        if live.get("state") == "open":
            told, ended = (UNBLOCKED, "done") if "tasks" in record else (MERGED, "merged")
            ledger.comment(slug, task_id, told, by="swarm")
            actions.append(f"task {task_id} reopened after prerequisite {record['target']} {ended}")
    return actions
