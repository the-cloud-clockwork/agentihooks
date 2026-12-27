"""The lab verdict store: a write once index over the content addressed report and log objects."""

import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from functools import cache, partial
from typing import Any, Protocol

from scripts.ci_lab.objects import ROOT, Objects, is_report, unit_path
from scripts.ci_lab.units import Unit

__all__ = [
    "DISABLED",
    "EXPIRING",
    "EXPIRY_S",
    "INDEX",
    "PREFIX",
    "UNFILED",
    "Index",
    "Read",
    "RecordsIndex",
    "Store",
    "Verdict",
]

PREFIX = "agentihooks-ci:"
INDEX = f"{PREFIX}verdict:"
DISABLED = f"{PREFIX}disabled"
UNFILED = f"{PREFIX}unfiled"
EXPIRING = ("static", "test")
EXPIRY_S = 7 * 24 * 60 * 60

Read = Callable[[str, str], str | None]


@dataclass(frozen=True)
class Verdict:
    kind: str
    key: str
    passed: bool
    flaky: bool
    seconds: float

    def __post_init__(self) -> None:
        """Refuse a flaky red: flaky marks a pass after a failure on identical inputs."""
        if self.flaky and not self.passed:
            raise ValueError(f"a flaky verdict is a pass: {self.key}")


def _json(document: Mapping[str, object]) -> str:
    return json.dumps(document, sort_keys=True)


def _stored(report: bytes) -> Verdict:
    return Verdict(**json.loads(report)["verdict"])


class Index(Protocol):
    """Where the verdicts are held as JSON by unit kind and key."""

    def read(self, kind: str, key: str) -> str | None:
        """Return the entry, or None where none is held."""
        ...

    def write(self, kind: str, key: str, value: str, *, replace: bool) -> bool:
        """Write the entry where none is held, or over the held one with replace, and return whether it was written."""
        ...

    def ahead(self, names: Iterable[tuple[str, str]]) -> Read:
        """Return the lookup to read these entries through, which may take the names and read their entries now."""
        ...


class RecordsIndex:
    """The verdict index in the lab's records, read one entry per call."""

    def __init__(self, client: Any) -> None:
        self.client = client

    def read(self, kind: str, key: str) -> str | None:
        return self.client.get(f"{INDEX}{kind}:{key}")

    def write(self, kind: str, key: str, value: str, *, replace: bool) -> bool:
        expiry = EXPIRY_S if kind in EXPIRING else None
        return bool(self.client.set(f"{INDEX}{kind}:{key}", value, nx=not replace, ex=expiry))

    def ahead(self, names: Iterable[tuple[str, str]]) -> Read:
        return self.read


class Store:
    """Verdicts by unit key: a write once index over the report and log objects it rebuilds from. An entry of an
    `EXPIRING` kind lives `EXPIRY_S` from its write, which no read renews; an entry of any other kind never expires."""

    def __init__(self, client: Any, objects: Objects, index: Index | None = None) -> None:
        self.client = client
        self.objects = objects
        self.index = index or RecordsIndex(client)

    def get(self, kind: str, key: str, *, bypass_negative: bool = False) -> Verdict | None:
        """Return the stored verdict, or None for an unknown key, a disabled kind or a bypassed negative verdict."""
        return self._answer(self._disabled, self.index.read, bypass_negative, kind, key)

    def reader(self, units: Sequence[Unit], *, bypass_negative: bool = False) -> Callable[[str, str], Verdict | None]:
        """Return the lookup to ask for each of these units: `get`, the entries of the kinds that are not disabled read
        ahead where the index does so. It asks once per kind whether that kind is disabled, so a kind disabled later
        misses from the next reader on."""
        disabled = cache(self._disabled)
        read = self.index.ahead((unit.kind, unit.key) for unit in units if not disabled(unit.kind))
        return partial(self._answer, disabled, read, bypass_negative)

    def _disabled(self, kind: str) -> bool:
        return bool(self.client.sismember(DISABLED, kind))

    def _answer(
        self, disabled: Callable[[str], bool], read: Read, bypass_negative: bool, kind: str, key: str
    ) -> Verdict | None:
        if disabled(kind):
            return None
        raw = read(kind, key)
        if raw is None:
            return None
        verdict = Verdict(**json.loads(raw))
        return None if bypass_negative and not verdict.passed else verdict

    def put(self, verdict: Verdict, report: Mapping[str, object], log: bytes) -> bool:
        """Store a verdict once; return False when its report exists, indexing that report only where unindexed."""
        report_path = unit_path(verdict.kind, verdict.key, "report")
        log_path = unit_path(verdict.kind, verdict.key, "log")
        document = {"report": dict(report), "verdict": asdict(verdict)}
        written = self.objects.write_once(report_path, _json(document).encode())
        if written:
            self.objects.write_once(log_path, log)
        stored = verdict if written else _stored(self.objects.read(report_path))
        self._index(stored, replace=written)
        return written

    def disable(self, kind: str) -> None:
        """Stop reuse of a kind: every get of it misses until enable."""
        self.client.sadd(DISABLED, kind)

    def enable(self, kind: str) -> None:
        """Resume reuse of a kind."""
        self.client.srem(DISABLED, kind)

    def keep_unfiled(self, kind: str, record: str) -> None:
        """Record a kind's mismatches whose task is not filed yet, replacing the kind's earlier record."""
        self.client.hset(UNFILED, kind, record)

    def unfiled(self) -> dict[str, str]:
        """Return the record of every kind whose mismatch task is not filed yet."""
        return dict(self.client.hgetall(UNFILED))

    def filed(self, kind: str) -> None:
        """Drop a kind's unfiled record once its task is filed."""
        self.client.hdel(UNFILED, kind)

    def reindex(self) -> int:
        """Rebuild the index from the stored report objects; return how many entries it added."""
        reports = [path for path in self.objects.keys(ROOT) if is_report(path)]
        return sum(self._index(_stored(self.objects.read(path)), replace=False) for path in reports)

    def _index(self, verdict: Verdict, *, replace: bool) -> bool:
        return self.index.write(verdict.kind, verdict.key, _json(asdict(verdict)), replace=replace)
