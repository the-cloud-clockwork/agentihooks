"""What a restart of the front door's home machine left broken: read once, some minutes after its hive is back, and filed
as one task. A restart is a report whose process 1 started after the hive was last seen, so a restart of the hive service
alone is none, and neither is a clock corrected by less than the machine has run. The check launches nothing, sends
nothing and asks nobody."""

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from scripts.hive import reports
from scripts.hive.join_report import host
from scripts.packaging import stand_in_evidence
from scripts.scheduler import commands
from scripts.swarm import progress_email, seat_crons
from scripts.swarm.health import kept
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.swarm_v2 import masters, stand_in

KEY, HOME = "restart-check", "home"
SETTLE_MS = 20 * 60_000
LOOK_BACK_MS = 3 * 3600_000
MAIL_LATE_S = 900
SENDER = "swarm"
NOT_DUPLICATE = "each restart of the home machine is read on its own"
CONTRACT = {
    "must": "Everything the description names works again and its cause is fixed on dev",
    "check": "The same reading after the next restart of the machine, or a test that plays it",
    "judge": "front door master",
}


def run(slug: str, config: SwarmConfig, store: RedisStore, ledger: Any, now_ms: int) -> list[str]:
    """Note a restart of the home hive of ``slug``, and once it has been back for SETTLE_MS file what failed."""
    home = stand_in.home(store, config)
    report = reports.Reports(store.redis).read(home) if home else None
    if report is None:
        return []
    known, seen = kept.read(store, slug, KEY).get(HOME, {}), {"hive": home, "seen": report["observed_at"]}
    if known.get("hive") == home and report.get("started_at", 0) > known["seen"]:
        since = known.get("since", known["seen"])
        kept.write(store, slug, KEY, now_ms, HOME, {**seen, "since": since, "back": now_ms})
        return [f"the machine of hive {home} restarted; what failed is read in {SETTLE_MS // 60_000} minutes"]
    if known.get("hive") != home or "back" not in known:
        kept.write(store, slug, KEY, now_ms, HOME, seen)
        return []
    if now_ms - known["back"] < SETTLE_MS:
        kept.write(store, slug, KEY, now_ms, HOME, {**known, **seen})
        return []
    failed = failures(slug, config, store, home, report, known, now_ms)
    said = f"everything came back after the restart of hive {home}"
    if failed:
        task = f"restart-{home}-{report['started_at'] // 60_000}"
        if not ledger.task(slug, task):
            ledger.add_task(slug, _task(task, home, known, failed), SENDER)
        said = f"filed {task} for {len(failed)} failures after the restart of hive {home}"
    kept.write(store, slug, KEY, now_ms, HOME, seen)
    return [said]


def failures(
    slug: str,
    config: SwarmConfig,
    store: RedisStore,
    home: str,
    report: dict[str, Any],
    known: dict[str, Any],
    now_ms: int,
) -> list[str]:
    """Each thing that does not work after the restart, in plain words; empty when everything came back."""
    agents = store.agents(slug)
    lost = [agent.name for agent in agents if host(agent) == home and _lost(agent, report)]
    found = [f"{name} ran there before, neither came back nor ended, and waits for no decision" for name in lost]
    record = stand_in.current(store.redis, slug)
    if record.state:
        found.append(f"{record.seat} still does the front door's duties")
    elif not any(_leads(slug, agent) and stand_in.runs(store, agent, now_ms) for agent in agents):
        found.append("the front door seat has no working master")
    found += _silent_crons(slug, store, agents, known, now_ms)
    mail = progress_email.read(store, Path(config.repo).name, Path.home())
    check = progress_email.check_at(mail) if mail else None
    if check is not None and known["since"] / 1000 <= check < now_ms / 1000 - MAIL_LATE_S:
        found.append(f"the status mail due at the check of {_clock(int(check * 1000))} has not left")
    return found


def _leads(slug: str, agent: AgentRecord) -> bool:
    return masters.is_lead(slug, agent)  # pyright: ignore[reportUnknownMemberType]


def _lost(agent: AgentRecord, report: dict[str, Any]) -> bool:
    """Whether the agent began before the machine did, is meant to run and is in no report since."""
    began = agent.launched_at or agent.started_at
    meant = agent.state not in (*reports.GONE, *masters.GONE)
    return meant and began < report["started_at"] and agent.name not in report["names"]


def _silent_crons(
    slug: str, store: RedisStore, agents: list[AgentRecord], known: dict[str, Any], now_ms: int
) -> list[str]:
    """The standing seat crons with a slot while the machine was away, at most LOOK_BACK_MS back, and no firing."""
    views: list[dict[str, Any]] = commands.entries(seat_crons.document(store, slug), "cron")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    standing = {view["expression"] for view in views}
    names = [cron.name for cron in seat_crons.CRONS if cron.expression in standing]
    if not names:
        return []
    start = max(known["since"], known["back"] - LOOK_BACK_MS)
    read, _ = stand_in_evidence.crons(store, slug, agents, start, now_ms)
    found: list[str] = []
    for name in names:
        fired = {receipt["slot"] for receipt in read[name]["receipts"]}
        missed = [slot for slot in read[name]["slots"] if slot <= known["back"] and slot not in fired]
        if missed:
            found.append(f"the seat cron {name} did not fire at {', '.join(map(_clock, missed))}")
    return found


def _task(task: str, home: str, known: dict[str, Any], failed: list[str]) -> dict[str, Any]:
    away = f"last seen {_clock(known['since'])}, seen again {_clock(known['back'])}"
    return {
        "task": task,
        "title": f"Repair what the restart of the front door's home machine on {_day(known['back'])} left broken",
        "lane": "eng",
        "kind": "troubleshoot",
        "description": (
            f"The machine of hive {home} restarted: {away}. {SETTLE_MS // 60_000} minutes later the restart check of "
            f"the swarm tick still read these failures. {'. '.join(f'{n}) {line}' for n, line in enumerate(failed, 1))}. "
            "Prove the cause of each before any fix. Nobody restarts that machine to look at it again."
        ),
        "contract": dict(CONTRACT),
        "not_duplicate": NOT_DUPLICATE,
    }


def _day(at_ms: int) -> str:
    return datetime.fromtimestamp(at_ms / 1000, timezone.utc).strftime("%d %B")


def _clock(at_ms: int) -> str:
    return datetime.fromtimestamp(at_ms / 1000, timezone.utc).strftime("%d %B %H:%M UTC")
