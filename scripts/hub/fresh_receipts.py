import json
import re
from typing import TYPE_CHECKING, Any

from scripts.hive import agent_hives, join_report
from scripts.inbox.record_step import step
from scripts.swarm import fresh_proof
from scripts.swarm.execution import TERMINAL_STATES
from scripts.swarm.store import RedisStore

if TYPE_CHECKING:
    from scripts.inbox.record_store import Commands


def _session(store: RedisStore, swarm: str, hive: str, request: dict[str, Any], now: int) -> None:
    receipt = request["receipt"]
    agents = store.agents_named(swarm, [request["agent"]])
    agent = next((agent for agent in agents if agent.hive == hive), None)
    if agent is None or agent.state in TERMINAL_STATES or agent_hives.hive_of(store, swarm, agent.name) != hive:
        raise PermissionError("the receipt needs a live agent placed on the sending hive")
    occupant = store.execution_registry.occupants(swarm).get(agent.seat)
    if occupant is None or occupant.execution_id != agent.execution_id or occupant.generation != agent.generation:
        raise PermissionError("the receipt agent is no longer its seat's execution")
    report = join_report.read(store.redis, agent)
    if (
        not receipt.get("session")
        or report.get("session_id") != receipt["session"]
        or report.get("status") != "running"
    ):
        raise PermissionError("the receipt session is not running on the sending hive")
    started, published = receipt.get("started_ms"), receipt.get("published_ms")
    if (
        type(started) is not int
        or type(published) is not int
        or not 0 < published < started <= now
        or started < agent.started_at
    ):
        raise ValueError("the receipt needs its fresh session start and build publication time")
    if (
        not receipt.get("repo")
        or not re.fullmatch(r"[0-9a-f]{40}", receipt.get("revision", ""))
        or type(receipt.get("passed")) is not bool
        or (receipt.get("cannot_tell") and receipt["passed"])
    ):
        raise ValueError("the receipt needs its build and locally observed answer")


def accept(store: RedisStore, swarm: str, hive: str, request: dict[str, Any], now: int) -> bool:
    _session(store, swarm, hive, request, now)
    receipt = request["receipt"]
    entry = {part: receipt[part] for part in ("slug", "task", "check", "pr_url")}
    key = fresh_proof.field_key(entry["slug"], entry["task"])

    def write(commands: "Commands") -> bool:
        kept = json.loads(commands.hget(fresh_proof.RECEIPTS, key) or "{}")
        pending = json.loads(commands.hget(fresh_proof.PENDING, key) or "{}")
        if pending and pending != entry:
            raise ValueError("the receipt does not answer the pending landing and check")
        if kept == receipt:
            return True
        if (
            not receipt["passed"]
            and kept.get("passed")
            and all(kept.get(part) == entry[part] for part in ("pr_url", "check"))
        ):
            return False
        if pending != entry or entry["check"] not in fresh_proof.CHECKS:
            raise ValueError("the receipt does not answer a pending registered check")
        commands.hset(fresh_proof.RECEIPTS, key, json.dumps(receipt))
        if receipt["passed"]:
            commands.hdel(fresh_proof.PENDING, key)
            commands.hdel(fresh_proof.BUILDS, key)
        return True

    return step(store.redis, write, (fresh_proof.PENDING, fresh_proof.RECEIPTS, fresh_proof.BUILDS))
