import contextlib
import re
from typing import Any

from scripts.inbox.outbox import stable_id
from scripts.inbox.seats import seat_address
from scripts.inbox.store import DuplicateItem, InboxStore
from scripts.swarm import fresh_proof, ledger_events
from scripts.swarm.store import AgentRecord, RedisStore, SwarmError

AWAITING = "live"
SEAT = "proof_seat"


def reason(task: dict[str, Any]) -> str:
    seat = (task.get("contract") or {}).get(SEAT, "")
    return f"Live proof belongs to {seat}; no code remains" if task.get("awaiting") == AWAITING else ""


def _seat(slug: str, requested: str) -> str:
    address = requested if "@" in requested else seat_address(slug, requested)
    seat, _, swarm = address.partition("@")
    if swarm != slug or not re.fullmatch(r"(?:master|slave)(?:-[2-9]|-[1-9]\d+)?|(?:eng|ci|plan)-[1-9]\d*", seat):
        raise SwarmError("The live proof must name a closing seat in this swarm")
    return address


def _landing(task: dict[str, Any]) -> str:
    proof = task.get("proof") or {}
    for link in (proof.get("fix", ""), task.get("pr_url", "")):
        if fresh_proof.COMMIT_RE.fullmatch(link):
            return link
        if fresh_proof.PULL_RE.fullmatch(link):
            pull = ledger_events.view(link)
            if pull is not None and pull.state == "MERGED":
                return link
    raise SwarmError("Record the landed commit or merged pull request before declaring no code remains")


def declare(ledger: Any, slug: str, agent: AgentRecord, task: dict[str, Any], requested: str) -> dict[str, Any]:
    if not requested and task.get("awaiting") != AWAITING:
        return task
    if task.get("done") or task.get("claimed_by", "") not in ("", agent.name):
        raise SwarmError("The live proof declaration no longer belongs to this agent")
    contract = dict(task.get("contract") or {})
    fields: dict[str, Any] = {"state": "open", "claimed_by": ""}
    if task.get("awaiting") != "fix":
        contract[SEAT] = _seat(slug, requested or contract.get(SEAT, ""))
        _landing(task)
        fields.update(awaiting=AWAITING, contract=contract)
    expected = {key: task.get(key, "") for key in ("claimed_by", "awaiting", "pr_url")}
    expected["claim_generation"] = task.get("claim_generation", 0)
    live = ledger.update_task(slug, task["id"], fields, by=agent.name, if_state=(task["state"],), if_match=expected)
    generation = expected["claim_generation"] + bool(task.get("claimed_by"))
    if (
        live.get("state") != "open"
        or live.get("claimed_by")
        or live.get("claim_generation", 0) != generation
        or live.get("awaiting", "") != fields.get("awaiting", task.get("awaiting", ""))
    ):
        raise SwarmError("The task changed before its live proof declaration; keep the current repair and claim")
    return live


def route(store: RedisStore, slug: str, task: dict[str, Any], sender: str) -> None:
    seat = _seat(slug, task["contract"][SEAT])
    link = _landing(task)
    contract = task["contract"]
    text = (
        f"Task {task['id']} has no code left. Its landed work is {link}. "
        f"You own its remaining live proof: {contract.get('must', '')}. "
        f"Check: {contract.get('check', '')}. Judge: {contract.get('judge', '')}. "
        "Read its saved handoff and close only with the required proof. "
        "If the check fails, set awaiting=fix so a builder receives the repair."
    )
    with contextlib.suppress(DuplicateItem):
        InboxStore(store.redis, keep_seat=True).send(
            sender, seat, text, task=task["id"], item_id=stable_id("live-proof", slug, task["id"], seat, link)
        )
