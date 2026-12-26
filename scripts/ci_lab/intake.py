"""Grade requests from lab head events: the request builder, the trusted actor filter and open pull request reconciliation.

Every head is recorded on the bus; only a head whose actor is on the runner trust list
(`.github/workflows/trusted-actors.json`, read through `validate_actors`) becomes a grade request.
"""

import json
import re
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from scripts.ci_lab.units import Priority, priority_of
from scripts.ci_lab.webhooks import GATE, NOTICE, PLANT, HeadEvent, pull_lane, stated_ms
from scripts.ci_runner_trust import ACTORS, validate_actors

__all__ = [
    "GradeRequest",
    "admit",
    "answered",
    "promoted",
    "reconcile",
    "request_from",
    "served",
    "serves",
    "slug",
    "trusted_actors",
]

RERUN = "rerequested"
RECONCILE = "reconcile"
PULL_REQUEST = "pull_request"
PROMOTER = "tcc-main-ci[bot]"
PROMOTION = re.compile("promotion/([0-9a-f]{40})")
TIER_EVENTS = {"check_run": PULL_REQUEST, NOTICE: PULL_REQUEST, PLANT: PULL_REQUEST, GATE: PULL_REQUEST}


@dataclass(frozen=True)
class GradeRequest:
    """One head of one repository the lab is asked to grade against its base, in a tier, for an actor. A pull
    request head carries its pull request number, 0 for every other event, and, once resolved, the test merge
    GitHub built for it, empty until then. A promotion pull request into main names the graded dev revision it
    carries, empty for every other head. A gate request is the head of a gate run on dev and keeps when that run asked
    for it, 0 for every other head, and the base that run names, empty for every other head and when it names none."""

    repo: str
    head: str
    base: str
    tier: Priority
    actor: str
    bypass_negative: bool
    plant: bool = False
    pull_number: int = 0
    graded_commit: str = ""
    promotion: str = ""
    gate: bool = False
    asked_ms: int = 0
    named_base: str = ""


def request_from(event: HeadEvent) -> GradeRequest:
    """Return the grade request a head event asks for; a rerequested check bypasses a cached negative verdict."""
    return GradeRequest(
        repo=event.repo,
        head=event.head,
        base=event.base,
        tier=priority_of({"event_name": TIER_EVENTS.get(event.event, event.event)}),
        actor=event.actor,
        bypass_negative=event.action == RERUN,
        plant=event.event == "plant",
        pull_number=event.pull_number,
        gate=event.event == GATE,
        named_base=event.base if event.event == GATE else "",
    )


def trusted_actors(root: Path) -> frozenset[str]:
    """Return the runner trust list of a tree: its approved logins and its merge queue identity."""
    return frozenset(validate_actors(json.loads((root / ACTORS).read_text())))


def admit(event: HeadEvent, trusted: Collection[str], lane: str = "", asked_ms: int = 0) -> GradeRequest | None:
    """Return the grade request for a trusted actor's head, and none for an untrusted head, which stays recorded only.
    The lane is the head's branch, which names the graded revision of a promotion, and asked_ms is when a gate run
    asked for its head."""
    if event.actor not in trusted:
        return None
    asked = asked_ms if event.event == GATE else 0
    return replace(request_from(event), promotion=promoted(event, lane), asked_ms=asked)


def promoted(event: HeadEvent, lane: str) -> str:
    """Return the dev revision a promotion pull request carries to main, empty for any other head: the promotion App
    opened it from the branch promotion/<graded revision>."""
    found = PROMOTION.fullmatch(lane)
    return found[1] if found and event.event == PULL_REQUEST and event.actor == PROMOTER else ""


def slug(repo: str) -> str:
    """Return the owner and name of a repository URL, case folded: its path with no slash at either end and no
    trailing `.git` in any case."""
    return urlsplit(repo).path.strip("/").casefold().removesuffix(".git")


def named(listed: str, repository: str) -> list[str]:
    """Return the repositories a scheduler serves as its environment names them, in its order: those a list of URLs
    separated by commas or white space names, and when it names none, the one repository the service is set up for."""
    return listed.replace(",", " ").split() or [repository]


def served(listed: str, repository: str) -> frozenset[str]:
    """Return the slugs of the repositories a scheduler serves: those its environment names."""
    return frozenset(slug(name) for name in named(listed, repository))


def serves(repositories: Collection[str] | None, repo: str) -> bool:
    """Whether a head of the repository is served; a scheduler with no set of served repositories serves every one."""
    return repositories is None or slug(repo) in repositories


def answered(request: GradeRequest, negative: Callable[[str, str], bool]) -> bool:
    """Return whether a cached negative verdict, `negative(repo, head)`, already answers the request; a bypass never is."""
    return not request.bypass_negative and negative(request.repo, request.head)


def reconcile(open_pull_requests: Iterable[Mapping[str, Any]], graded: Callable[[str, str], bool]) -> list[HeadEvent]:
    """Return the heads of the open pull requests, as GitHub lists them, that `graded(repo, head)` says have no grade."""
    heads: list[HeadEvent] = []
    for pull in open_pull_requests:
        repo, head = pull["base"]["repo"]["html_url"], pull["head"]["sha"]
        if not graded(repo, head):
            author, lane = pull["user"]["login"], pull_lane(pull)
            number, sent = pull.get("number", 0), stated_ms(pull.get("updated_at"))
            base = pull["base"]["sha"]
            heads.append(
                HeadEvent(
                    PULL_REQUEST, repo, head, base, author, RECONCILE, lane=lane, pull_number=number, sent_ms=sent
                )
            )
    return heads
