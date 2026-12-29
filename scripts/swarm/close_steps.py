import argparse
import json
import signal
import sys
import threading
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from types import FrameType
from typing import Any

from scripts.swarm.store import AgentRecord, RedisStore, SwarmError

STEP_SECONDS = 120.0
TOTAL_SECONDS = 300.0


class _Deadline(BaseException):
    pass


class CloseSteps:
    def __init__(self) -> None:
        self.started = time.monotonic()
        self.ends = self.started + TOTAL_SECONDS
        self.name = "start close"
        self.limit = TOTAL_SECONDS

    def expired(self, signum: int, frame: FrameType | None) -> None:
        raise _Deadline(self.name)

    def call[T](self, name: str, operation: Callable[..., T], *args: Any) -> T:
        self.name = name
        self.limit = min(STEP_SECONDS, self.ends - time.monotonic())
        if self.limit <= 0:
            raise _Deadline(name)
        signal.setitimer(signal.ITIMER_REAL, self.limit)
        print(f"close: {name} (limit {self.limit:g}s; total limit {TOTAL_SECONDS:g}s)", file=sys.stderr, flush=True)
        result = operation(*args)
        remaining = self.ends - time.monotonic()
        if remaining <= 0:
            raise _Deadline(name)
        signal.setitimer(signal.ITIMER_REAL, remaining)
        return result


@contextmanager
def bounded() -> Generator[CloseSteps]:
    if not hasattr(signal, "setitimer") or threading.current_thread() is not threading.main_thread():
        raise SwarmError("close deadlines require a POSIX main thread; retry swarm done from its command line")
    steps = CloseSteps()
    previous = signal.getsignal(signal.SIGALRM)
    timer = signal.getitimer(signal.ITIMER_REAL)
    signal.signal(signal.SIGALRM, steps.expired)
    try:
        signal.setitimer(signal.ITIMER_REAL, TOTAL_SECONDS)
        try:
            yield steps
        except _Deadline as exc:
            outcome = ""
            if steps.name == "save task":
                outcome = " The write outcome is unknown; the saved operation is kept for reconciliation."
            raise SwarmError(
                f"close: {steps.name} timed out within {steps.limit:g}s (total limit {TOTAL_SECONDS:g}s)."
                f"{outcome} No unanswered proof counts as passed. Check that step's service and retry the same "
                "swarm done command; every proof is checked again."
            ) from exc
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
        delay, interval = timer
        if delay:
            delay = max(0.000001, delay - (time.monotonic() - steps.started))
        signal.setitimer(signal.ITIMER_REAL, delay, interval)


def done(store: RedisStore, args: argparse.Namespace, agent: AgentRecord, steps: CloseSteps) -> None:
    from scripts.swarm import cli

    if agent.lane == cli.dispatch_seat.LANE:
        return steps.call("dispatcher close", cli._dispatcher_done, store, args.slug, agent)
    steps.call("local close proof", cli.done_gate.require_local, store, args.slug, agent.task)
    ledger = cli.LedgerClient()
    row = steps.call("read task", ledger.task, args.slug, agent.task) or {}
    proof = {key: sent for key in cli.ledger_kinds.PROOF_KEYS if (sent := getattr(args, f"proof_{key}", ""))}
    if cli.ledger_kinds.kind(row) == "workflow":
        found = steps.call("workflow proof", cli._workflow_proof, store, args.slug, agent, ledger, row)
        if found is None:
            return
        proof.update(found)
    proven = steps.call("task proof", cli.done_gate.proven, row, proof)
    steps.call("refuted landing proof", cli.done_gate.refuted_landing, store, args, proven)
    steps.call(
        "review proof",
        cli.review.require_done,
        store,
        args.slug,
        cli.ledger_kinds.kind(row),
        agent.lane,
        agent.task,
    )
    missing = cli.ledger_kinds.unmet(proven)
    if missing:
        raise SwarmError(cli.done_gate.unproven(cli.ledger_kinds.kind(row), missing))
    url, commit = steps.call("read landing", cli.done_gate.landing, row, proven, args.pr, args.commit)
    proof = steps.call("record landing evidence", cli.done_gate.evidenced, proven, proof, commit)
    pull = steps.call("read pull request", cli.ledger_events.view, url) if cli.done_gate.gated(proven) and url else None
    if pull is not None and pull.state == "OPEN" and pull.queued:
        at = cli.now_ms()
        steps.call(
            "wait for merge queue",
            lambda: cli.idle.declare_wait(
                store.redis,
                args.slug,
                agent.name,
                at + cli.waits.CHECKED_MINUTES * 60_000,
                "merge queue",
                at,
                on=cli.waits.on("merge", url),
            ),
        )
        raise SwarmError(f"pull request {url} is in the merge queue; waiting for it to land before swarm done")
    reader = steps.call("pull request proof", cli._pull_reader, url, pull)
    refused = steps.call(
        "landing proof", cli.done_gate.refuse, row, proven, url, commit, reader, cli.ledger_events.landed
    )
    if refused:
        raise SwarmError(refused)
    link = args.pr or (commit if cli.fresh_proof.marked(row) or cli.ledger_kinds.kind(row) == "troubleshoot" else "")
    fields = {**cli.done_gate.DONE, **({"pr_url": link} if link else {}), **({"proof": proof} if proof else {})}
    try:
        steps.call("shown proof", cli._require_shown, row, commit, url)
        closed = steps.call("save task", cli.close_outcome.close, ledger, args.slug, agent.task, fields, agent.name)
    except SwarmError as exc:
        landed = link or commit or url or ""
        waiting = steps.call(
            "fresh session wait",
            cli.ready.wait_fresh,
            ledger,
            args.slug,
            row,
            {**fields, "pr_url": landed},
            agent.name,
            exc,
        )
        if not waiting:
            raise cli.done_gate.next_step(exc, args.slug, proven)
        named = bool(row.get(cli.fresh_proof.FIELD))
        return print(
            json.dumps(steps.call("end waiting session", cli.name_wait.end, store, args.slug, agent, landed, named))
        )
    steps.call(
        "close group members",
        cli._close_members,
        ledger,
        args.slug,
        agent,
        row,
        {**fields, "pr_url": link or row.get("pr_url")},
    )
    left = steps.call("finish saved task", cli.after_save.done, store, ledger, args.slug, agent, closed, cli.now_ms())
    fallback = {"pull_request": pull.fallback} if pull is not None and pull.fallback else {}
    ended = {"task": agent.task, "state": "done", **fallback, **left}
    print(json.dumps({**ended, "next": "stop now; the swarm closes this session"}))
