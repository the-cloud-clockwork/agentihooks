"""Mutation stats records the lab's workers share through its object store.

A stats record is content named: its key covers the test file, every file it reaches, the configuration, the lockfile
and the options, so a worker that lacks one takes the object another worker stored under the same name. One object
holds the record and the parts it refers to. The runner checks a fetched record against its tree as it checks one the
pod made, and every failure of the store, the scheduler or an object is a miss: the worker traces the file itself.
"""

import gzip
import json
import threading
import time
import urllib.error
import urllib.request
import uuid
import zlib
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
from itertools import batched
from pathlib import Path
from typing import Any

from scripts.ci_lab.worker import SERVER_ERROR, UNANSWERED, Client
from scripts.ci_mutation.stats_dependencies import SHARED, digest  # pyright: ignore[reportUnknownVariableType]

__all__ = ["CALL_SECONDS", "Shared", "Wanted"]

CALL_SECONDS = 10.0
SECONDS = 60.0
LANES = 16
BATCH = 500
FIELDS = frozenset({"status", "tests", "durations", "cpu", "key", "inputs", "scope", "measured", "discovery"})
UNSIGNED = (*UNANSWERED, ValueError, KeyError)
UNREADABLE = (
    OSError,
    EOFError,
    zlib.error,
    ValueError,
    KeyError,
    TypeError,
    AttributeError,
    RecursionError,
    MemoryError,
)

Wanted = Mapping[str, str]


def _parts(record: Mapping[str, Any]) -> set[str]:
    """Return the names of the parts a record refers to: its inputs and each test's dependencies."""
    dependencies: Mapping[str, str] = record.get("dependencies", {})
    return {record["inputs"], *dependencies.values()}


def _sound(record: Mapping[str, Any], parts: Mapping[str, Any], key: str) -> bool:
    """Whether an object holds the whole record of key: every field, every part under its own digest and a time for
    each test it names."""
    durations = record["durations"]
    return (
        record.keys() >= FIELDS
        and (record["key"], record["status"]) == (key, 0)
        and _parts(record) == parts.keys()
        and all(digest(value) == name for name, value in parts.items())
        and isinstance(parts[record["inputs"]], dict)
        and all(isinstance(seconds, int | float) for seconds in durations.values())
        and all(test in durations for tests in record["tests"].values() for test in tests)
    )


def _place(path: Path, text: str) -> None:
    """Write a file whole, since other units of the pod read the folder."""
    staging = path.with_name(f"{path.name}.{uuid.uuid4().hex}")
    staging.write_text(text)
    staging.replace(path)


def _point(folder: Path, item: Wanted) -> None:
    """Point the test file of the record at it."""
    _place(folder / f"{item['pointer']}.index", item["key"])


def _kept(folder: Path, item: Wanted) -> bool:
    """Whether the folder holds the record, which a unit of another head may have pointed its test file away from."""
    kept = (folder / f"{item['key']}.json").is_file()
    if kept:
        _point(folder, item)
    return kept


def _packed(folder: Path, item: Wanted) -> bytes:
    """Return the object of a record the folder holds."""
    record = json.loads((folder / f"{item['key']}.json").read_text())
    parts = {name: json.loads((folder / f"{name}{SHARED}").read_text()) for name in _parts(record)}
    return gzip.compress(json.dumps({"record": record, "shared": parts}).encode())


def _unpacked(folder: Path, item: Wanted, data: bytes) -> bool:
    """Put the record an object holds into the folder, or return False when the object is broken."""
    try:
        found = json.loads(gzip.decompress(data))
        record, parts = found["record"], found["shared"]
        if not _sound(record, parts, item["key"]):
            return False
        for name, value in parts.items():
            _place(folder / f"{name}{SHARED}", json.dumps(value, sort_keys=True))
        _place(folder / f"{item['key']}.json", json.dumps(record))
        _point(folder, item)
    except UNREADABLE:
        return False
    return True


@dataclass(frozen=True)
class Shared:
    """The records other workers made, reached through the signed URLs of the lease API. Fetching and storing each end
    within seconds, but for the calls then under way, and at the first call that gets no answer."""

    client: Client
    seconds: float = SECONDS

    def fetch(self, job: str, token: str, folder: Path, wanted: Sequence[Wanted]) -> list[Wanted]:
        """Put the wanted records an object holds into the folder and return those no worker stored."""
        folder.mkdir(parents=True, exist_ok=True)
        lacking = [item for item in wanted if not _kept(folder, item)]
        held = self._each(job, token, "get", lacking, partial(self._got, folder))
        print(f"ci-lab worker: stats records of {job}: {len(wanted)} wanted, {len(held)} from other workers")
        return [item for item in lacking if item["name"] not in held]

    def publish(self, job: str, token: str, folder: Path, made: Sequence[Wanted]) -> None:
        """Store each of these records the folder holds."""
        ready = [item for item in made if (folder / f"{item['key']}.json").is_file()]
        self._each(job, token, "put", ready, partial(self._stored, folder))

    def _got(self, folder: Path, item: Wanted, url: str) -> bool:
        """Fetch one record into the folder; False when its object is broken."""
        return _unpacked(folder, item, self._send(url))

    def _stored(self, folder: Path, item: Wanted, url: str) -> bool:
        """Store one record of the folder; False when the folder no longer holds it whole."""
        try:
            data = _packed(folder, item)
        except UNREADABLE:
            return False
        self._send(url, data)
        return True

    def _send(self, url: str, data: bytes | None = None) -> bytes:
        """PUT the data to a signed URL, or GET it without any, and return the answer's body."""
        request = urllib.request.Request(url, data=data, method="GET" if data is None else "PUT")
        with urllib.request.urlopen(request, timeout=self.client.timeout) as reply:
            return reply.read()

    def _each(
        self, job: str, token: str, method: str, items: Sequence[Wanted], call: Callable[[Wanted, str], bool]
    ) -> set[str]:
        """Call each item with its signed URL, LANES at a time, and return the names of those the call answered True."""
        until = time.monotonic() + self.seconds
        silent = threading.Event()

        def one(item: Wanted, url: str) -> bool:
            """Answer the call, or False once the time is over, the store is silent or it refuses this object."""
            if silent.is_set() or time.monotonic() >= until:
                return False
            try:
                return call(item, url)
            except UNANSWERED as error:
                if not isinstance(error, urllib.error.HTTPError) or error.code >= SERVER_ERROR:
                    silent.set()
                return False

        done: set[str] = set()
        with ThreadPoolExecutor(LANES) as pool:
            for batch in batched(items, BATCH):
                if silent.is_set() or time.monotonic() >= until:
                    break
                try:
                    urls = self.client.record_urls(job, token, method, [item["name"] for item in batch])
                except UNSIGNED:
                    break
                signed = [item for item in batch if item["name"] in urls]
                answers = pool.map(one, signed, [urls[item["name"]] for item in signed])
                done.update(item["name"] for item, answered in zip(signed, answers, strict=True) if answered)
        return done
