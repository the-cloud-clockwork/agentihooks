"""Lab head events: GitHub webhook deliveries and the signed head notice turned into ci.lab.head envelopes.

`head_events` reads the deliveries that move a head the lab may grade and each completed check run the
shadow comparison reads, `notice_event` reads the notice the agents' push path sends to `/lab/head`,
and `LabIntake` publishes each as an envelope whose type is its bus subject, `ci.lab.head.<event>`.
"""

import hashlib
import json
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, ClassVar, Protocol

from scripts.events.envelope import Envelope

HEAD_SUBJECT = "ci.lab.head"
LAB = "ci-lab"
ENTITY = "head"
NOTICE = "notice"
PLANT = "plant"
GATE = "gate"
GATE_JOB = "lab-authority"
GREEN_JOB = "Promotion ready"
GREEN = "green"
ACTIONS = "github-actions"
PUSHED = "pushed"
COMPLETED = "completed"
CHECK_COMPLETED = "check_completed"
CHECK_PREFIX = "lab"
BRANCHES = "refs/heads/"
DEV = "dev"
DEV_REF = f"{BRANCHES}{DEV}"
PLANT_PREFIX = "refs/heads/diffcheck/lab-plant-"
CLOSED = "closed"
PULL_ACTIONS = frozenset({"opened", "synchronize", "reopened", CLOSED})
NOTICE_FIELDS = ("repo", "head", "base", "actor")
RERUN = "rerequested"
NOTICE_SECRET_ENV = "AGENTIHOOKS_CI_LAB_NOTICE_SECRET"
NO_NOTICE_SECRET = f"{NOTICE_SECRET_ENV} must be set to verify lab head notices"


@dataclass(frozen=True)
class HeadEvent:
    """One head the lab may grade: the event and action that named it, its repository, head and base, and the actor.
    A pull request head also names its lane, the pull request's head branch, a push to dev names dev, and a closed
    pull request names the lane whose work ends. A pull request head also keeps its pull request number, 0 for
    every other event. A push to dev and a pull request also keep when GitHub says they happened, 0 when it does not."""

    event: str
    repo: str
    head: str
    base: str
    actor: str
    action: str
    lane: str = ""
    pull_number: int = 0
    sent_ms: int = field(default=0, compare=False)


@dataclass(frozen=True)
class CheckEvent:
    """One completed check run: its repository, head and sender, and the delivery cut to the fields the shadow
    comparison reads, in GitHub's shape."""

    repo: str
    head: str
    actor: str
    delivery: Mapping[str, Any]
    event: ClassVar[str] = CHECK_COMPLETED


def stated_ms(stated: int | str | None) -> int:
    """Return a time GitHub states, whole seconds or ISO 8601 text, in milliseconds, 0 for none."""
    if isinstance(stated, str):
        return int(datetime.fromisoformat(stated).timestamp() * 1000)
    return (stated or 0) * 1000


def _push(payload: Mapping[str, Any]) -> list[HeadEvent]:
    ref = str(payload["ref"])
    if payload["deleted"]:
        return []
    repo, actor = payload["repository"]["html_url"], payload["sender"]["login"]
    if ref.startswith(PLANT_PREFIX):
        return [HeadEvent(PLANT, repo, payload["after"], "", actor, PUSHED)]
    if ref != DEV_REF:
        return []
    if payload["before"] == "0" * 40:
        return []
    sent = stated_ms(payload["repository"].get("pushed_at"))
    return [HeadEvent("push", repo, payload["after"], payload["before"], actor, PUSHED, lane=DEV, sent_ms=sent)]


def pull_lane(pull: Mapping[str, Any]) -> str:
    """Return the lane of a pull request: its head branch, or owner and branch for a pull request from a fork."""
    head, base = pull["head"], pull["base"]
    forked = head["label"].partition(":")[0] != base["label"].partition(":")[0]
    return head["label"] if forked else head["ref"]


def _pull_request(payload: Mapping[str, Any]) -> list[HeadEvent]:
    if payload["action"] not in PULL_ACTIONS:
        return []
    pull, repo = payload["pull_request"], payload["repository"]["html_url"]
    head, base, author = pull["head"]["sha"], pull["base"]["sha"], pull["user"]["login"]
    number, sent, lane = pull.get("number", 0), stated_ms(pull.get("updated_at")), pull_lane(pull)
    action = payload["action"]
    return [HeadEvent("pull_request", repo, head, base, author, action, lane=lane, pull_number=number, sent_ms=sent)]


def _merge_group(payload: Mapping[str, Any]) -> list[HeadEvent]:
    if payload["action"] != "checks_requested":
        return []
    group, repo, actor = payload["merge_group"], payload["repository"]["html_url"], payload["sender"]["login"]
    return [HeadEvent("merge_group", repo, group["head_sha"], group["base_sha"], actor, payload["action"])]


def _completed(payload: Mapping[str, Any]) -> CheckEvent:
    run, repo = payload["check_run"], payload["repository"]["html_url"]
    check = {
        "name": run["name"],
        "head_sha": run["head_sha"],
        "conclusion": run["conclusion"],
        "app": {"slug": run["app"]["slug"]},
        "output": {"summary": run["output"]["summary"]},
    }
    on_dev = run["app"]["slug"] == ACTIONS and run.get("check_suite", {}).get("head_branch") == DEV
    if on_dev or run["name"] == GATE_JOB:
        check["details_url"] = run.get("details_url")
    delivery = {"action": COMPLETED, "repository": {"html_url": repo}, "check_run": check}
    return CheckEvent(repo, run["head_sha"], payload["sender"]["login"], delivery)


def names_gate(delivery: Mapping[str, Any]) -> bool:
    """Whether a recorded completed check is a passed `GATE_JOB` or `GREEN_JOB` check of GitHub Actions, the only ones
    that name a gate head: the first when a gate run starts, the second once every gate a promotion needs was green."""
    run = delivery["check_run"]
    return run["name"] in (GATE_JOB, GREEN_JOB) and (run["app"]["slug"], run["conclusion"]) == (ACTIONS, "success")


def gate_heads(delivery: Mapping[str, Any], actor: str) -> list[HeadEvent]:
    """Return the gate head a recorded completed check names, sent by the actor, with the base its run names and, for a
    `GREEN_JOB` check, `GREEN` as its action. The scheduler bases a head whose run names none on the revision main last
    promoted."""
    if not names_gate(delivery):
        return []
    run = delivery["check_run"]
    repo, base = delivery["repository"]["html_url"], run.get("base_sha", "")
    return [HeadEvent(GATE, repo, run["head_sha"], base, actor, GREEN if run["name"] == GREEN_JOB else COMPLETED)]


def _check_run(payload: Mapping[str, Any]) -> list[HeadEvent | CheckEvent]:
    run = payload["check_run"]
    if payload["action"] == COMPLETED:
        return [_completed(payload)]
    if payload["action"] != "rerequested" or not str(run["name"]).startswith(CHECK_PREFIX):
        return []
    pulls = run["pull_requests"]
    base = pulls[0]["base"]["sha"] if pulls else ""
    number = pulls[0].get("number", 0) if pulls else 0
    repo, actor = payload["repository"]["html_url"], payload["sender"]["login"]
    return [HeadEvent("check_run", repo, run["head_sha"], base, actor, payload["action"], pull_number=number)]


HEADS: Mapping[str, Callable[[Mapping[str, Any]], Sequence[HeadEvent | CheckEvent]]] = {
    "push": _push,
    "pull_request": _pull_request,
    "merge_group": _merge_group,
    "check_run": _check_run,
}


def head_events(name: str | None, payload: Mapping[str, Any]) -> Sequence[HeadEvent | CheckEvent]:
    """Return the heads a GitHub delivery names for the lab, and the completed check run it carries.

    A pull request head's actor is the pull request's author, as `reconcile` reads it, so a trusted
    sender reopening an untrusted author's pull request admits nothing; every other head's actor is
    the delivery's sender. A rerequested check run with no pull request has no base. A push to a
    branch under `PLANT_PREFIX` names a plant head with no base, whatever its before, which the
    scheduler bases on the head's merge base with dev. Any other push names a head only on the dev
    branch, with dev as its lane, so a newer push to dev replaces it; a push to another branch names
    none. A completed check run of any name is a `CheckEvent`, never a head.
    """
    if name is None or name not in HEADS:
        return []
    return HEADS[name](payload)


def notice_event(payload: Mapping[str, Any]) -> HeadEvent:
    """Return the head a signed head notice names, refusing a notice without non empty repo, head, base and actor.

    A notice whose action is rerequested names a positive whole pull request number and becomes the rerequested
    check run head a GitHub rerequest of that pull request head's lab check records; a notice with any other action
    is refused, and one without an action is a pushed head.
    """
    values = [payload[field] for field in NOTICE_FIELDS]
    if not all(isinstance(value, str) and value for value in values):
        raise ValueError(f"a lab head notice needs non empty {', '.join(NOTICE_FIELDS)}")
    repo, head, base, actor = values
    if "action" not in payload:
        return HeadEvent(NOTICE, repo, head, base, actor, PUSHED)
    number = payload.get("pull_number")
    if payload["action"] != RERUN or type(number) is not int or number < 1:
        raise ValueError(f"a lab rerequest notice names action {RERUN} and a pull request number")
    return HeadEvent("check_run", repo, head, base, actor, RERUN, pull_number=number)


def head_data(event: HeadEvent) -> dict[str, str | int]:
    """Return the envelope data of a head: its six fields and, for a head that names one, its lane, pull request
    number and time."""
    data: dict[str, str | int] = asdict(event)
    for name in ("lane", "pull_number", "sent_ms"):
        if not data[name]:
            del data[name]
    return data


def envelope(event: HeadEvent | CheckEvent) -> Envelope:
    """Return the envelope recording a head or a completed check run, typed with its bus subject and carrying the head
    data or the cut delivery; one event always has one id, so a resend is dropped."""
    data = head_data(event) if isinstance(event, HeadEvent) else dict(event.delivery)
    return Envelope(
        id=hashlib.sha256(json.dumps(data).encode()).hexdigest(),
        type=f"{HEAD_SUBJECT}.{event.event}",
        swarm=LAB,
        entity=ENTITY,
        key=f"{event.repo}@{event.head}",
        version=0,
        time=time.time_ns() // 1_000_000,
        author=event.actor,
        data=data,
    )


class Publisher(Protocol):
    """The one bus log operation the lab intake needs."""

    def publish(self, subject: str, event: Envelope) -> bool: ...


class LabIntake:
    """Publishes lab head envelopes on the bus and holds the secret that signs head notices."""

    def __init__(self, events: Publisher, secret: bytes) -> None:
        if not secret:
            raise ValueError(NO_NOTICE_SECRET)
        self.events = events
        self.secret = secret

    def publish(self, envelopes: Sequence[Envelope]) -> None:
        """Publish each envelope on the subject its type names."""
        for event in envelopes:
            self.events.publish(event.type, event)
