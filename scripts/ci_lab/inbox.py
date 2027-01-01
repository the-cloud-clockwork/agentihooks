"""The event inbox of the CI lab scheduler: the heads of `ci.lab.head.>` read from the bus, each acknowledged once the
scheduler stored it."""

import logging
import math
import time
from collections.abc import Callable, Mapping
from dataclasses import MISSING, dataclass, field, fields
from functools import partial
from threading import Lock
from typing import Any, Protocol, cast

from nats.js.errors import ServiceUnavailableError

from scripts.ci_lab import gate_runs
from scripts.ci_lab.beside import LOGGER_NAME, Beside
from scripts.ci_lab.manifests import FetchLimited, FetchRefused, FetchUnanswered
from scripts.ci_lab.pass_times import step
from scripts.ci_lab.webhooks import CHECK_COMPLETED, HEAD_SUBJECT, RERUN, HeadEvent, gate_heads, names_gate
from scripts.events.bus import Consumer, Delivery

__all__ = ["BATCH", "FETCH_MS", "BusInbox", "Head", "Inbox"]

HEAD_FIELDS = tuple(item.name for item in fields(HeadEvent) if item.default is MISSING)
CHECKS = f"{HEAD_SUBJECT}.{CHECK_COMPLETED}"
BATCH = 50
FETCH_MS = 100
INTAKE_SECONDS = 10
UNAVAILABLE_S = 120.0
LIMIT_WAIT_S = 60
LIMIT_GROWTH = 4


@dataclass(frozen=True)
class Head:
    """One head the inbox read: its event, its lane, the branch whose newer head supersedes it, the grade ref a lab
    remote push wrote it to, empty for a head GitHub delivered, and when the event of a gate head was recorded."""

    event: HeadEvent
    lane: str
    ref: str = ""
    asked_ms: int = field(default=0, compare=False)


class Inbox(Protocol):
    """Where new heads come from."""

    def heads(self) -> list[Head]:
        """Return the heads that arrived since the last call."""
        ...

    def confirm(self) -> None:
        """Take the heads of the last call as stored."""
        ...


def _unobserved(check: Mapping[str, Any]) -> None:
    """Leave a completed check unrecorded: the observer of an inbox that feeds no shadow recorder."""


class BusInbox:
    """Lab head events read from the bus consumer of `ci.lab.head.>`, each acknowledged once stored, or terminated.

    With `beside`, one thread records the completed checks that name no gate head, in delivery order, at about 45 ms
    each. The bus delivers an unacknowledged check again after 30 seconds and drops it after its fifth delivery, so
    intake fetches no further batch while `beside.WAITING` checks wait for that thread. The observer takes one check at
    a time, also when the pass reads a gate check meanwhile."""

    def __init__(
        self,
        consumer: Consumer,
        batch: int = BATCH,
        timeout_ms: int = FETCH_MS,
        observe: Callable[[Mapping[str, Any]], object] = _unobserved,
        beside: bool = False,
    ) -> None:
        self.consumer = consumer
        self.batch = batch
        self.timeout_ms = timeout_ms
        self.observe = observe
        self.runs = gate_runs.Runs()
        self.unconfirmed: list[Delivery] = []
        self.beside = beside
        self.recording = Beside()
        self.observing = Lock()
        self.available_at = time.monotonic()
        self.unavailable: ServiceUnavailableError | None = None

    def _apart(self, check: Mapping[str, Any]) -> bool:
        """Whether a completed check is recorded beside the pass: every one but a check that names a gate head."""
        try:
            return self.beside and not names_gate(check)
        except (KeyError, TypeError):
            return True

    def _record(self, delivery: Delivery, check: Mapping[str, Any]) -> None:
        """Observe a check on the recording thread; one that fails stays unacknowledged, so the bus delivers it again."""
        self.recording.run(partial(self._observe, delivery, check), f"lab check {delivery.event.id} is not recorded")

    @step("inbox heads")
    def heads(self) -> list[Head]:
        """Return heads from successive batches until a short fetch or the intake deadline. A head's lane is the lane
        its envelope names, else its branch, else the head itself, and its ref the grade ref a lab remote notice names.
        An envelope missing a required head field is terminated with a logged warning. Completed checks reach the
        observer in delivery order; heads are acknowledged only by `confirm`, so a pass that ends before it stored
        them leaves them replayable. A rerequested check keeps when its event was recorded."""
        heads: list[Head] = []
        self.unconfirmed = []
        if self.unavailable is not None and time.monotonic() - self.available_at >= UNAVAILABLE_S:
            raise self.unavailable
        self.runs.retry()
        deadline = time.monotonic() + INTAKE_SECONDS
        fetched = 0
        reason = "intake deadline"
        while time.monotonic() < deadline:
            if not self.recording.room():
                reason = "recording backlog full"
                break
            try:
                deliveries = self.consumer.fetch(self.batch, self.timeout_ms)
            except ServiceUnavailableError as error:
                if time.monotonic() - self.available_at >= UNAVAILABLE_S:
                    raise
                self.unavailable = error
                reason = type(error).__name__
                break
            self.available_at = time.monotonic()
            self.unavailable = None
            fetched += len(deliveries)
            for delivery in deliveries:
                data = cast(Mapping[str, Any], delivery.event.data)  # pragma: no mutate
                if delivery.event.type == CHECKS:
                    if self._apart(data):
                        self._record(delivery, data)
                    elif gates := self._observe(delivery, data):
                        heads += gates
                        self.unconfirmed.append(delivery)
                    continue
                if missing := [name for name in HEAD_FIELDS if name not in data]:
                    logging.getLogger(LOGGER_NAME).warning(
                        "terminated lab head %s missing %s", delivery.event.id, ", ".join(missing)
                    )
                    delivery.term()
                    continue
                number = int(data.get("pull_number", 0))
                sent = delivery.event.time if data["action"] == RERUN else int(data.get("sent_ms", 0))
                event = HeadEvent(*(str(data[name]) for name in HEAD_FIELDS), pull_number=number, sent_ms=sent)
                lane = str(data.get("lane") or data.get("branch") or event.head)
                heads.append(Head(event, lane, str(data.get("ref") or "")))
                self.unconfirmed.append(delivery)
            if len(deliveries) < self.batch:
                reason = "short fetch"
                break
        pending = sum(not task.done() for task in self.recording.waiting)
        print(
            f"intake fetched {fetched} events, returned {len(heads)} heads; "
            f"{pending} finished checks waiting to be recorded; stopped: {reason}",
            flush=True,
        )
        return heads

    @step("inbox confirm")
    def confirm(self) -> None:
        """Acknowledge the events of the heads the last call returned."""
        for delivery in self.unconfirmed:
            delivery.ack()

    @step("inbox observe")
    def _observe(self, delivery: Delivery, check: Mapping[str, Any]) -> list[Head]:
        """Hand one completed check, on the commit its run graded, to the observer and return the gate heads it names,
        acknowledging one that names none; one GitHub did not answer for is delivered again, one it refused for a rate
        limit once that is over, each time after a longer wait so its five deliveries outlast GitHub's hourly allowance,
        an unreadable one ended."""
        try:
            check = self.runs.graded(check)
            asking = gate_heads(check, delivery.event.author)
            with self.observing:
                self.observe(check)
            gates = [Head(event, f"{event.event}/{event.head}", "", delivery.event.time) for event in asking]
        except FetchLimited as error:
            wait_s = max(error.until - time.time(), LIMIT_WAIT_S * (LIMIT_GROWTH ** (delivery.attempt - 1) - 1))
            until = time.strftime("%H:%M:%S UTC", time.gmtime(time.time() + wait_s))
            logging.getLogger(LOGGER_NAME).warning("lab check %s waits until %s: %s", delivery.event.id, until, error)
            delivery.nak(math.ceil(wait_s * 1000))
            return []
        except FetchUnanswered as error:
            logging.getLogger(LOGGER_NAME).warning("lab check %s waits: %s", delivery.event.id, error)
            return []
        except (FetchRefused, KeyError, TypeError) as error:
            logging.getLogger(LOGGER_NAME).warning(
                "terminated lab check %s unreadable: %s: %s", delivery.event.id, type(error).__name__, error
            )
            delivery.term()
            return []
        if not gates:
            delivery.ack()
        return gates
