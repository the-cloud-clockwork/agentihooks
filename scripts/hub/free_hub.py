"""The hub without the loops answers the claims: a hub at work on reactors hands each claim to the one that holds none."""

import json
import sys
import threading
from collections.abc import Callable
from typing import Any, cast

from scripts.events.bus import SERVE_WAITED_MS, PayloadTooLarge, unheard
from scripts.hive.account_slots import REQUEST_TIMEOUT_MS
from scripts.hub import lease

NAME = "claims"
ADDRESS = "_INBOX.hub-claims"
QUEUE = "hub-claims"


class FreeHub:
    """Which hub is free of loops, told by the lease NAME, and the way a claim reaches it. Only the hub's own login may
    publish under ADDRESS, so a claim that arrives there was judged by its hive's subject at the hub that sends it."""

    def __init__(self, bus: Any, holder: str, ttl_ms: int, clock: lease.Clock = lease.wall_ms) -> None:
        self._bus, self._holder, self._clock = bus, holder, clock
        self._leases = bus.state(lease.BUCKET)
        self._lease = lease.Lease(self._leases, NAME, holder, ttl_ms, clock)
        self._free: lease.LeaseState | None = None
        self._told: str | None = None
        self._gone = False
        self._turn = threading.Lock()

    def settle(self, at_work: bool) -> None:
        """Keep the lease while this hub holds no loop, give it back once it holds one, and learn who has it then. A
        hub at work says who answers the claims when that changes; one that left settles nothing more."""
        with self._turn:
            if self._gone:
                return
            if not at_work:
                self._free = self._told = None
                self._lease.acquire()
                return
            self._lease.release()
            free = self._free = lease.read(self._leases, NAME)
            left = 0 if free is None or free.holder == self._holder else free.expires_ms - self._clock()
            answers = free.holder if free is not None and left > 0 else ""
            if answers != self._told:
                self._told = answers
                said = (
                    f"{answers} answers the claims, its lease runs {left} ms more"
                    if answers
                    else f"no other hub answers the claims, {self._holder} answers them itself"
                )
                print(f"hub: {said}", file=sys.stderr)

    def leave(self) -> None:
        """Give the lease back as this hub stops, so the other hub learns at its next settle that no hub is free of
        loops and hands no claim to one that is gone."""
        with self._turn:
            self._gone, self._free = True, None
            self._lease.release()

    @property
    def known(self) -> bool:
        """Whether another hub was free of loops when this one last settled, and its lease still runs."""
        free = self._free
        return free is not None and free.expires_ms > self._clock()

    def passed(self, subject: str, data: bytes) -> bytes | None:
        """The free hub's answer to a claim, or None when this hub answers it itself: it is free, no hub is, or the
        free one is gone. A free hub that heard the claim and stays silent raises TimeoutError, since it may grant it."""
        free = self._free
        if free is None or free.holder == self._holder or free.expires_ms <= self._clock() or not _claims(data):
            return None
        waited = SERVE_WAITED_MS.get()
        sent = {"subject": subject, "request": data.decode(), "arrived_ms": self._clock() - waited}
        try:
            left = max(1, REQUEST_TIMEOUT_MS - waited)
            return cast(bytes, self._bus.request(f"{ADDRESS}.{free.holder}", json.dumps(sent).encode(), left))
        except TimeoutError as error:
            if not unheard(error):
                raise
            self._free = None
            return None

    def serve(
        self, answer: Callable[[str, bytes], bytes], refusal: Callable[[str, bytes, PayloadTooLarge], bytes]
    ) -> None:
        """Answer the claims handed to this hub, their wait counted from their arrival at the hub that sent them."""

        def handed(_: str, data: bytes) -> bytes:
            sent = json.loads(data)
            waited = max(SERVE_WAITED_MS.get(), self._clock() - sent["arrived_ms"])
            if waited >= REQUEST_TIMEOUT_MS:
                raise RuntimeError(f"dropped a claim on {sent['subject']!r}, handed over after {waited} ms")
            token = SERVE_WAITED_MS.set(waited)
            try:
                return answer(sent["subject"], sent["request"].encode())
            finally:
                SERVE_WAITED_MS.reset(token)

        def refused(_: str, data: bytes, error: PayloadTooLarge) -> bytes:
            sent = json.loads(data)
            return refusal(sent["subject"], sent["request"].encode(), error)

        self._bus.serve(f"{ADDRESS}.{self._holder}", QUEUE, handed, wait_ms=REQUEST_TIMEOUT_MS, refusal=refused)


def _claims(data: bytes) -> bool:
    try:
        request: object = json.loads(data)
    except ValueError:
        return False
    return isinstance(request, dict) and cast(dict[str, object], request).get("op") == "admit"
