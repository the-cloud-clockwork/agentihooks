"""The swarm's keys over the two buckets that hold them: the login keys have one of their own, which few logins read.

The prefix of a key says which bucket holds it. A step changes one bucket, so one that names keys of both is refused, and
commands with no transaction around them are run for each bucket apart.
"""

from collections.abc import Callable, Iterable
from functools import partial
from typing import Any

from scripts.events.record_names import BUCKET, LOGIN_BUCKET, bucket_of
from scripts.inbox import record_bell
from scripts.inbox.record_layout import TWO_BUCKETS
from scripts.inbox.record_store import WILDCARD, BucketRecords, Call, RecordStore, keys_of
from scripts.inbox.records import Step
from scripts.storage.errors import StoreRefused


class Stores:
    """One RecordStore for both buckets. records is the bucket of the swarm's other keys, which holds the gate."""

    def __init__(self, records: BucketRecords) -> None:
        self.records = records
        two, cuts = records.logins is not records, partial(record_bell.cuts, records.bus)
        self._main = RecordStore(records, BUCKET if two else "", cuts)
        self._logins = RecordStore(records.logins, LOGIN_BUCKET, cuts) if two else self._main

    def _store(self, keys: Iterable[str], watched: Step | None = None) -> RecordStore:
        found = {self._logins if bucket_of(key) == LOGIN_BUCKET else self._main for key in keys}
        if watched is not None and watched.read:
            found.add(self._logins if watched.records is self._logins.records else self._main)
        if len(found) > 1:
            raise StoreRefused(TWO_BUCKETS)
        return found.pop() if found else self._main

    def step(self) -> Step:
        return self._main.step()

    def forget(self) -> None:
        for store in dict.fromkeys((self._main, self._logins)):
            store.forget()

    def as_one[T](self, body: Callable[[], T], keys: Iterable[str], checked: bool) -> T:
        """body as one step on the bucket of the swarm's other keys; a login key it names is read and stored apart."""
        return self._main.as_one(body, keys, checked)

    def watch(self, step: Step, keys: Iterable[str]) -> None:
        names = [*keys]
        store = self._store(names, step)
        step.records = store.records
        store.watch(step, names)

    def read(self, calls: list[Call], watched: Step | None = None, together: bool = False) -> list[Any]:
        if watched is None and not together:
            return self.apart(calls, RecordStore.read)
        return self._store(keys_of(calls), watched).read(calls, watched, together)

    def transact(self, calls: list[Call], watched: Step | None = None) -> list[Any]:
        return self._store(keys_of(calls), watched).transact(calls, watched)

    def apart(self, calls: list[Call], run: Callable[[RecordStore, list[Call]], list[Any]]) -> list[Any]:
        """The answers of calls in their order, each bucket's calls run together."""
        stores = [self._store(keys_of([call])) for call in calls]
        answers: list[Any] = [None] * len(calls)
        for store in dict.fromkeys(stores):
            places = [place for place, held in enumerate(stores) if held is store]
            for place, answer in zip(places, run(store, [calls[place] for place in places])):
                answers[place] = answer
        return answers

    def scan(self, pattern: str = "*", kind: str | None = None) -> list[str]:
        """The keys that match a pattern, of both buckets when its first segment does not say which one."""
        if WILDCARD.search(pattern.split(":", 1)[0]):
            return [key for store in dict.fromkeys((self._main, self._logins)) for key in store.scan(pattern, kind)]
        return self._store([pattern]).scan(pattern, kind)

    def key_names(self, pattern: str) -> list[str]:
        return self._store([pattern]).key_names(pattern)

    def hash_page(self, name: str, cursor: int, count: int) -> tuple[int, dict[str, str]]:
        return self._store([name]).hash_page(name, cursor, count)
