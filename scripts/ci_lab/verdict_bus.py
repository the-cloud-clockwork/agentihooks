"""The lab's verdict index on the event bus, off unless `CI_LAB_VERDICTS_ON_BUS` is the string true:
python -m scripts.ci_lab verdict-buckets creates its two buckets where they are missing and prints both.
Entries of the `store.EXPIRING` kinds go to a bucket whose maximum age is `store.EXPIRY_S`, every other kind to one with
no age. The disabled and unfiled records stay in the lab's records. Nothing is copied from the index there: a unit with
no verdict runs."""

import json
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import replace
from functools import partial
from typing import Any

from scripts.ci_lab.objects import Objects
from scripts.ci_lab.store import EXPIRING, Read, Store, Verdict
from scripts.events.bus import Bus, BusClosed, StateConflict, StateEntry, StateRefused, StateStore
from scripts.events.config import BusConfig

__all__ = [
    "AGED",
    "KEPT",
    "READERS",
    "SWITCH",
    "TRIES",
    "BusIndex",
    "VerdictsUnreachable",
    "buckets",
    "main",
    "opened",
    "provision",
]

SWITCH = "CI_LAB_VERDICTS_ON_BUS"
AGED = "ci-lab-verdicts"
KEPT = "ci-lab-verdicts-kept"
READERS = 32
TRIES = 5


class VerdictsUnreachable(RuntimeError):
    """The bus did not settle a read or a write of the verdict index, so no unit's verdict is known."""


def _entry(kind: str, key: str) -> str:
    return f"{kind}.{key}"


def _asked[T](call: Callable[[], T]) -> T:
    from nats.errors import Error

    try:
        return call()
    except (BusClosed, Error, OSError, StateRefused) as error:
        raise VerdictsUnreachable(f"verdict index: {type(error).__name__}: {error}") from error


def _legible(entry: StateEntry) -> str | None:
    """Return the entry's text, or None with a printed line when it holds no verdict: its unit runs and the put that
    follows replaces it."""
    try:
        text = entry.value.decode()
        Verdict(**json.loads(text))
    except (TypeError, ValueError) as error:
        print(f"verdict index: {entry.key} holds no verdict: {type(error).__name__}", flush=True)
        return None
    return text


class BusIndex:
    """The verdict index over two bus buckets, one of them with a maximum age."""

    def __init__(self, aged: StateStore, kept: StateStore) -> None:
        self.aged = aged
        self.kept = kept

    def _bucket(self, kind: str) -> StateStore:
        return self.aged if kind in EXPIRING else self.kept

    def read(self, kind: str, key: str) -> str | None:
        """Return the entry, None once it is missing or holds no verdict, and raise VerdictsUnreachable when the bus does
        not answer."""
        entry = _asked(partial(self._bucket(kind).get, _entry(kind, key)))
        return None if entry is None else _legible(entry)

    def write(self, kind: str, key: str, value: str, *, replace: bool) -> bool:
        """Write the entry where no verdict is held, or over the held one with replace, and return whether it was
        written."""
        bucket, name, entry = self._bucket(kind), _entry(kind, key), value.encode()
        for _ in range(TRIES):
            with suppress(StateConflict):
                _asked(partial(bucket.create, name, entry))
                return True
            held = _asked(partial(bucket.get, name))
            if held is not None:
                if not replace and _legible(held) is not None:
                    return False
                with suppress(StateConflict):
                    _asked(partial(bucket.update, name, entry, held.revision))
                    return True
        raise VerdictsUnreachable(f"verdict index: {name} changed under each of {TRIES} writes")

    def ahead(self, names: Iterable[tuple[str, str]]) -> Read:
        """Read these entries now, `READERS` at a time, and return a lookup of what was read. Each is an exact read,
        whose cost the size of the bucket leaves alone; `get_many` over a whole suite reads every entry."""
        asked = list(dict.fromkeys(names))
        with ThreadPoolExecutor(READERS) as pool:
            held = dict(zip(asked, pool.map(self.read, [kind for kind, _ in asked], [key for _, key in asked])))
        return lambda kind, key: held.get((kind, key))


def _bus(environ: Mapping[str, str], provision: bool) -> tuple[Bus, Callable[[str], StateStore]]:
    from scripts.events.factory import open_bus

    config = replace(BusConfig.from_environ(environ), provision=provision, scoped=False)
    bus = open_bus(config)
    state: Any = bus.state
    return bus, partial(state, fleet=True) if config.backend == "nats" else state


def opened(environ: Mapping[str, str], client: Any, objects: Objects) -> Store:
    """Return the verdict store the environment names: over the lab's records, or two buckets once the switch is on."""
    if environ.get(SWITCH) != "true":
        return Store(client, objects)
    bus, state = _bus(environ, provision=False)
    try:
        return Store(client, objects, BusIndex(state(AGED), state(KEPT)))
    except Exception:
        bus.close()
        raise


def provision(bus: Bus) -> None:
    """Create each verdict bucket that is missing and name one that cannot be. The hub does so at its start, because the
    lab's login may not create streams; a lab bucket never keeps the hub from starting."""
    for bucket in (AGED, KEPT):
        try:
            bus.state(bucket)
        except Exception as error:
            print(f"hub: the lab bucket {bucket} is not there ({type(error).__name__}: {error})", file=sys.stderr)


def buckets(environ: Mapping[str, str]) -> list[str]:
    """Create each verdict bucket that is missing, leave one that exists as it is, and return a line for each."""
    from nats.js.errors import NotFoundError

    lines: list[str] = []
    for bucket in (AGED, KEPT):
        for provision, word in ((False, "exists"), (True, "created")):
            bus, state = _bus(environ, provision)
            try:
                state(bucket)
                lines.append(f"{bucket}: {word}")
                break
            except NotFoundError:
                continue
            finally:
                bus.close()
    return lines


def main(argv: Sequence[str], environ: Mapping[str, str]) -> int:
    """Create the missing verdict buckets and print one line per bucket."""
    if argv:
        sys.stderr.write("usage: python -m scripts.ci_lab verdict-buckets\n")
        return 2
    sys.stdout.write("".join(f"{line}\n" for line in buckets(environ)))
    return 0
