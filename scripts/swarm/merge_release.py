"""The hold of a pull request for the word of one seat: the refusal of the merge commands while it stands, the command
that releases it, and the draft state that keeps every other way of merging closed meanwhile."""

import argparse
import json
from collections.abc import Iterable
from importlib import import_module
from typing import Any

from scripts.swarm import merge_queue
from scripts.swarm.store import MASTER, RedisStore, SwarmError
from scripts.swarm_ledger import merge_hold

HELD = "{url} is held for the word of {seat}; it merges after agentihooks swarm <slug> merge release {url}"
UNHELD = "no task holds {url} for the word of a seat"
ONLY = "only {seat}, a master or the operator releases {url}"
IDENTITY = "query($url: URI!) { resource(url: $url) { ... on PullRequest { id } } }"
TO_DRAFT = """mutation($id: ID!) {
    convertPullRequestToDraft(input: {pullRequestId: $id}) { pullRequest { isDraft } }
}"""
TO_READY = """mutation($id: ID!) {
    markPullRequestReadyForReview(input: {pullRequestId: $id}) { pullRequest { isDraft } }
}"""


def refuse(rows: Iterable[dict[str, Any]], url: str, now: int | None = None) -> None:
    from scripts.swarm_ledger.api.task_list import pull_links

    at = _cli().now_ms() if now is None else now
    for row in rows:
        if url not in pull_links(row):
            continue
        if merge_hold.seat(row):
            raise SwarmError(HELD.format(url=url, seat=merge_hold.seat(row)))
        if reason := merge_hold.window_refusal(row, url, at):
            raise SwarmError(reason)


def admitted(args: argparse.Namespace, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The tasks naming the pull request of a merge command, refused while it would queue a held one."""
    if args.action == "queue":
        refuse(rows, args.url)
    return rows


def set_draft(url: str, draft: bool) -> None:
    """Put the pull request back into draft, or mark it ready for review."""
    found = merge_queue.graphql(IDENTITY, {"url": url})["resource"]
    if not found:
        raise SwarmError("GitHub URL does not identify a pull request")
    merge_queue.graphql(TO_DRAFT if draft else TO_READY, {"id": found["id"]})


def _cli() -> Any:
    """The swarm command line, which imports this module."""
    return import_module("scripts.swarm.cli")


def _by(store: RedisStore, args: argparse.Namespace, seat: str) -> str:
    """The caller's name when it holds ``seat``, or is a master or the operator."""
    cli = _cli()
    typed = cli._caller(args)
    name = store.names.resolve(typed) if typed else ""
    for agent in store.agents(args.slug):
        if agent.name == name and agent.seat == seat and agent.state != "finished":
            return agent.name
    return cli._master_or_operator(store, args, ONLY.format(seat=seat, url=args.url), frozenset({MASTER}))


def release(store: RedisStore, args: argparse.Namespace) -> dict[str, Any]:
    """Clear the hold of every task naming the pull request and keep who released it and when."""
    cli = _cli()
    ledger = cli.LedgerClient()
    held = [row for row in ledger.tasks_targeting(args.slug, args.url) if merge_hold.seat(row)]
    if not held:
        raise SwarmError(UNHELD.format(url=args.url))
    names = {seat: _by(store, args, seat) for seat in dict.fromkeys(map(merge_hold.seat, held))}
    try:
        bounds = merge_hold.window(getattr(args, "earliest", None), getattr(args, "latest", None))
    except ValueError as exc:
        raise SwarmError(str(exc)) from exc
    at, record = cli.now_ms(), dict[str, Any]()
    for row in held:
        seat = merge_hold.seat(row)
        by = names[seat]
        record = {"seat": seat, "by": by, "at": at, "url": args.url, **bounds}
        author = merge_hold.SWARM if by == merge_hold.OPERATOR else by
        ledger.update_task(args.slug, row["id"], {merge_hold.FIELD: "", merge_hold.RELEASE: record}, by=author)
    return {"released": [row["id"] for row in held], **record}


def command(store: RedisStore, args: argparse.Namespace) -> None:
    """agentihooks swarm SLUG merge: release a held pull request, or run the other merge actions."""
    cli = _cli()
    if args.action == "release":
        print(json.dumps(release(store, args)))
        return
    if args.action == "queue" and not _works_a_task(store, args):
        refuse(cli.LedgerClient().tasks_targeting(args.slug, args.url), args.url)
    cli.cmd_merge(store, args)


def _works_a_task(store: RedisStore, args: argparse.Namespace) -> bool:
    """Whether the caller is a worker, whose own target check reads the tasks naming the pull request."""
    from scripts.swarm import expert_launch

    cli = _cli()
    return cli._me(store, args).lane not in {*cli.MASTER_LANES, expert_launch.LANE}
