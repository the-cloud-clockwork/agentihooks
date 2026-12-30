import json
import re
import time
from collections.abc import Callable, Mapping
from typing import Any, TypedDict, cast
from zlib import crc32

from scripts.events.bus import Bus, StateConflict
from scripts.hub.pulls import BUCKET

KEY = "delivery-answers"
MAX_AGE_S = 7 * 86400
MAX_RECORDS = 8
RUNS, OTHERS = "check_run", "others"
KEYS = {RUNS: 512, OTHERS: 2048}
ATTEMPTS = 16


class Delivery(TypedDict):
    delivery: str
    event: str
    repository: str
    head: str
    answer: int
    time: float


def _object(value: object) -> dict[str, Any]:
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def metadata(body: bytes) -> tuple[str, str]:
    try:
        payload = _object(json.loads(body))
    except (ValueError, UnicodeError):
        return "", ""
    repository = _object(payload.get("repository")).get("full_name", "")
    if (
        not isinstance(repository, str)
        or re.fullmatch(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}", repository) is None
    ):
        repository = ""
    candidates = [payload.get("after"), payload.get("head")]
    for name in ("pull_request", "merge_group", "check_suite", "check_run"):
        event = _object(payload.get(name))
        candidates.extend([_object(event.get("head")).get("sha"), event.get("head_sha")])
    head = next(
        (
            value
            for value in candidates
            if isinstance(value, str) and re.fullmatch(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})", value)
        ),
        "",
    )
    return repository, head


def key(group: str, delivery: str) -> str:
    """The one key that holds the answers of this delivery among those of its group."""
    return f"{KEY}-{group}-{crc32(delivery.encode()) % KEYS[group]}"


class DeliveryLog:
    def __init__(self, bus: Bus, clock: Callable[[], float] = time.time) -> None:
        self._bus = bus
        self._clock = clock

    def _live(self, value: bytes, now: float) -> list[Delivery]:
        records = cast(list[Delivery], json.loads(value))
        return [record for record in records if now - MAX_AGE_S < record["time"]]

    def record(self, headers: Mapping[str, str], body: bytes, answer: int) -> None:
        delivery = str(headers.get("X-GitHub-Delivery", ""))[:64]
        if not delivery:
            return
        repository, head = metadata(body)
        now = self._clock()
        record = Delivery(
            delivery=delivery,
            event=str(headers.get("X-GitHub-Event", ""))[:64],
            repository=repository,
            head=head,
            answer=answer,
            time=now,
        )
        place = key(RUNS if record["event"] == RUNS else OTHERS, delivery)
        store = self._bus.state(BUCKET)
        for _ in range(ATTEMPTS):
            entry = store.get(place)
            records = [] if entry is None else self._live(entry.value, now)
            records = [item for item in records if item["delivery"] != delivery]
            records.append(record)
            value = json.dumps(records[-MAX_RECORDS:], separators=(",", ":")).encode()
            try:
                if entry is None:
                    store.create(place, value)
                else:
                    store.update(place, value, entry.revision)
                return
            except StateConflict:
                continue
        raise StateConflict("webhook delivery answers remained busy")

    def find(self, delivery: str) -> Delivery | None:
        store, now = self._bus.state(BUCKET), self._clock()
        for group in KEYS:
            entry = store.get(key(group, delivery))
            for record in [] if entry is None else self._live(entry.value, now):
                if record["delivery"] == delivery:
                    return record
        return None
