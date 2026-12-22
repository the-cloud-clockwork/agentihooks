"""The lab's verdict index on the event bus, off unless `CI_LAB_VERDICTS_ON_BUS` is the string true:
python -m scripts.ci_lab verdict-buckets creates its two buckets where they are missing and prints both.
Entries of the `store.EXPIRING` kinds go to a bucket whose maximum age is `store.EXPIRY_S`, every other kind to one with
no age. The disabled and unfiled records stay on Redis. Nothing is copied from the Redis index: a unit with no verdict
runs."""

import sys
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import replace
from functools import partial
from typing import TYPE_CHECKING, Any, cast

from scripts.ci_lab.objects import Objects
from scripts.ci_lab.store import EXPIRING, Store, Verdict
from scripts.ci_lab.units import Unit
from scripts.events.bus import Bus, StateConflict, StateRefused, StateStore
from scripts.events.config import BusConfig

if TYPE_CHECKING:
    from scripts.events.nats import NatsBus

__all__ = ["AGED", "KEPT", "READERS", "SWITCH", "BusStore", "VerdictsUnreachable", "buckets", "main", "opened"]

SWITCH = "CI_LAB_VERDICTS_ON_BUS"
AGED = "ci-lab-verdicts"
KEPT = "ci-lab-verdicts-kept"
READERS = 32


class VerdictsUnreachable(RuntimeError):
    """The bus did not answer a read or a write of the verdict index, so no unit's verdict is known."""


def _entry(kind: str, key: str) -> str:
    return f"{kind}.{key}"


def _asked[T](call: Callable[[], T]) -> T:
    from nats.errors import Error

    try:
        return call()
    except (Error, OSError, StateRefused) as error:
        raise VerdictsUnreachable(f"verdict index: {type(error).__name__}: {error}") from error


class BusStore(Store):
    """A verdict store whose index is two bus buckets, one of them with a maximum age."""

    def __init__(self, client: Any, objects: Objects, aged: StateStore, kept: StateStore) -> None:
        super().__init__(client, objects)
        self.aged = aged
        self.kept = kept

    def _bucket(self, kind: str) -> StateStore:
        return self.aged if kind in EXPIRING else self.kept

    def _read(self, kind: str, key: str) -> str | None:
        entry = _asked(lambda: self._bucket(kind).get(_entry(kind, key)))
        return None if entry is None else entry.value.decode()

    def _write(self, kind: str, key: str, value: str, *, replace: bool) -> bool:
        bucket, name = self._bucket(kind), _entry(kind, key)
        while True:
            with suppress(StateConflict):
                _asked(partial(bucket.create, name, value.encode()))
                return True
            if not replace:
                return False
            held = _asked(partial(bucket.get, name))
            if held is not None:
                with suppress(StateConflict):
                    _asked(partial(bucket.update, name, value.encode(), held.revision))
                    return True

    def reader(self, units: Sequence[Unit], *, bypass_negative: bool = False) -> Callable[[str, str], Verdict | None]:
        """Read the verdicts of these units now, `READERS` at a time, and return a lookup of what was read. Each is an
        exact read, whose cost the size of the bucket leaves alone; `get_many` over a whole suite reads every entry."""
        names = dict.fromkeys((unit.kind, unit.key) for unit in units)
        disabled = {kind for kind in {kind for kind, _ in names} if self._disabled(kind)}
        asked = [(kind, key) for kind, key in names if kind not in disabled]
        with ThreadPoolExecutor(READERS) as pool:
            held = dict(zip(asked, pool.map(lambda name: self._read(*name), asked)))
        found = {name: self._usable(raw, bypass_negative) for name, raw in held.items() if raw is not None}
        return lambda kind, key: found.get((kind, key))


def _bus(environ: Mapping[str, str], provision: bool) -> tuple[Bus, Callable[[str], StateStore]]:
    from scripts.events.factory import open_bus

    config = replace(BusConfig.from_environ(environ), provision=provision, scoped=False)
    bus = open_bus(config)
    if config.backend != "nats":
        return bus, bus.state
    return bus, lambda bucket: cast("NatsBus", bus).state(bucket, fleet=True)


def opened(environ: Mapping[str, str], client: Any, objects: Objects) -> Store:
    """Return the verdict store the environment names: the Redis index, or the bus buckets once the switch is on."""
    if environ.get(SWITCH) != "true":
        return Store(client, objects)
    _, state = _bus(environ, provision=False)
    return BusStore(client, objects, state(AGED), state(KEPT))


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
