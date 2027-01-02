"""swarm ready: an engineer hands its reviewed pull request to the tick and frees its seat.

The merge pass watches the pull request's checks, queues it on green, waits for the merge, then writes the done fields
swarm done writes and removes the worktree; a task of a kind other than code or ci is left open instead, with its
pull request and handoff kept, for the proof its kind needs. Red checks, a closed pull request or a queue ejection
reopen the task for the next engineer, who continues from the stored handoff.
"""

import json
import os
import sys
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from hashlib import sha256
from pathlib import Path
from time import monotonic
from typing import Any, cast

from scripts.gates import intent
from scripts.inbox.store import DuplicateItem, InboxStore
from scripts.swarm import (
    claim_order,
    done_gate,
    fresh_proof,
    idle,
    landing_stop,
    linked_issues,
    merge_queue,
    merge_release,
    name_wait,
    outage,
    pull_head,
    queue_exit,
    queue_record,
    stack,
    staged_compatibility,
    waits,
)
from scripts.swarm.ledger_client import LedgerRefused
from scripts.swarm.ledger_events import PullRequest
from scripts.swarm.store import ASSIST, MANUAL, AgentRecord, RedisStore, SwarmError
from scripts.swarm_ledger import ledger_alerts, ledger_kinds, merge_hold
from scripts.tick.deadline import Deadline, held_to

AWAITING = "merge"
FIX = claim_order.FIX
CONFLICT = "conflicts with dev and needs an update the swarm cannot make"
RECORDS = "ready"
UNBUILT = "unbuilt-close"
UNBUILT_TTL_S = 30 * 24 * 3600
GATED = ("code", "ci")
QUEUE_TRIES = 5
REFUSALS = ("GraphQL", "swarm merge queue operations require")
HOLDS = (
    "timed out",
    "error connecting to api.github.com",
    "HTTP 5",
    "the current pull request head must pass Tests",
    merge_queue.OWN_GATE,
    landing_stop.STOPPED,
)
REOPENED = (
    "Reopened by the swarm: its pull request {url} {what}. The next engineer continues it from the handoff its "
    "engineer left."
)
REQUEUED = (
    "The swarm queued {url} again: it left the merge queue while green and no merge group run of its own failed, "
    "so the task keeps its claim."
)
HEAD_RED = "left the merge queue red"
OWN_RED = "left the merge queue red in its own merge group run"
UNREAD_EXIT = "left the merge queue green and its merge group runs could not all be read"
DROPPED_GREEN = "left the merge queue green and was dropped again after {tries} requeues"
BACKOFF_MS = 60_000
RECOVER = "recover"
ALERT_SOURCE = ledger_alerts.MERGE
TRANSIENT = "unmergeable without a conflict; the unchanged head is queued again once it reads mergeable and green"
STUCK = "stayed unmergeable after leaving the merge queue"
MOVED = "changed its head after leaving the merge queue"
DEQUEUED = (
    "The swarm took {url} out of the merge queue: GitHub marked it unmergeable without a conflict. It queues the "
    "unchanged head again once it reads mergeable and green, so the task keeps its claim."
)
RECOVERED = "The swarm queued {url} again: its unmergeable state cleared on the unchanged green head."
REQUEUE_FAILED = "The swarm could not queue {url} again for task {task} after a transient unmergeable state: {why}"
GAVE_UP = "The swarm gave up queueing {url} again for task {task}: it stayed unmergeable or not green; reopened."
GREEN_HOLD_MS = 20 * 60_000
STALLED = "stayed green and unqueued for {minutes} minutes while the merge pass could not queue it"
PROOF = (
    "The swarm merged {url}. This {kind} task stays open for its proof; the next engineer continues it from the "
    "handoff its engineer left."
)
HELD = "{slug}: merge pass holds task {task} {url}: {reason}"
ROOMLESS = (
    "The swarm holds {url} out of the merge queue while the queue holds {building} entries building or waiting, the "
    "most this swarm allows. It queues the pull request once an entry leaves the queue, so the task keeps its claim."
)
QUEUE_UNREAD = "GitHub did not answer a read of the merge queue"
FULL = "the merge queue holds {building} entries building or waiting and this swarm allows {limit}"
UNREAD = "GitHub did not answer a read of its pull request"
DEPENDS = "it waits on its dependency {target}"
CHECKS_RUN = "its required checks have not all finished"
GATE_HELD = "its {gate} never passed"
HEAD_MOVED = "its head moved, so its checks are read again on the new head"
NOT_GREEN = "GitHub does not read every required check green on its head"
IN_QUEUE = "it waits in the merge queue"
BACKOFF = "it queues again after its backoff"
WORD = "it is held for the word of {seat}"
WINDOW = "it is held for the UTC window {earliest} to {latest}"
RESTACK = "its owner was told to restack it: {problem}"
CLEARED = "its merge problem cleared on a fresh read"
OWNED = "a live agent still owns it"
UNRELEASED = "the ledger or its ready record changed before the swarm could release it"
SPLIT = "the done gate refuses its split pull requests"
PARTS_EVENT = "swarm_merge_pass_parts"
NAMED = "named landed fixes"
UNNAMED = "unnamed landed fixes"
MERGED = "merged pull requests"
UNMERGEABLE = "unmergeable pull requests"
ADVANCES = "advances"
DEPENDENTS = "dependents"
PARTS = (NAMED, UNNAMED, MERGED, UNMERGEABLE, ADVANCES, DEPENDENTS)
LANDING_SHARE = 1 / 3
CLOSING_SHARE = LANDING_SHARE / 4


def awaiting(task):
    return task.get("state") == "pr" and task.get("awaiting") == AWAITING


def record(store, slug, task_id):
    raw = store.redis.hget(store.key(slug, RECORDS), task_id)
    return json.loads(raw) if raw else None


def save(store, slug, task_id, found):
    store.redis.hset(store.key(slug, RECORDS), task_id, json.dumps(found))


def forget(store, slug, task_id):
    store.redis.hdel(store.key(slug, RECORDS), task_id)


def held_record(url: str, head: str, worktree: str, agent: str, at: int) -> dict[str, Any]:
    return {
        "url": url,
        "head": head,
        "worktree": worktree,
        "agent": agent,
        "at": at,
        "on": {"kind": "checks", "target": url, "head": head},
    }


def _git(*args):
    done = stack.shell(["git", *args])
    if done.returncode != 0:
        raise SwarmError(f"git {args[0]} failed: {done.stderr.strip()}")
    return done.stdout.strip()


def _draft_refusal(url: str, pull: PullRequest) -> str:
    """Return why swarm ready refuses ``pull`` as a draft, or an empty string when it is ready for review.

    A GitLab merge request carries its draft flag in its own read; a GitHub pull request is asked through its
    source control port.
    """
    if pull_head.gitlab_link(url):
        return f"pull request {url} is a draft; mark it ready for review in GitLab first" if pull.draft else ""
    try:
        provider, reference = stack.source_control(url)
        draft = provider.change(reference, deadline=Deadline.after(stack.PORT_SECONDS)).draft
    except stack.PORT_ERRORS as exc:
        raise SwarmError(
            f"cannot read whether pull request {url} is a draft; run swarm ready again when it answers"
        ) from exc
    return f"pull request {url} is a draft; mark it ready for review with gh pr ready first" if draft else ""


def check(
    row: dict, agent: AgentRecord, autonomy: str, github: Callable, now_ms: int, previous: dict | None = None
) -> dict:
    """The record of a task that may go ready, or SwarmError naming why it may not."""
    if autonomy in (MANUAL, ASSIST):
        raise SwarmError(
            f"this swarm runs at {autonomy} autonomy, where the operator approves each merge; "
            "follow the ship steps in your prompt"
        )
    url = str(row.get("pr_url") or "")
    if not url:
        raise SwarmError("record the pull request with swarm pr before swarm ready")
    pull = github(url)
    if pull is None or not pull.head:
        raise SwarmError(f"cannot read pull request {url} from GitHub; run swarm ready again when it answers")
    if pull.state == "MERGED":
        raise SwarmError(f"pull request {url} is merged; close the task with swarm done")
    if pull.state != "OPEN":
        raise SwarmError(f"pull request {url} is {pull.state.lower()}; swarm ready carries an open pull request")
    refusal = "" if merge_hold.seat(row) else _draft_refusal(url, pull)
    if refusal:
        raise SwarmError(refusal)
    staged_compatibility.require(url, pull.head, pull.body)
    top = _checkout(url, pull.head, previous)
    found = held_record(url, pull.head, top, agent.name, now_ms)
    if pull.queued:
        found["on"], found["queued_at"] = {"kind": "merge", "target": url}, now_ms
    return found


def _checkout(url, head, previous):
    try:
        top = stack.worktree()
    except SwarmError:
        if not previous or previous.get("url") != url or previous.get("head") != head:
            raise
        return previous.get("worktree", "")
    if _git("status", "--porcelain"):
        raise SwarmError("the worktree holds uncommitted changes; commit and push them first")
    if _git("rev-parse", "HEAD") != head:
        raise SwarmError("the pull request head is not this worktree's head; push your last commit before swarm ready")
    return top


def continuation(store: RedisStore, slug: str, task_id: str) -> dict | None:
    previous = record(store, slug, task_id)
    if previous:
        return previous
    envelope = store.handoff_envelope(slug, task_id) or {}
    pull = envelope.get("pull_request")
    if not isinstance(pull, dict):
        return None
    top = envelope.get("worktree", "")
    return {
        "url": pull.get("url"),
        "head": envelope.get("remote_head"),
        "worktree": top if Path(top).is_absolute() else "",
    }


def release(store, slug, task_id, found, ledger, by, github):
    from scripts.swarm import idle

    held = idle.wait(store.redis, slug, by)
    if held and held["until"] > found["at"]:
        on = held.get("on", {})
        rows = waits.named_tasks(on.get("kind"), on.get("target"), task_id, lambda wanted: ledger.task(slug, wanted))
        if waits.dependency(on, {"id": task_id, "pr_url": found["url"]}, rows, github):
            found["dependency"] = on
    save(store, slug, task_id, found)
    ledger.update_task(slug, task_id, {"state": "pr", "awaiting": AWAITING}, by=by)


def queue_hold(
    store: Any,
    slug: str,
    agent: AgentRecord | None,
    url: str,
    result: dict[str, Any],
    ledger: Callable[[], Any],
    clock: Callable[[], int],
) -> None:
    from scripts.swarm import ledger_events

    if agent is None or not result.get("waiting"):
        return
    head = result["head"]
    previous = record(store, slug, agent.task)
    found = held_record(url, head, _checkout(url, head, previous), agent.name, clock())
    release(store, slug, agent.task, found, ledger(), agent.name, ledger_events.view)


def withdraw(store, slug, task_id, ledger, by):
    forget(store, slug, task_id)
    ledger.update_task(slug, task_id, {"awaiting": ""}, by=by)


@dataclass
class Room:
    """The building merge queue entry limit of one merge pass, 0 for no limit, with the dev merge queue reader it
    asks and the entries it read per repository."""

    limit: int = 0
    read: Callable[[str], int | None] = merge_queue.building
    entries: dict[str, int | None] = field(default_factory=dict)

    def building(self, url: str) -> int | None:
        """The entries the dev merge queue of ``url``'s repository builds or waits to build, read at most once per
        pass and repository and raised by each pull request this pass queued there; None when GitHub did not answer."""
        repository = url.rpartition("/pull/")[0]
        if repository not in self.entries:
            self.entries[repository] = self.read(url)
        return self.entries[repository]

    def took(self, url: str) -> None:
        """Count one pull request this pass queued in ``url``'s repository as one more building entry."""
        repository = url.rpartition("/pull/")[0]
        found = self.entries.get(repository)
        if found is not None:
            self.entries[repository] = found + 1


@dataclass(frozen=True)
class Pass:
    store: object
    slug: str
    ledger: object
    github: Callable
    reread: Callable
    now_ms: int
    queue: Callable = merge_queue.operate
    exits: Callable = queue_exit.own_failures
    journal: Callable = queue_record.Journal
    room: Room = field(default_factory=Room)
    draft: Callable[[str, bool], None] = merge_release.set_draft
    proof_ends: Deadline | None = None


class _Kept(LedgerRefused):
    """The refusal an earlier pass was given, which stands while neither the task nor the running build changed."""


@dataclass
class _Parts:
    """The count and seconds of each part of one merge pass."""

    began: float = field(default_factory=lambda: monotonic())
    counts: dict[str, int] = field(default_factory=lambda: dict.fromkeys(PARTS, 0))
    seconds: dict[str, float] = field(default_factory=lambda: dict.fromkeys(PARTS, 0.0))
    refusals: list[dict[str, str]] = field(default_factory=list)
    kept: list[dict[str, str]] = field(default_factory=list)

    @contextmanager
    def timed(self, part: str) -> Iterator[None]:
        """Count one task of ``part`` and add the seconds its work takes, also when it raises."""
        began = monotonic()
        try:
            yield
        except (fresh_proof.Unasked, _Kept):
            self.counts[part] -= 1
            raise
        finally:
            self.counts[part] += 1
            self.seconds[part] += monotonic() - began

    def refused(self, task_id: str, refusal: LedgerRefused) -> str:
        told = self.kept if isinstance(refusal, _Kept) else self.refusals
        told.append({"task": task_id, "reason": str(refusal)})
        return f"task {task_id} write refused: {refusal}"

    def tell(self, slug: str) -> None:
        """Log one line with every part and the seconds of the whole pass."""
        parts = {part: {"count": self.counts[part], "seconds": round(self.seconds[part], 3)} for part in PARTS}
        line = {"event": PARTS_EVENT, "slug": slug, "wall_s": round(monotonic() - self.began, 3), "parts": parts}
        if self.refusals:
            line["refusals"] = self.refusals
        if self.kept:
            line["kept_refusals"] = self.kept
        print(json.dumps(line), file=sys.stderr, flush=True)


def merge_pass(run: Pass, rows: Mapping[str, dict[str, Any]], deadline: Deadline | None = None) -> list[str]:
    """Run one merge pass, finishing each begun row and retaining the rest when its deadline expires."""
    parts = _Parts()
    try:
        return _merge_rows(run, rows, parts) if deadline is None else _bounded_rows(run, rows, parts, deadline)
    finally:
        parts.tell(run.slug)


def _merge_rows(run: Pass, rows: Mapping[str, dict[str, Any]], parts: _Parts) -> list[str]:
    actions: list[str] = []
    closed: set[str] = set()
    for task_id, row in _turns(run, rows):
        try:
            actions += _merge_row(run, rows, task_id, dict(row), closed, parts)
        except LedgerRefused as exc:
            actions.append(parts.refused(task_id, exc))
    return actions + _dependents(run, rows, closed, parts)


class _Landings:
    """The landed fixes only GitHub can judge, in the order of their turns, kept in the store between passes."""

    def __init__(self, run: Pass) -> None:
        self.redis = cast(RedisStore, run.store).redis
        self.key = cast(RedisStore, run.store).key(run.slug, "merge_landings")
        raw = self.redis.get(self.key)
        self.waiting: list[str] = json.loads(raw) if raw else []
        self.cut_key = cast(RedisStore, run.store).key(run.slug, "merge_landings_cut")

    def _save(self) -> None:
        if self.waiting:
            self.redis.set(self.key, json.dumps(self.waiting))
        else:
            self.redis.delete(self.key)

    def add(self, task_id: str) -> None:
        if task_id not in self.waiting:
            self.waiting.append(task_id)
            self._save()

    def turns(self, share: Deadline) -> Iterator[str]:
        """Each next landing until the share is spent, its turn given up before it is asked about. The one the share
        ended on goes behind all others of the next pass."""
        if cut := self.redis.get(self.cut_key):
            self.waiting.sort(key=lambda task_id: task_id == cut)
            self._save()
            self.redis.delete(self.cut_key)
        while self.waiting and not share.expired:
            task_id = self.waiting.pop(0)
            self._save()
            yield task_id
            if share.expired:
                self.redis.set(self.cut_key, task_id)


def _bounded_rows(run: Pass, rows: Mapping[str, dict[str, Any]], parts: _Parts, deadline: Deadline) -> list[str]:
    share = deadline.remaining * LANDING_SHARE
    proofs = Deadline(deadline.expires_at - deadline.remaining * CLOSING_SHARE, deadline.clock)
    landings = _Landings(run)
    store = cast(RedisStore, run.store)
    key = store.key(run.slug, "merge_remaining")
    raw = store.redis.get(key)
    state: dict[str, Any] = json.loads(raw) if raw else {"rows": None, "closed": [], "dependents": None}
    if state["rows"] is None:
        state["rows"] = [task_id for task_id, _ in _turns(run, rows)]
    closed: set[str] = set(state["closed"])
    actions: list[str] = []
    for stage in ("rows", "dependents"):
        if stage == "dependents" and state[stage] is None:
            state[stage] = list(rows) if closed else []
        pending = cast(list[str], state[stage])
        for index, task_id in enumerate(pending):
            if task_id not in rows:
                continue
            if deadline.expired:
                state[stage] = pending[index:]
                state["closed"] = sorted(closed)
                store.redis.set(key, json.dumps(state))
                return actions
            try:
                if stage == "rows":
                    with fresh_proof.kept_only(rows[task_id].get("awaiting") == fresh_proof.FRESH):
                        held = replace(run, proof_ends=proofs.child(share))
                        actions += _merge_row(held, rows, task_id, dict(rows[task_id]), closed, parts)
                else:
                    actions += _dependents(run, {task_id: rows[task_id]}, closed, parts)
            except fresh_proof.Unasked:
                landings.add(task_id)
            except LedgerRefused as exc:
                actions.append(parts.refused(task_id, exc))
        state[stage] = []
    store.redis.delete(key)
    proofs = proofs.child(share)
    return actions + _ask_landings(replace(run, proof_ends=proofs), rows, parts, landings.turns(proofs), closed)


def _ask_landings(
    run: Pass, rows: Mapping[str, dict[str, Any]], parts: _Parts, turns: Iterator[str], closed: set[str]
) -> list[str]:
    """Judge the landings whose turn it is, asking GitHub. The next pass starts a new round that tells the dependents
    of those closed here."""
    store = cast(RedisStore, run.store)
    actions: list[str] = []
    late: set[str] = set()
    for task_id in turns:
        row = rows.get(task_id, {})
        if row.get("awaiting") != fresh_proof.FRESH or task_id in closed:
            continue
        try:
            actions += _merge_row(run, rows, task_id, dict(row), late, parts)
        except LedgerRefused as exc:
            actions.append(parts.refused(task_id, exc))
        finally:
            if late:
                state = {"rows": None, "closed": sorted(late), "dependents": None}
                store.redis.set(store.key(run.slug, "merge_remaining"), json.dumps(state))
    return actions


def _merge_row(
    run: Pass, rows: Mapping[str, dict[str, Any]], task_id: str, row: dict[str, Any], closed: set[str], parts: _Parts
) -> list[str]:
    from scripts.swarm import ledger_events, live_proof

    if live_proof.reason(row):
        live_proof.route(run.store, run.slug, row, ledger_events.SENDER)
        return []
    if row.get("awaiting") == fresh_proof.FRESH:
        if task_id not in closed:
            with parts.timed(NAMED if row.get(fresh_proof.FIELD) else UNNAMED):
                return _close_fresh(run, rows, row, closed)
        return []
    redrafted = _redraft(run, row)
    if row.get("awaiting") != AWAITING:
        actions = redrafted
        if row.get("state") == "pr" and row.get("pr_url"):
            pull = run.github(row["pr_url"])
            if pull is not None and pull.state == "OPEN" and pull.merge_problem:
                found = {"url": row["pr_url"], "agent": row.get("claimed_by")}
                with parts.timed(UNMERGEABLE):
                    actions += _unmergeable(run, row, found, pull)
            if pull is not None and pull.state == "MERGED" and task_id not in closed:
                with parts.timed(MERGED):
                    actions += _close_merged(run, rows, row, closed)
        return actions
    found = record(run.store, run.slug, task_id)
    if not awaiting(row) or found is None or found["agent"] != row.get("claimed_by"):
        return redrafted + _leave(run, task_id, row)
    with parts.timed(ADVANCES):
        return redrafted + _advance(run, rows, row, found, closed)


def _redraft(run: Pass, row: dict[str, Any]) -> list[str]:
    """Take the open pull request of a held task out of the merge queue and put it back into draft."""
    url = row.get("pr_url") or ""
    if not merge_hold.seat(row) or not url or row.get("state") not in ("claimed", "pr"):
        return []
    cached = run.github(url)
    if cached is None or cached.state != "OPEN" or (cached.draft and not cached.queued):
        return []
    pull = run.reread(url)
    if pull is None or pull.state != "OPEN" or (pull.draft and not pull.queued):
        return []
    try:
        if pull.queued:
            run.queue("dequeue", url, journal=_journal(run, row["id"], url))
        if not pull.draft:
            run.draft(url, True)
    except SwarmError as exc:
        return [f"could not put {url} of held task {row['id']} back into draft: {exc}"]
    return [f"put {url} of held task {row['id']} back into draft"]


def _withheld(run: Pass, row: dict[str, Any], url: str) -> bool:
    return bool(merge_hold.seat(row) or merge_hold.window_refusal(row, url, run.now_ms))


def _hold_reason(row: dict[str, Any]) -> str:
    if seat := merge_hold.seat(row):
        return WORD.format(seat=seat)
    release = row[merge_hold.RELEASE]
    return WINDOW.format(earliest=release["earliest"], latest=release["latest"])


def _held(run: Pass, row: dict[str, Any], found: dict[str, Any], pull: Any) -> list[str]:
    """Keep a handed over task until the word of its seat and its release window: red checks still reopen it, green
    ones queue nothing."""
    found.pop("green_since", None)
    if found["on"]["kind"] != "checks":
        found["on"] = {"kind": "checks", "target": found["url"], "head": pull.head}
    if pull.red:
        return _checks(run, row, found, pull)
    save(run.store, run.slug, row["id"], found)
    return _hold(run, row, found["url"], _hold_reason(row))


def _undraft(run: Pass, row: dict[str, Any], found: dict[str, Any]) -> tuple[list[str], bool]:
    """Mark the draft of a released task ready for review, once for each release, so a later draft stays one; the flag
    says whether the pass may go on with it."""
    url = found["url"]
    at = merge_hold.released(row, url)
    if not at or found.get("undrafted") == at:
        return [], True
    pull = run.reread(url)
    if pull is None:
        return _hold(run, row, url, UNREAD), False
    try:
        if pull.draft:
            run.draft(url, False)
    except SwarmError as exc:
        return [f"could not mark {url} ready for review for task {row['id']}: {exc}"], False
    found["undrafted"] = at
    save(run.store, run.slug, row["id"], found)
    return ([f"marked {url} ready for review for task {row['id']}"] if pull.draft else []), True


def _judged(row: dict[str, Any]) -> str:
    """The task and the running build a close is judged by, empty when the build cannot be told."""
    build = fresh_proof.build()
    return sha256(json.dumps([row, build], sort_keys=True).encode()).hexdigest() if build else ""


def _stands(run: Pass, row: dict[str, Any]) -> None:
    """Raise the refusal kept for the task when neither it nor the running build changed since."""
    store = cast(RedisStore, run.store)
    kept = store.redis.get(store.key(run.slug, UNBUILT, row["id"]))
    if not isinstance(kept, str):
        return
    judged, _, reason = kept.partition(" ")
    if judged == _judged(row):
        raise _Kept(reason)


def _keep(run: Pass, row: dict[str, Any], refusal: LedgerRefused) -> None:
    """Keep the refusal of a fix whose receipt passed and whose check the ledger's build lacks: nothing but the task or
    the build changes it. Without a receipt its tests alone may still close it, and one given while GitHub was silent
    about dev may end with its answer, so those two are asked again."""
    store, told = cast(RedisStore, run.store), str(refusal)
    if not ledger_alerts.awaits_build(told) or fresh_proof.UNSURE in told:
        return
    if not fresh_proof.passed(store.redis, run.slug, row):
        return
    if judged := _judged(row):
        store.redis.set(store.key(run.slug, UNBUILT, row["id"]), f"{judged} {refusal}", ex=UNBUILT_TTL_S)


def _close_fresh(run: Pass, rows: Mapping[str, dict[str, Any]], row: dict[str, Any], closed: set[str]) -> list[str]:
    """Close a merged fix once a session started after its release has shown its check passing. A landing that names no
    check is judged until the slave seat was asked for the name, then left alone until the name is set."""
    store = cast(RedisStore, run.store)
    unnamed = not row.get(fresh_proof.FIELD)
    if row.get("state") not in ("open", "pr") or (unnamed and name_wait.asked(store, run.slug, row)):
        return []
    _stands(run, row)
    with held_to(run.proof_ends):
        if refused := fresh_proof.require(store.redis, run.slug, row):
            return name_wait.ask(store, run.slug, row) if unnamed and fresh_proof.NAMELESS in refused else []
    task_id, url = row["id"], row.get("pr_url", "")
    fields = {"state": "done", "pr_url": url, "awaiting": ""}
    try:
        live = run.ledger.update_task(
            run.slug, task_id, fields, if_state=("open", "pr"), if_match={"awaiting": fresh_proof.FRESH}
        )
    except LedgerRefused as exc:
        _keep(run, row, exc)
        raise
    if live.get("state") != "done":
        return []
    finished = [task_id]
    for member in row.get("group_members") or []:
        if member in rows and rows[member].get("state") != "done":
            run.ledger.update_task(run.slug, member, fields)
            finished.append(member)
    closed.update(finished)
    forget(run.store, run.slug, task_id)
    store.redis.delete(store.key(run.slug, UNBUILT, task_id))
    view = {**rows, **{done: {**rows[done], **fields} for done in finished}}
    return [f"task {task_id} done, a fresh session showed its fix", *linked_issues.settle(url, finished, view)]


def wait_fresh(
    ledger: Any, slug: str, row: dict[str, Any], fields: dict[str, Any], name: str, refused: SwarmError
) -> bool:
    """Leave the fix ``row`` that landed to its fresh session check with no agent, as the merge pass leaves a merged one.
    ``refused`` is the refusal of the close ``fields``: the ledger's, which registered the check as pending unless a hive
    sent it, whose check the merge pass registers, or the one of a landing that names no check. Any other refusal, a link
    that shows no landing, or a claim ``name`` no longer holds, leaves the task as it is."""
    check = row.get(fresh_proof.FIELD)
    waits = fresh_proof.WAITS.format(check=check) if check else fresh_proof.NAMELESS
    url = fields.get("pr_url") or row.get("pr_url") or ""
    if waits not in str(refused):
        if not check or fresh_proof.NAMELESS not in str(refused):
            return False
        if check not in fresh_proof.landed_checks({**row, "pr_url": url}) and not fresh_proof.on_dev(check):
            return False
    if not _landed(row, url):
        return False
    waiting = {**fields, "pr_url": url, "state": "open", "claimed_by": "", "awaiting": fresh_proof.FRESH}
    live = ledger.update_task(
        slug, row["id"], waiting, by=name, if_state=("claimed", "pr"), if_match={"claimed_by": name}
    )
    return all(live.get(key) == waiting[key] for key in ("state", "claimed_by", "awaiting", "pr_url"))


def _landed(row: dict[str, Any], url: str) -> bool:
    """Whether ``url`` is the commit of task ``row`` or, for a kind whose merged pull request the merge pass leaves open
    for its proof, a pull request that merged."""
    from scripts.swarm import ledger_events

    if fresh_proof.COMMIT_RE.match(url):
        return True
    if ledger_kinds.kind(row) in GATED or not fresh_proof.PULL_RE.match(url):
        return False
    pull = ledger_events.view(url)
    return pull is not None and pull.state == "MERGED"


def _turns(run: Pass, rows: Mapping[str, dict[str, Any]]) -> list[tuple[str, dict[str, Any]]]:
    """The rows in ledger order, except that under a building group limit the released rows trade places among their
    own slots: urgent and focused tasks first, then the longest released."""
    items = list(rows.items())
    slots = [index for index, (_, row) in enumerate(items) if row.get("awaiting") == AWAITING]
    if not run.room.limit or len(slots) < 2:
        return items
    turns = sorted((items[index] for index in slots), key=lambda item: _turn(run, item[1]))
    for index, item in zip(slots, turns, strict=True):
        items[index] = item
    return items


def _turn(run: Pass, row: dict[str, Any]) -> tuple[bool, int]:
    """The queue turn of released task ``row``: entitled tasks first, a refused focus read counting as not entitled,
    then by the time its ready record was written, now when it has none."""
    from scripts.swarm import queue_priority

    try:
        behind = not queue_priority.entitled(run.ledger, run.slug, [row])
    except (OSError, SwarmError):
        behind = True
    found = record(run.store, run.slug, row["id"])
    return behind, found["at"] if found else run.now_ms


def _roomless(run: Pass, row: dict[str, Any], found: dict[str, Any]) -> bool:
    """Hold task ``row`` when the dev merge queue builds the swarm's limit of groups or did not answer its read.

    A full queue restarts the green stall and tells the task once per hold; an unread queue keeps the stall running.
    """
    url, limit = found["url"], run.room.limit
    building = run.room.building(url) if limit else None
    if not limit or (building is not None and building < limit):
        found.pop("room", None)
        return False
    if building is None:
        _hold(run, row, url, QUEUE_UNREAD)
    else:
        found.pop("green_since", None)
        if not found.get("room"):
            found["room"] = True
            run.ledger.notice(run.slug, row["id"], ROOMLESS.format(url=url, building=building))
        _hold(run, row, url, FULL.format(building=building, limit=limit))
    save(run.store, run.slug, row["id"], found)
    return True


def _dependents(run: Pass, rows: Mapping[str, dict[str, Any]], closed: set[str], parts: _Parts) -> list[str]:
    """Read each open dependent pull request of a task this pass closed fresh and tell the live owners of one that
    no longer merges, so its restack starts before its queue turn."""
    actions: list[str] = []
    for task_id, row in rows.items():
        merged = sorted(closed.intersection([*(row.get("depends_on") or []), *(row.get("parked_on") or [])]))
        if not merged or task_id in closed or row.get("state") not in ("claimed", "pr") or not row.get("pr_url"):
            continue
        try:
            with parts.timed(DEPENDENTS):
                pull = _dependent_read(run, row["pr_url"])
                if pull is None or pull.state != "OPEN" or not pull.merge_problem:
                    continue
                if _working_owner(run, dict(row), pull):
                    actions.append(
                        f"task {task_id} {row['pr_url']} {pull.merge_problem} after task {merged[0]} merged, its owner was told"
                    )
        except LedgerRefused as exc:
            actions.append(parts.refused(task_id, exc))
    return actions


def _dependent_read(run: Pass, url: str) -> Any:
    """The cached read when it already shows an open pull request with a merge problem, so a notice the per task
    branch sent this pass carries the same inbox identity and is not sent twice; otherwise a fresh read."""
    cached = run.github(url)
    if cached is not None and cached.state == "OPEN" and cached.merge_problem:
        return cached
    return run.reread(url)


def _close_merged(run: Pass, rows: Mapping[str, dict[str, Any]], row: dict[str, Any], closed: set[str]) -> list[str]:
    """Close an unsplit code or ci task whose recorded pull request merged outside the merge pass.

    The ledger write releases tasks parked on it at the next placement read; its worktree stays with the owner
    that kept the seat, which removes it when it leaves.
    """
    task_id, url = row["id"], row["pr_url"]
    if row.get("awaiting") or ledger_kinds.kind(row) not in GATED:
        return []
    if ledger_kinds.after(row) and ledger_kinds.unmet(row):
        return []
    if row.get("split"):
        return []
    if (intent.Verdicts(run.slug, intent.NAME).read(task_id) or {}).get("verdict") == intent.FAIL:
        return []
    try:
        with held_to(run.proof_ends):
            waiting = fresh_proof.require_landed(run.store.redis, run.slug, row)
    except SwarmError as exc:
        return [f"task {task_id} stays open, {exc}"]
    if waiting:
        run.ledger.update_task(
            run.slug, task_id, {"awaiting": fresh_proof.FRESH}, if_state=("pr",), if_match={"pr_url": url}
        )
        return [f"{waiting}, {url} merged"]
    fields = {"state": "done", "pr_url": url, "awaiting": ""}
    live = run.ledger.update_task(run.slug, task_id, fields, if_state=("pr",), if_match={"pr_url": url})
    if live.get("state") != "done":
        return []
    finished = [task_id]
    for member in row.get("group_members") or []:
        if member in rows and rows[member].get("state") != "done":
            run.ledger.update_task(run.slug, member, fields)
            finished.append(member)
    closed.update(finished)
    run.store.clear_handoff(run.slug, task_id)
    forget(run.store, run.slug, task_id)
    view = {**rows, **{done: {**rows[done], **fields} for done in finished}}
    return [f"task {task_id} done, {url} merged", *linked_issues.settle(url, finished, view)]


def _leave(run, task_id, row):
    run.ledger.update_task(run.slug, task_id, {"awaiting": ""})
    forget(run.store, run.slug, task_id)
    who = row.get("claimed_by")
    return [f"task {task_id} left the merge pass" + (f": {who} works it" if who else "")]


def _advance(
    run: Pass, rows: Mapping[str, dict[str, Any]], row: dict[str, Any], found: dict[str, Any], closed: set[str]
) -> list[str]:
    url = found["url"]
    pull = run.github(url)
    if pull is None:
        return _hold(run, row, url, UNREAD)
    if pull.state == "MERGED":
        return _finish(run, rows, row, found, closed)
    if pull.state != "OPEN":
        return _reopen(run, row, found, "was closed without merging")
    if waits.dependency(found.get("dependency", {}), row, rows, run.github):
        return _hold(run, row, url, DEPENDS.format(target=found["dependency"].get("target")))
    if pull.merge_problem:
        return _unmergeable(run, row, found, pull)
    if _withheld(run, row, url):
        return _held(run, row, found, pull)
    marked, ready_now = _undraft(run, row, found) if pull.draft else ([], True)
    return marked + _pursue(run, rows, row, found, closed, pull) if ready_now else marked


def _pursue(
    run: Pass,
    rows: Mapping[str, dict[str, Any]],
    row: dict[str, Any],
    found: dict[str, Any],
    closed: set[str],
    pull: Any,
) -> list[str]:
    """Carry a mergeable pull request nobody holds through its recovery, checks or merge wait."""
    url, held = found["url"], found["on"]
    if held["kind"] == RECOVER:
        return _recover(run, row, found)
    stalled = _green_hold(run, row, found, pull)
    if stalled:
        return stalled
    if held["kind"] == "checks":
        return _checks(run, row, found, pull)
    outcome = waits.merge_resolution(held, run.github, run.reread, run.now_ms - found["queued_at"] < waits.FRESH_MS)
    if not outcome:
        save(run.store, run.slug, row["id"], found)
        return _hold(run, row, url, IN_QUEUE)
    if outcome == f"pull request {url}, now merged":
        return _finish(run, rows, row, found, closed)
    if outcome.startswith(f"pull request {url}, now green"):
        return _requeue(run, row, found, pull.head)
    red = outcome.startswith(f"pull request {url}, now red")
    return _reopen(run, row, found, HEAD_RED if red else "left the merge queue without merging")


def _hold(run: Pass, row: Mapping[str, Any], url: str, reason: str) -> list[str]:
    """Log why the merge pass leaves task ``row`` as it is this pass, and return no action."""
    print(HELD.format(slug=run.slug, task=row["id"], url=url, reason=reason), file=sys.stderr)
    return []


def _green_hold(run: Pass, row: dict[str, Any], found: dict[str, Any], pull: Any) -> list[str]:
    """Reopen a released task whose pull request read green and unqueued for ``GREEN_HOLD_MS``, outage time left out,
    while the merge pass could not queue it; a pull request reading otherwise restarts the hold. No action when the
    hold is short or the reopen is refused, so the pass carries on."""
    if pull.queued or pull.red or not pull.resolved or pull.draft:
        found.pop("green_since", None)
        return []
    since = found.setdefault("green_since", run.now_ms)
    held = run.now_ms - since - outage.paused_ms(run.slug, since, run.now_ms)
    if held < GREEN_HOLD_MS:
        return []
    return _reopen(run, row, found, STALLED.format(minutes=held // 60_000))


def _requeue(run: Pass, row: dict[str, Any], found: dict[str, Any], head: str) -> list[str]:
    """Queue a pull request dropped green from the merge queue again, or reopen its task when a merge group run of
    its own failed. Its merge group runs are read once per dropped head and queue entry and the verdict is kept in the
    ready record, so later passes, a full queue's holds among them, reuse it without reading them again."""
    task_id, url = row["id"], found["url"]
    verdict = found.get("dropped") or {}
    if verdict.get("head") != head or verdict.get("since") != found["queued_at"]:
        try:
            failures = run.exits(url, found["queued_at"])
        except SwarmError as exc:
            save(run.store, run.slug, task_id, found)
            return [f"could not read the merge group runs of {url} for task {task_id}: {exc}"]
        if failures is None:
            return _reopen(run, row, found, UNREAD_EXIT)
        verdict = found["dropped"] = {"head": head, "since": found["queued_at"], "failures": failures}
        save(run.store, run.slug, task_id, found)
    if verdict["failures"]:
        return _reopen(run, row, found, OWN_RED)
    if found.get("requeues", 0) >= QUEUE_TRIES:
        return _reopen(run, row, found, DROPPED_GREEN.format(tries=QUEUE_TRIES))
    actions = _queue(run, row, found)
    if actions == [f"queued {url} for task {task_id}"]:
        found["requeues"] = found.get("requeues", 0) + 1
        save(run.store, run.slug, task_id, found)
        run.ledger.comment(run.slug, task_id, REQUEUED.format(url=url), by="swarm")
    return actions


def _checks(run: Pass, row: dict[str, Any], found: dict[str, Any], pull: Any) -> list[str]:
    """Resolve a checks wait: reopen on a conflict or red checks, queue on green. A wait whose cached read is green
    asks the merge queue's room first, so a full queue holds it without its fresh and required checks reads."""
    if pull.mergeable == "CONFLICTING":
        return _reopen(run, row, found, CONFLICT)
    if pull.resolved and not pull.red and _roomless(run, row, found):
        return []
    before = found["on"].get("head")
    seen: list[Any] = []

    def reread(url: str) -> Any:
        """The pass's fresh read of ``url``, kept so a hold names the read the checks wait stopped on."""
        seen.append(run.reread(url))
        return seen[-1]

    outcome = waits.checks_resolution(found["on"], run.github, reread)
    if not outcome.startswith(f"checks on {found['url']}"):
        save(run.store, run.slug, row["id"], found)
        return _hold(run, row, found["url"], _checks_held(before, found["on"], seen[-1] if seen else pull))
    if outcome.startswith(f"checks on {found['url']}, now red"):
        steps = ", ".join(pull.failed)
        return _reopen(run, row, found, f"has red checks: {steps}" if steps else "has red checks")
    return _queue(run, row, found)


def _checks_held(before: str | None, held: Mapping[str, Any], current: Any) -> str:
    """Why a checks wait holds, read from the last pull request read it made: a moved head, an unread pull request,
    checks still running, a gate that never passed, or a head GitHub does not read green."""
    if held.get("head") != before:
        return HEAD_MOVED
    if current is None or not current.head:
        return UNREAD
    if not current.resolved:
        return CHECKS_RUN
    if current.unpassed_gate and not current.failed:
        return GATE_HELD.format(gate=current.unpassed_gate)
    return NOT_GREEN


def _journal(run, task_id, url):
    return run.journal(url, context={"swarm": run.slug, "task": task_id, "timer": os.getpid(), "by": "merge watcher"})


def _priority(run: Pass, url: str) -> Callable[[], dict[str, Any] | None]:
    from scripts.swarm import queue_priority

    return lambda: queue_priority.automatic(cast(RedisStore, run.store), run.slug, url, run.ledger)


def _queue(run: Pass, row: dict[str, Any], found: dict[str, Any]) -> list[str]:
    task_id, url = row["id"], found["url"]
    if _withheld(run, row, url):
        return _hold(run, row, url, _hold_reason(row))
    if _roomless(run, row, found):
        return []
    try:
        with merge_queue.queue_admission.using(run.room.limit):
            result = run.queue(
                "queue",
                url,
                journal=_journal(run, task_id, url),
                priority=_priority(run, url),
            )
        if result and result.get("waiting"):
            if result.get("building") is None:
                _hold(run, row, url, QUEUE_UNREAD)
            else:
                _hold(run, row, url, FULL.format(building=result["building"], limit=run.room.limit))
            save(run.store, run.slug, task_id, found)
            return []
    except SwarmError as exc:
        if str(exc).startswith(REFUSALS):
            found["refusals"] = found.get("refusals", 0) + 1
            if found["refusals"] >= QUEUE_TRIES:
                return _reopen(run, row, found, f"could not be queued: {exc}")
        elif not any(hold in str(exc) for hold in HOLDS):
            return _reopen(run, row, found, f"could not be queued: {exc}")
        save(run.store, run.slug, task_id, found)
        return [f"could not queue {url} for task {task_id}: {exc}"]
    run.room.took(url)
    found["on"], found["queued_at"] = {"kind": "merge", "target": url}, run.now_ms
    save(run.store, run.slug, task_id, found)
    return [f"queued {url} for task {task_id}"]


def _finish(
    run: Pass, rows: Mapping[str, dict[str, Any]], row: dict[str, Any], found: dict[str, Any], closed: set[str]
) -> list[str]:
    task_id, url = row["id"], found["url"]
    kind = ledger_kinds.kind(row)
    verify = ledger_kinds.after(row) and ledger_kinds.unmet(row)
    if kind not in GATED or verify:
        if not _release(run, row, found, "verify" if verify else ""):
            return []
        run.ledger.comment(run.slug, task_id, PROOF.format(url=url, kind=kind), by="swarm")
        return [f"task {task_id} awaits its proof, {url} merged", *_remove(found)]
    if row.get("split") and done_gate.refusal(row, url, run.github):
        return _hold(run, row, url, SPLIT)
    try:
        with held_to(run.proof_ends):
            waiting = fresh_proof.require_landed(run.store.redis, run.slug, {**row, "pr_url": url})
    except SwarmError as exc:
        return [f"task {task_id} stays open, {exc}"]
    if waiting:
        if not _release(run, row, found, fresh_proof.FRESH):
            return []
        return [f"{waiting}, {url} merged", *_remove(found)]
    fields = {"state": "done", "pr_url": url, "awaiting": ""}
    run.ledger.update_task(run.slug, task_id, fields)
    finished = [task_id]
    for member in row.get("group_members") or []:
        if member in rows and rows[member].get("state") != "done":
            run.ledger.update_task(run.slug, member, fields)
            finished.append(member)
    closed.update(finished)
    run.store.clear_handoff(run.slug, task_id)
    forget(run.store, run.slug, task_id)
    return [f"task {task_id} done, {url} merged", *linked_issues.settle(url, finished, rows), *_remove(found)]


def _owners(run, task_id):
    from scripts.swarm.runtime import HerdrRuntime
    from scripts.swarm.status import live_agents

    agents = [agent for agent in run.store.agents(run.slug) if agent.task == task_id]
    live = live_agents(agents, HerdrRuntime())
    return [agent for agent in agents if agent.state != "finished" or agent in live]


def _working_owner(run, row, pull):
    owners = _owners(run, row["id"])
    for agent in owners:
        identity = json.dumps(
            [run.slug, row["id"], agent.name, agent.execution_id, agent.generation, pull.head, pull.merge_problem]
        )
        item_id = sha256(identity.encode()).hexdigest()
        try:
            InboxStore(run.store.redis).send(
                "swarm",
                agent.name,
                f"Your pull request {row['pr_url']} {pull.merge_problem}. Restack it onto dev and publish the fix; keep your claim.",
                task=row["id"],
                item_id=item_id,
            )
        except DuplicateItem:
            pass
    return bool(owners)


def _unmergeable(run: Pass, row: dict[str, Any], found: dict[str, Any], pull: Any) -> list[str]:
    if _working_owner(run, row, pull):
        return _hold(run, row, found["url"], RESTACK.format(problem=pull.merge_problem))
    task_id, url = row["id"], found["url"]
    fresh = run.reread(url)
    if fresh is None:
        return _hold(run, row, url, UNREAD)
    if not fresh.merge_problem:
        return _hold(run, row, url, CLEARED)
    if fresh.queued:
        try:
            result = run.queue("dequeue", url, journal=_journal(run, task_id, url))
        except SwarmError as exc:
            return [f"could not dequeue {url} for task {task_id}: {exc}"]
        if result.get("queued") or result.get("state") == "MERGED":
            return [f"dequeue of {url} for task {task_id} awaits confirmation"]
    head = fresh.head or found.get("head")
    if found.get("on") and head and fresh.mergeable != "CONFLICTING":
        tries = found.get("recoveries", 0)
        if tries >= QUEUE_TRIES:
            run.ledger.raise_alert(run.slug, ALERT_SOURCE, GAVE_UP.format(url=url, task=task_id))
            return _reopen(run, row, found, STUCK)
        found["on"] = {"kind": RECOVER, "head": head}
        found["retry_at"], found["recoveries"] = run.now_ms + BACKOFF_MS * 2**tries, tries
        save(run.store, run.slug, task_id, found)
        run.ledger.notice(run.slug, task_id, DEQUEUED.format(url=url))
        return [f"dequeued {url} for task {task_id}: {TRANSIENT}"]
    return _reopen(run, row, found, fresh.merge_problem)


def _recover(run: Pass, row: dict[str, Any], found: dict[str, Any]) -> list[str]:
    task_id, url = row["id"], found["url"]
    if run.now_ms < found["retry_at"]:
        return _hold(run, row, url, BACKOFF)
    fresh = run.reread(url)
    if fresh is None:
        return _hold(run, row, url, UNREAD)
    if fresh.head and fresh.head != found["on"]["head"]:
        return _reopen(run, row, found, MOVED)
    if fresh.mergeable == "CONFLICTING":
        return _reopen(run, row, found, fresh.merge_problem)
    if fresh.red:
        return _reopen(run, row, found, "has red checks")
    if fresh.merge_problem or not fresh.resolved:
        return _retry(run, row, found, f"{url} for task {task_id} is not yet mergeable and green; it retries later")
    if _roomless(run, row, found):
        return []
    try:
        run.queue(
            "queue",
            url,
            journal=_journal(run, task_id, url),
            priority=_priority(run, url),
        )
    except SwarmError as exc:
        run.ledger.raise_alert(run.slug, ALERT_SOURCE, REQUEUE_FAILED.format(url=url, task=task_id, why=exc))
        return _retry(run, row, found, f"could not requeue {url} for task {task_id}: {exc}")
    run.room.took(url)
    found["on"], found["queued_at"] = {"kind": "merge", "target": url}, run.now_ms
    found["recoveries"] += 1
    save(run.store, run.slug, task_id, found)
    run.ledger.notice(run.slug, task_id, RECOVERED.format(url=url))
    return [f"queued {url} for task {task_id}"]


def _retry(run, row, found, action):
    tries = found["recoveries"] + 1
    if tries >= QUEUE_TRIES:
        run.ledger.raise_alert(run.slug, ALERT_SOURCE, GAVE_UP.format(url=found["url"], task=row["id"]))
        return _reopen(run, row, found, STUCK)
    found["recoveries"], found["retry_at"] = tries, run.now_ms + BACKOFF_MS * 2**tries
    save(run.store, run.slug, row["id"], found)
    return [action]


def _reopen(run, row, found, what):
    task_id, url = row["id"], found["url"]
    if not _release(run, row, found, FIX):
        return []
    run.ledger.comment(run.slug, task_id, REOPENED.format(url=url, what=what), by="swarm")
    return [f"task {task_id} reopened, {url} {what}"]


def _release(run: Pass, row: dict[str, Any], found: dict[str, Any], wait: str) -> bool:
    task_id = row["id"]
    owners = _owners(run, task_id)
    if owners:
        if wait == "verify":
            _proof_wait(run, row, owners)
        _hold(run, row, found["url"], OWNED)
        return False
    lease_generation = run.store.claim_generation(run.slug, task_id)
    expected_ready = run.store.redis.hget(run.store.key(run.slug, RECORDS), task_id)
    expected = {key: row.get(key, "") for key in ("claimed_by", "pr_url", "awaiting")}
    expected["claim_generation"] = row.get("claim_generation", 0)
    live = run.ledger.update_task(
        run.slug, task_id, {"state": "open", "claimed_by": "", "awaiting": wait}, if_state=("pr",), if_match=expected
    )
    generation = expected["claim_generation"] + (row.get("claimed_by") != "")
    if live.get("state") != "open" or live.get("claimed_by") or live.get("claim_generation", 0) != generation:
        _hold(run, row, found["url"], UNRELEASED)
        return False
    if run.store.release_ready(run.slug, task_id, found["agent"], lease_generation, expected_ready):
        return True
    _hold(run, row, found["url"], UNRELEASED)
    return False


def _proof_wait(run, row, owners):
    until = int((row.get("contract") or {}).get("after_at") or run.now_ms + 60_000)
    if until <= run.now_ms:
        return
    for owner in owners:
        idle.declare_wait(run.store.redis, run.slug, owner.name, until, "post merge proof", run.now_ms)


def _remove(found, *flags):
    top = found["worktree"]
    if not top:
        return []
    done = stack.shell(["bash", str(stack.WT_SCRIPT), "done", Path(top).name, "--repo", top, *flags])
    if done.returncode != 0:
        return [f"could not remove the worktree {top}: {done.stderr.strip()}"]
    return [f"removed the worktree {top}"]
