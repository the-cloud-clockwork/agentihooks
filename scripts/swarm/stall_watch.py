"""Stall watchdog: each tick holds every open swarm pull request and every lane against a limit.

A pull request left green and unqueued, red with no push, without a live owner, or unmergeable, and a ready task left
unclaimed while its lane is full and accounts show free seats, raise an alert; the watchdog never reopens or stops a task. Every alert reaches the master's inbox and the health findings;
one still open two more limits later reaches the operator's Priorities and ntfy.
"""

import base64
import functools
import http.client
import json
import os
import sys
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, fields
from typing import Any, cast

from scripts.hive import join_report
from scripts.inbox.store import CLOSED, InboxError, InboxStore, Item
from scripts.swarm import capacity, freeze, idle, outage, ready, timing, waits
from scripts.swarm.health.findings import MINUTE_MS, Finding
from scripts.swarm.ledger_events import Mail, PullRequest
from scripts.swarm.store import AgentRecord, RedisStore

KIND = "stall"
SENDER = "swarm"
HELD = ("claimed", "pr")
NTFY = "AGENTIHOOKS_STALL_NTFY_URL"
NTFY_USER, NTFY_PASS = "NTFY_USER", "NTFY_PASS"
ANTON_ALERTS = "https://ntfy.homeofanton.com/anton-alerts"
TITLE, AUTHORIZATION, TIMEOUT_S = "Title", "Authorization", 10
QUEUED, SEEN, ALERTS, ALERTED_KEY = "stall-queued", "stall-seen", "stall-alerts", "stall-alerted"
ANSWERED, UNSENT = "stall-answered", "unsent"
NOT_TRIED = "sent on the next pass, since another alert of this pass was refused"
LANES = ("eng", "ci", "review")
FINISHED, STOPPED, DONE, UNCLAIMED = "finished", "stopped", "done", "unclaimed"
ENV = {
    "green": "AGENTIHOOKS_STALL_GREEN_MINUTES",
    "red": "AGENTIHOOKS_STALL_RED_MINUTES",
    "owner": "AGENTIHOOKS_STALL_OWNER_MINUTES",
    "unmergeable": "AGENTIHOOKS_STALL_UNMERGEABLE_MINUTES",
    "unclaimed": "AGENTIHOOKS_STALL_UNCLAIMED_MINUTES",
}
CASES = {
    "green": "green and not queued",
    "red": "red with no push",
    "owner": "owner not live",
    "unmergeable": "unmergeable or dropped from the queue",
    "unclaimed": "ready and unclaimed while its lane is full",
}
ALERTED = "alert only; lane caps belong to the operator and the master"
ACTION_REFS = {ALERTED: "alert"}
ALERT = (
    "Stall on swarm {slug}: task {task} ({title}) is {case} for {minutes} minutes. Pull request: {pr}. Owner: {owner}. "
    "Action: {action}. Answer by closing this item; still open in {wait} minutes, it goes to the operator."
)
OPERATOR = "Stall unanswered: task {task} {case} for {minutes} minutes, pull request {pr}, owner {owner}, {action}."


@dataclass(frozen=True)
class Limits:
    green: int = 10
    red: int = 15
    owner: int = 10
    unmergeable: int = 5
    unclaimed: int = 15


def limits(environ=None):
    env = os.environ if environ is None else environ
    values = {}
    for field in fields(Limits):
        raw = env.get(ENV[field.name])
        if raw and raw.isdigit() and int(raw) > 0:
            values[field.name] = int(raw)
    return Limits(**values)


def ntfy(
    url: str, title: str, text: str, environ: Mapping[str, str], opener: Callable[..., Any] = urllib.request.urlopen
) -> str:
    """An empty answer when posted, else why not."""
    headers = {TITLE: title, "User-Agent": "agentihooks"}
    user, password = environ.get(NTFY_USER), environ.get(NTFY_PASS)
    if user and password:
        headers[AUTHORIZATION] = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()
    request = urllib.request.Request(url, data=text.encode(), headers=headers)
    try:
        with opener(request, timeout=TIMEOUT_S):
            return ""
    except (OSError, ValueError, http.client.HTTPException) as exc:
        return f"ntfy failed: {exc}"


@dataclass(frozen=True)
class Watch:
    store: RedisStore
    slug: str
    ledger: object
    view: Callable
    live: frozenset
    retire: Callable
    claimable: Callable
    now_ms: int
    environ: dict | None = None
    post: Callable = ntfy
    reread: Callable | None = None


def _key(watch, name):
    return watch.store.key(watch.slug, name)


def stall_pass(watch: Watch, doc: dict[str, Any]) -> list[str]:
    limit = limits(watch.environ)
    mail = Mail(InboxStore(watch.store.redis), watch.store, watch.slug, doc)
    rows = {t["id"]: t for t in doc.get("tasks") or []}
    marks, seen, actions = watch.store.redis.hgetall(_key(watch, SEEN)), {}, []
    held = [task for task in rows.values() if task.get("state") in HELD and task.get("pr_url")]
    gone = watch.store.redis.smembers(_key(watch, QUEUED)) - {task["id"] for task in held}
    if gone:
        watch.store.redis.srem(_key(watch, QUEUED), *gone)
    ended = set(watch.store.redis.hkeys(_key(watch, ANSWERED))) - {task["id"] for task in held}
    if ended:
        watch.store.redis.hdel(_key(watch, ANSWERED), *ended)
    for task in held:
        if _waiting(watch, task, rows):
            _keep_alerted(watch, task, marks, seen)
            continue
        actions += _pull_request(watch, mail, task, limit, marks, seen)
    actions += _unclaimed(watch, mail, rows, limit, marks, seen)
    watch.store.redis.delete(_key(watch, SEEN))
    if seen:
        watch.store.redis.hset(_key(watch, SEEN), mapping=seen)
    return actions + _escalate(watch, rows, marks)


def _keep_alerted(watch: Watch, task: dict[str, Any], marks: dict[str, Any], seen: dict[str, int]) -> None:
    """Keep the start of a waiting task's stall that already alerted and still lasts; a start later than the alert is
    a new stall."""
    store, tid = watch.store, task["id"]
    raw = store.redis.hget(store.key(watch.slug, ALERTS), tid) or store.redis.hget(store.key(watch.slug, ANSWERED), tid)
    row = json.loads(raw or "{}")
    mark = f"{tid}:{row.get('case')}"
    if mark not in marks or int(marks[mark]) > row["at"]:
        return
    pull: PullRequest | None = watch.view(task["pr_url"])
    if pull is not None and _stall(watch, task, pull, marks, {}, _owner_record(watch, task))[0] == row["case"]:
        seen[mark] = int(marks[mark])


def _owner_record(watch: Watch, task: dict[str, Any]) -> AgentRecord | None:
    agents = watch.store.agents(watch.slug)
    return next((a for a in agents if a.name == task.get("claimed_by") and a.task == task["id"]), None)


def _waiting(watch: Watch, task: dict[str, Any], rows: dict[str, Any]) -> bool:
    tid, owner = task["id"], task.get("claimed_by")
    if any(dep != tid and rows.get(dep, {}).get("state") != "done" for dep in task.get("depends_on") or []):
        return True
    found = ready.record(watch.store, watch.slug, tid) if ready.awaiting(task) else None
    if (found or {}).get("on", {}).get("kind") == ready.RECOVER:
        return True
    declared = idle.wait(watch.store.redis, watch.slug, owner) if owner else None
    held = ((found or {}).get("dependency"), (declared or {}).get("on"))
    return any(on and waits.dependency(on, task, rows, watch.view) for on in held)


def _minutes(watch, since):
    return (watch.now_ms - since - outage.paused_ms(watch.slug, since, watch.now_ms)) // MINUTE_MS


def _since(watch, marks, seen, mark):
    seen[mark] = int(marks.get(mark, watch.now_ms))
    return seen[mark]


def _woken(watch, task):
    owner = task.get("claimed_by")
    return idle.woke(watch.store.redis, watch.slug, owner) if owner else 0


def _owner_since(agent: AgentRecord | None) -> int:
    """The later of the owner's start and launch, so a resumed owner's grace runs from its resume."""
    return max(agent.started_at, agent.launched_at) if agent else 0


def _stall(watch, task, pull, marks, seen, agent):
    tid, queued = task["id"], _key(watch, QUEUED)
    if pull.queued:
        watch.store.redis.sadd(queued, tid)
    dropped = watch.store.redis.sismember(queued, tid) and not pull.required_pending
    if not pull.queued and (pull.mergeable == "CONFLICTING" or dropped):
        if pull.draft or (agent is not None and agent.name in watch.live and agent.state == "working"):
            return None, None
        return "unmergeable", _since(watch, marks, seen, f"{tid}:unmergeable")
    marks_red = [mark for mark in (pull.pushed_at, pull.red_at) if mark is not None]
    if (
        pull.red
        and pull.resolved
        and not pull.queued
        and marks_red
        and not pull.latest_run_cancelled
        and not pull.stale_red
        and not pull.draft
    ):
        return "red", max(marks_red)
    if ready.awaiting(task):
        return None, None
    if pull.resolved and not pull.red and not pull.queued and not pull.draft:
        return "green", _since(watch, marks, seen, f"{tid}:green")
    if task.get("claimed_by") not in watch.live and not _hive_live(watch, agent):
        return "owner", _since(watch, marks, seen, f"{tid}:owner")
    return None, None


def _hive_live(watch, agent):
    report = join_report.read(watch.store.redis, agent) if agent is not None else {}
    beat = report.get("heartbeat_at") if report.get("status") == "running" else None
    return beat is not None and watch.now_ms - beat <= 2 * join_report.HEARTBEAT_MS


def _pull_request(
    watch: Watch, mail: Mail, task: dict[str, Any], limit: Limits, marks: dict[str, Any], seen: dict[str, int]
) -> list[str]:
    pull = watch.view(task["pr_url"])
    if pull is None:
        return []
    if pull.state != "OPEN":
        watch.store.redis.srem(_key(watch, QUEUED), task["id"])
        return []
    agent = _owner_record(watch, task)
    case, since = _judged(watch, task, pull, marks, seen, agent)
    if case is None or _minutes(watch, since) < getattr(limit, case):
        return []
    fresh = (watch.reread or watch.view)(task["pr_url"])
    if fresh is None or fresh.state != "OPEN":
        return []
    case, since = _judged(watch, task, fresh, marks, seen, agent)
    if case is None or _minutes(watch, since) < getattr(limit, case):
        return []
    return _reopen(watch, mail, task, case, since, limit)


def _judged(
    watch: Watch,
    task: dict[str, Any],
    pull: PullRequest,
    marks: dict[str, Any],
    seen: dict[str, int],
    agent: AgentRecord | None,
) -> tuple[str | None, int]:
    case, since = _stall(watch, task, pull, marks, seen, agent)
    if case is None:
        return None, 0
    if case != "owner":
        since = max(since, pull.pushed_at or 0, pull.red_at or 0, _owner_since(agent), _woken(watch, task))
    return case, since


def _reopen(watch: Watch, mail: Mail, task: dict[str, Any], case: str, since: int, limit: Limits) -> list[str]:
    """Alert on a held task still stalled under the same owner; the watchdog never reopens or stops it."""
    tid, owner = task["id"], task.get("claimed_by") or ""
    fresh = watch.ledger.task(watch.slug, tid) or {}
    if fresh.get("state") not in HELD or (fresh.get("claimed_by") or "") != owner:
        return []
    if case in {"green", "owner"} and ready.awaiting(fresh):
        return []
    if outage.held(watch.store, watch.slug, owner or None):
        return []
    return _alert(watch, mail, dict(task), case, since, ALERTED, limit)


def _earlier(inbox, raw):
    if not raw:
        return []
    item = json.loads(raw)["item"]
    return [item] if _open(inbox, item) else []


def _alert(
    watch: Watch, mail: Mail, task: dict[str, Any], case: str, since: int, action: str, limit: Limits
) -> list[str]:
    tid, wait, inbox = task["id"], 2 * getattr(limit, case), mail.inbox
    raw = watch.store.redis.hget(_key(watch, ALERTS), tid)
    earlier = _earlier(inbox, raw)
    ref = f"{watch.slug}:stall:{tid}:{case}:{since}:{ACTION_REFS[action]}"
    last = json.loads(raw or watch.store.redis.hget(_key(watch, ANSWERED), tid) or "{}")
    if action == ALERTED and ((earlier and last["case"] == case) or last.get("ref") == ref):
        return []
    for item in earlier:
        inbox.settle_everywhere(item, SENDER, DONE, f"the stall is now {CASES[case]}")
    minutes = _minutes(watch, since)
    row = {
        "task": tid,
        "case": case,
        "pr": task.get("pr_url") or "none",
        "owner": task.get("claimed_by") or "nobody",
        "minutes": minutes,
        "action": action,
        "limit": getattr(limit, case),
        "at": watch.now_ms,
        "ref": ref,
    }
    if case == UNCLAIMED:
        row["lane"] = task.get("lane", "")
    address = mail.owner(f"tasks/{tid}")
    text = ALERT.format(
        slug=watch.slug, title=task.get("title") or "no title", wait=wait, **{**row, "case": CASES[case]}
    )
    sent = cast(Item, inbox.send(SENDER, address, text, ref=ref))
    row["item"] = sent.id
    watch.store.redis.hset(_key(watch, ALERTS), tid, json.dumps(row))
    return [f"stall: task {tid} {CASES[case]} for {minutes} minutes, {action}; told {sent.address}"]


def _lane_full(watch, lane, decision):
    if watch.store.redis.hget(watch.store.key(watch.slug, "config"), "scaling") == "manual":
        return False
    configured = (decision.get("configured") or {}).get(lane, 0)
    working = [a for a in watch.store.agents(watch.slug) if a.lane == lane and a.state != FINISHED]
    return configured > 0 and len(working) >= configured


def _lane_tasks(watch, rows, lane):
    tasks = [rows.get(task["id"], task) for task in watch.claimable(lane)]
    return [task for task in tasks if task.get("state", "open") == "open" and not task.get("claimed_by")]


def ready_lanes(
    slug: str, store: RedisStore, ledger: Any, doc: dict[str, Any], now_ms: int
) -> Callable[[str], list[dict[str, Any]]]:
    """Each lane's ready tasks as the capacity decision counts its demand: a watched focus and a fresh placement
    refusal hold the same tasks from the alert."""

    @functools.cache
    def lanes() -> dict[str, list[dict[str, Any]]]:
        ready = capacity.ready_work(slug, store, freeze.watched(slug, store, ledger, doc))[1]
        return capacity.placement_ready(store, slug, ready, now_ms)[0]

    return lambda lane: lanes()[lane]


def _unclaimed(
    watch: Watch, mail: Mail, rows: dict[str, Any], limit: Limits, marks: dict[str, Any], seen: dict[str, int]
) -> list[str]:
    decision, key = capacity.read(watch.store, watch.slug), _key(watch, ALERTED_KEY)
    alerted, current, actions = watch.store.redis.hgetall(key), {}, []
    if sum((decision.get("placeable") or {}).values()) > 0:
        for lane in LANES:
            tasks = _lane_tasks(watch, rows, lane)
            if not tasks or not _lane_full(watch, lane, decision):
                continue
            since = current[lane] = str(_since(watch, marks, seen, f"{lane}:{UNCLAIMED}"))
            minutes = _minutes(watch, int(since))
            if minutes >= limit.unclaimed and alerted.get(lane) != since:
                task = {**tasks[0], "lane": lane}
                task["title"] = f"{task.get('title') or 'no title'}; {lane} lane: {len(tasks)} ready tasks"
                actions += _alert(watch, mail, task, UNCLAIMED, int(since), ALERTED, limit)
                alerted[lane] = since
    watch.store.redis.delete(key)
    kept = {lane: since for lane, since in alerted.items() if current.get(lane) == since}
    if kept:
        watch.store.redis.hset(key, mapping=kept)
    return actions


def _open(inbox: InboxStore, item_id: str) -> bool:
    try:
        return inbox.receiving(item_id).state not in CLOSED
    except InboxError:
        return False


def _unclaimed_moot(watch, rows, row, task, decision):
    lane = row.get("lane") or task.get("lane")
    if not _lane_full(watch, lane, decision):
        return f"the {lane} lane is no longer full"
    waiting = task.get("state", "open") == "open" and not task.get("claimed_by")
    if not _lane_tasks(watch, rows, lane) and not waiting:
        return f"task {row['task']} was claimed"
    return ""


def _lasting(watch: Watch, task: dict[str, Any], case: str, marks: dict[str, Any]) -> bool:
    """Whether the stall of a refused alert still holds; a pull request that cannot be read ends nothing."""
    if case == UNCLAIMED:
        return True
    if task.get("state") not in HELD or not task.get("pr_url"):
        return False
    pull: PullRequest | None = watch.view(task["pr_url"])
    if pull is None:
        return True
    return pull.state == "OPEN" and _stall(watch, task, pull, marks, {}, _owner_record(watch, task))[0] == case


def _send(watch: Watch, tid: str, row: dict[str, Any], text: str) -> str:
    """Post one alert to the operator. Its row is saved as sent before the post and as unsent once refused, so a pass
    that dies after an accepted post never sends it twice; the accepted line is printed at once for the same reason."""
    key, env = _key(watch, ALERTS), os.environ if watch.environ is None else watch.environ
    watch.store.redis.hset(key, tid, json.dumps({**row, UNSENT: False}))
    refused = str(watch.post(env.get(NTFY) or ANTON_ALERTS, f"Swarm {watch.slug} stall", text, env))
    if refused:
        watch.store.redis.hset(key, tid, json.dumps({**row, UNSENT: True}))
    else:
        timing.emit(sys.stdout, f"{watch.slug}: stall alert on task {tid} accepted")
    return refused


def _escalate(watch: Watch, rows: dict[str, Any], marks: dict[str, Any]) -> list[str]:
    """Raise each alert left unanswered to the operator once, and send a refused one again while its stall lasts. The
    first refusal ends the sends of the pass, so a receiver that is down never costs it more than one timeout."""
    inbox, key, actions, refused = InboxStore(watch.store.redis), _key(watch, ALERTS), [], ""
    decision = capacity.read(watch.store, watch.slug)
    for tid, raw in watch.store.redis.hgetall(key).items():
        row = json.loads(raw)
        task = rows.get(tid, {})
        moot = _unclaimed_moot(watch, rows, row, task, decision) if row["case"] == UNCLAIMED else ""
        is_open = _open(inbox, row["item"])
        if moot and is_open:
            inbox.settle_everywhere(row["item"], SENDER, DONE, moot)
        if moot or not is_open:
            watch.store.redis.hdel(key, tid)
            if row["case"] != UNCLAIMED:
                watch.store.redis.hset(_key(watch, ANSWERED), tid, raw)
            continue
        again = bool(row.get(UNSENT))
        if again and (refused or not _lasting(watch, task, row["case"], marks)):
            continue
        if not again and (row.get("escalated") or _minutes(watch, row["at"]) < 2 * row["limit"]):
            continue
        text = OPERATOR.format(**{**row, "case": CASES[row["case"]]})
        if not again:
            watch.ledger.priority(watch.slug, f"tasks/{tid}", text)
            row["escalated"] = watch.now_ms
        if refused:
            why = NOT_TRIED
            watch.store.redis.hset(key, tid, json.dumps({**row, UNSENT: True}))
        else:
            why = refused = _send(watch, tid, row, text)
        if not again:
            actions.append(f"stall on task {tid} unanswered, raised to the operator" + (f"; {why}" if why else ""))
        elif why:
            actions.append(f"stall alert on task {tid} refused again, sent once more on the next pass")
    return actions


def findings(store, slug):
    found = []
    for tid, raw in sorted(store.redis.hgetall(store.key(slug, "stall-alerts")).items()):
        row = json.loads(raw)
        found.append(
            Finding(
                KIND,
                tid,
                f"{CASES[row['case']]} for {row['minutes']} minutes",
                (f"pull request {row['pr']}", f"owner {row['owner']}", f"action: {row['action']}"),
                f"{row['limit']} minutes {CASES[row['case']]}",
                row["minutes"],
            )
        )
    return found
