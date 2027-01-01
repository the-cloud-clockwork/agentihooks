from typing import Any

from scripts.swarm import claim_hold, freeze, fresh_proof
from scripts.swarm.health import kept, order_check
from scripts.swarm.health.findings import MINUTE_MS, Finding
from scripts.swarm.store import RedisStore

KEY = "order-waiting"
KIND = "order waiting"
MINUTES = 30


def read(store: RedisStore, slug: str) -> dict[str, Any]:
    return kept.read(store, slug, KEY)


def _eligible(task: dict[str, Any], doc: dict[str, Any]) -> bool:
    return (
        (task.get("state") or "open") == "open"
        and not task.get("claimed_by")
        and not task.get("pr_url")
        and not task.get("out_of_scope")
        and not fresh_proof.reason(task)
        and not claim_hold.scoped(task, doc)
    )


def observe(store: RedisStore, slug: str, doc: dict[str, Any], at: int) -> dict[str, Any]:
    before = read(store, slug).get("tasks", {})
    tasks: list[dict[str, Any]] = doc.get("tasks") or []
    rows = {task["id"]: task for task in tasks}
    waiting: dict[str, Any] = {}
    for entry in order_check.read(doc, freeze.fix_phase(store.config(slug)), slug):
        for task in entry["tasks"]:
            name = task["id"]
            original = rows[name]
            if name in waiting or not _eligible(original, doc):
                continue
            waiting[name] = {
                "since": before.get(name, {}).get("since", at),
                "title": original.get("title") or name,
                "order": f"{entry['item']} {entry['title']}",
                "verdict": task["verdict"],
            }
    kept.write(store, slug, KEY, at, "tasks", waiting)
    return waiting


def findings(store: RedisStore, slug: str) -> list[Finding]:
    noted = read(store, slug)
    found: list[Finding] = []
    for item, row in noted.get("tasks", {}).items():
        minutes = (noted["at"] - row["since"]) // MINUTE_MS
        if minutes <= MINUTES:
            continue
        found.append(
            Finding(
                KIND,
                item,
                f"operator order {row['order']}: task {item} {row['title']}, "
                f"unclaimed and without a pull request for {minutes} minutes; claim gate: {row['verdict']}",
                (row["verdict"],),
                "thirty minutes",
                minutes,
                evidence_identity=(row["since"],),
            )
        )
    return found
