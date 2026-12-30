import json
from typing import TYPE_CHECKING, Any

from scripts.hive import registry

if TYPE_CHECKING:
    from pathlib import Path

    from scripts.inbox.record_client import StoreClient
    from scripts.swarm.store import AgentRecord

STORE_CHECKS = ("redis_claim", "redis_release", "redis_status", "redis_verdict")
REQUIRED = (
    "ledger_join",
    "ledger_write",
    *STORE_CHECKS,
    "transcript",
    "github",
    "profile",
    "settings",
    "pane",
    "started_at",
)
OPTIONAL = ("brain",)
HEADED = ("kubectl", "git_identity")
HEARTBEAT_MS = 180_000
ENDED_MS = 86_400_000
LEDGER_RETRY_MS = 30_000
LEDGER_CHECKS = ("ledger_join", "ledger_write")
GONE = "agent gone from the swarm"
RESTARTED = "agent ended with its member's restart"
ENDED = ("finished", "ended")


def key(hive: str) -> str:
    """The hash of the reports that have not ended, which every beat reads whole."""
    return f"{registry.key(hive)}:join-reports"


def ended_key(hive: str, execution: str) -> str:
    """One ended report, kept ENDED_MS for the readers by execution."""
    return f"{key(hive)}:ended:{execution}"


def by_execution(redis: "StoreClient", hive: str, execution: str) -> dict[str, Any]:
    raw = redis.hget(key(hive), execution) or redis.get(ended_key(hive, execution))
    return json.loads(raw) if raw else {}


def epoch(boot_id: "Path", proc: "Path") -> str:
    """One life of this member's process namespace, the boot and the clock tick its process 1 started at, which a
    pod restart replaces; empty when unreadable."""
    try:
        tick = (proc / "1" / "stat").read_text().rpartition(")")[2].split()[19]
        return f"{boot_id.read_text().strip()}/{tick}"
    except (OSError, IndexError):
        return ""


def local_epoch() -> str:
    """This host's epoch."""
    from scripts.swarm_v2.runtime.process import BOOT_ID, PROC

    return epoch(BOOT_ID, PROC)


def graded(report: dict[str, Any]) -> dict[str, Any]:
    checks: dict[str, Any] = report["checks"]
    errors: dict[str, str] = checks.get("errors", {})
    context: dict[str, Any] = report.get("context") or {}
    required = (*REQUIRED, *(HEADED if context.get("headed") else ()))
    misses: dict[str, dict[str, Any]] = {
        name: {"required": name in required, **({"reason": errors[name]} if name in errors else {})}
        for name in (*required, *OPTIONAL)
        if checks.get(name) is not True
    }
    grade = "failed" if any(miss["required"] for miss in misses.values()) else "partial" if misses else "complete"
    return {**report, "grade": grade, "misses": misses}


def reason_label(reason: dict[str, Any]) -> str:
    """The error class, status, message and duration a failed check kept, those it has."""
    parts = [str(part) for part in (reason["error"], reason["status"], reason["message"]) if part]
    if "duration_ms" in reason:
        parts.append(f"after {reason['duration_ms']} ms")
    return " ".join(parts)


def miss_label(name: str, miss: dict[str, Any]) -> str:
    kind = "required" if miss["required"] else "optional"
    if reason := miss.get("reason"):
        kind += f": {reason_label(reason)}"
    return f"{name} ({kind})"


def summary(report: dict) -> str:
    misses = ", ".join(miss_label(name, miss) for name, miss in report["misses"].items())
    line = f"{report['agent']}\t{report['grade']}\tmisses={misses or 'none'}\theartbeat={report['heartbeat_at']}"
    if "ended_at" in report:
        line += f"\texit={report['exit_reason']}\tstatus={report['status']}"
    return line


def text(redis: "StoreClient", agents: list["AgentRecord"]) -> str:
    reports = read_each(redis, agents)
    return "".join("hive join  " + summary(report) + "\n" for agent in agents if (report := reports[agent.name]))


def host(agent: "AgentRecord") -> str:
    return agent.hive or agent.runtime_target.get("host_id", "")


def read(redis: "StoreClient", agent: "AgentRecord") -> dict[str, Any]:
    if not host(agent) or not agent.execution_id:
        return {}
    report = by_execution(redis, host(agent), agent.execution_id)
    return report if report.get("generation") == agent.generation else {}


def read_each(redis: "StoreClient", agents: list["AgentRecord"]) -> dict[str, dict[str, Any]]:
    """``read`` of each of ``agents`` by its name, the running reports in one call and the ended ones in another."""
    found: dict[str, dict[str, Any]] = {agent.name: {} for agent in agents}
    placed = [agent for agent in agents if host(agent) and agent.execution_id]
    if not placed:
        return found
    with redis.pipeline(transaction=False) as pipe:
        for agent in placed:
            pipe.hget(key(host(agent)), agent.execution_id)
        raws = {agent.name: raw for agent, raw in zip(placed, pipe.execute(), strict=True)}
    if gone := [agent for agent in placed if not raws[agent.name]]:
        ended = redis.mget([ended_key(host(agent), agent.execution_id) for agent in gone])
        raws.update(zip((agent.name for agent in gone), ended, strict=True))
    for agent in placed:
        report = json.loads(raws[agent.name] or "{}")
        if report.get("generation") == agent.generation:
            found[agent.name] = report
    return found


def listing(redis: "StoreClient", hive: str) -> list[dict]:
    return [json.loads(raw) for raw in redis.hvals(key(hive))]


def start(
    redis: "StoreClient",
    slug: str,
    agent: "AgentRecord",
    session: str,
    checks: dict[Any, Any],
    context: dict[str, Any],
    at: int,
) -> dict[str, Any]:
    from scripts.storage.errors import Changed

    report = graded(
        {
            "agent": agent.name,
            "slug": slug,
            "task": agent.task,
            "execution_id": agent.execution_id,
            "generation": agent.generation,
            "session_id": session,
            "started_at": at,
            "heartbeat_at": at,
            "status": "running",
            "checks": checks,
            "context": context,
            "member": registry.member_name(),
            "epoch": local_epoch(),
        }
    )
    while True:
        with redis.pipeline() as pipe:
            try:
                pipe.watch(key(host(agent)), ended_key(host(agent), agent.execution_id))
                previous = read(pipe, agent)
                if previous.get("session_id") == session or previous.get("started_at", 0) > at:
                    return previous
                pipe.multi()
                pipe.hset(key(host(agent)), agent.execution_id, json.dumps(report))
                pipe.execute()
                return report
            except Changed:
                continue


def end(redis: "StoreClient", hive: str, execution: str, session: str, reason: str, status: str | int, at: int) -> dict:
    from scripts.storage.errors import Changed

    while True:
        with redis.pipeline() as pipe:
            try:
                pipe.watch(key(hive), ended_key(hive, execution))
                report = by_execution(pipe, hive, execution)
                if report.get("session_id") != session:
                    return {}
                report = {**report, "ended_at": at, "exit_reason": reason, "status": status}
                pipe.multi()
                pipe.set(ended_key(hive, execution), json.dumps(report), px=ENDED_MS)
                pipe.hdel(key(hive), execution)
                pipe.execute()
                return report
            except Changed:
                continue


def cheap_checks(redis: "StoreClient", report: dict[str, Any]) -> dict[str, Any]:
    from scripts.hive.join_checks import cheap

    return cheap(redis, report)


def claim_ledger_retry(redis: "StoreClient", agent: "AgentRecord", session: str, at: int) -> dict:
    from scripts.storage.errors import Changed

    with redis.pipeline() as pipe:
        try:
            pipe.watch(key(host(agent)))
            report = read(pipe, agent)
            if report.get("session_id") != session or report.get("status") != "running":
                return {}
            if at - report.get("ledger_checked_at", report["started_at"]) < LEDGER_RETRY_MS:
                return {}
            if all(report["checks"].get(name) is True for name in LEDGER_CHECKS):
                return {}
            claimed = {**report, "ledger_checked_at": at}
            pipe.multi()
            pipe.hset(key(host(agent)), agent.execution_id, json.dumps(claimed))
            pipe.execute()
            return claimed
        except Changed:
            return {}


def retry_ledger(redis: "StoreClient", agent: "AgentRecord", session: str, at: int) -> None:
    from scripts.hive.join_checks import ledger_checks
    from scripts.storage.errors import Changed

    report = claim_ledger_retry(redis, agent, session, at)
    if not report:
        return
    checks = ledger_checks(report)
    with redis.pipeline() as pipe:
        try:
            pipe.watch(key(host(agent)))
            raw = pipe.hget(key(host(agent)), agent.execution_id)
            current = json.loads(raw) if raw else {}
            if current.get("session_id") != session or current.get("generation") != agent.generation:
                return
            if current.get("status") != "running" or current.get("ledger_checked_at") != at:
                return
            recovered = {name: current["checks"].get(name) is True or checks[name] for name in LEDGER_CHECKS}
            merged = {name: value for name, value in current["checks"].items() if name != "errors"} | recovered
            if kept := kept_errors(current["checks"], checks, merged):
                merged["errors"] = kept
            updated = graded({**current, "checks": merged, "ledger_checked_at": at})
            pipe.multi()
            pipe.hset(key(host(agent)), agent.execution_id, json.dumps(updated))
            pipe.execute()
        except Changed:
            return


def running_executions(redis: "StoreClient", reports: list[dict]) -> set[tuple[str, str, int]]:
    from scripts.swarm.store import RedisStore

    store = RedisStore(redis)
    return {
        (slug, agent.execution_id, agent.generation)
        for slug in {report["slug"] for report in reports}
        for agent in store.agents(slug)
        if agent.state not in ENDED
    }


def live(redis: "StoreClient", hive: str) -> list[dict]:
    reports = [report for report in listing(redis, hive) if "ended_at" not in report]
    running = running_executions(redis, reports)
    return [report for report in reports if (report["slug"], report["execution_id"], report["generation"]) in running]


def end_gone(redis: "StoreClient", hive: str, reports: list[dict], at: int) -> list[dict]:
    running = running_executions(redis, reports)
    kept = []
    for report in reports:
        if (report["slug"], report["execution_id"], report["generation"]) in running:
            kept.append(report)
        else:
            end(redis, hive, report["execution_id"], report["session_id"], GONE, "ended", at)
    return kept


def end_restarted(redis: "StoreClient", hive: str, reports: list[dict], at: int) -> list[dict]:
    """End reports of departed members or earlier epochs of this member, and keep the rest."""
    member, current = registry.member_name(), local_epoch()
    members = (registry.show(redis, hive) or {}).get("members", {})
    kept = []
    for report in reports:
        if (current and report.get("member") == member and (report.get("epoch") or current) != current) or (
            members and report.get("member") and report["member"] not in members
        ):
            end(redis, hive, report["execution_id"], report["session_id"], RESTARTED, "ended", at)
        else:
            kept.append(report)
    return kept


def kept_errors(stored: dict[str, Any], fresh: dict[str, Any], checks: dict[str, Any]) -> dict[str, Any]:
    """The stored and fresh errors, the fresh one winning, of the checks that still miss."""
    errors = {**stored.get("errors", {}), **fresh.get("errors", {})}
    return {name: error for name, error in errors.items() if checks.get(name) is not True}


def held_checks(redis: "StoreClient", report: dict[str, Any]) -> dict[str, Any]:
    """A check that passed at join stays passed; a check still missing takes the fresh probe and its error. Once
    every error recovered the errors are empty, so the caller's merge drops the stored ones."""
    stored: dict[str, Any] = report["checks"]
    fresh = cheap_checks(redis, report)
    held = {name: stored.get(name) is True or passed for name, passed in fresh.items() if name != "errors"}
    kept = kept_errors(stored, fresh, {**stored, **held})
    return {**held, "errors": kept} if kept or "errors" in stored else held


def keep_ended(redis: "StoreClient", hive: str, rows: dict[str, str], ends: dict[str, int | None], at: int) -> None:
    with redis.pipeline(transaction=False) as pipe:
        for execution, ended_at in ends.items():
            if ended_at is not None and (left := ended_at + ENDED_MS - at) > 0:
                pipe.set(ended_key(hive, execution), rows[execution], px=left, nx=True)
        pipe.execute()


def clear_ended(redis: "StoreClient", hive: str, at: int) -> None:
    """Move out the ended rows an older release left, writing the hash anew since a split NATS hash never rejoins."""
    from scripts.storage.errors import Changed

    with redis.pipeline() as pipe:
        try:
            pipe.watch(key(hive))
            rows: dict[str, str] = pipe.hgetall(key(hive))
            ends = {execution: json.loads(raw).get("ended_at") for execution, raw in rows.items()}
            keep_ended(redis, hive, rows, ends, at)
            pipe.multi()
            pipe.delete(key(hive))
            if still_open := {execution: raw for execution, raw in rows.items() if ends[execution] is None}:
                pipe.hset(key(hive), mapping=still_open)
            pipe.execute()
        except Changed:
            return


def heartbeat(redis: "StoreClient", hive: str, at: int) -> None:
    from scripts.hive import master_google
    from scripts.storage.errors import Changed

    listed = listing(redis, hive)
    if any("ended_at" in report for report in listed):
        clear_ended(redis, hive, at)
    reports = [report for report in listed if report["status"] == "running"]
    for report in end_gone(redis, hive, end_restarted(redis, hive, reports, at), at):
        if at - report["heartbeat_at"] < HEARTBEAT_MS:
            continue
        checks = held_checks(redis, report)
        with redis.pipeline() as pipe:
            try:
                pipe.watch(key(hive))
                raw = pipe.hget(key(hive), report["execution_id"])
                current = json.loads(raw) if raw else {}
                if current != report:
                    continue
                updated = graded(
                    {
                        **report,
                        "checks": {**report["checks"], **checks},
                        "heartbeat_at": at,
                        "master_google": master_google.reported(report),
                    }
                )
                pipe.multi()
                pipe.hset(key(hive), report["execution_id"], json.dumps(updated))
                pipe.execute()
            except Changed:
                continue
