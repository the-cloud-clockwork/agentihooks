"""Seat launches for slave seats, master seats two and up and the dispatcher: the placing step reserves the seat and
starts a detached child, and the next pass reads the child's result, so init-agent never holds the placement worker."""

import json
import os
import subprocess
import sys
import uuid
from dataclasses import dataclass
from typing import Any

from scripts.master_login_chain import BUDGET
from scripts.swarm.runtime import SWARM_HOME, HerdrRuntime, deferring
from scripts.swarm.store import DISPATCH, SLAVE, connect  # pyright: ignore[reportUnknownVariableType]

LIFETIME_MS = int((BUDGET.spawn + 60) * 1000)
MODULE = "scripts.swarm.seat_launch"
ENDED = ("stopping", "stopped")
STARTED = "started detached {lane} launch {pid} in seat {seat}"
REFUSED = "{lane} launch refused in seat {seat}: the controller lease changed before dispatch"
FAILED = "{lane} launch failed in seat {seat}: {error}"
ENDING = "{lane} launch skipped in seat {seat}: the swarm is {state}"


@dataclass(frozen=True)
class SeatClaim:
    lane: str
    name: str
    payload: dict[str, Any]


def key(store: Any, slug: str, seat: str) -> str:
    return store.key(slug, "seat-launch", seat)


def index(store: Any, slug: str) -> str:
    return store.key(slug, "seat-launches")


def results_key(store: Any, slug: str, lane: str) -> str:
    return store.key(slug, "seat-launch-results", lane)


def reserved(store: Any, slug: str) -> set[str]:
    """The seat addresses whose launch is still in flight. Only release removes an index member, so a reader never
    drops a seat another pass has just reserved again."""
    seats = sorted(store.redis.smembers(index(store, slug)))
    if not seats:
        return set()
    held = store.redis.mget([key(store, slug, seat) for seat in seats])
    return {seat for seat, value in zip(seats, held) if value is not None}


def results(store: Any, slug: str, lane: str) -> list[str]:
    with store.redis.pipeline() as pipe:
        pipe.lrange(results_key(store, slug, lane), 0, -1)
        pipe.delete(results_key(store, slug, lane))
        found, _ = pipe.execute()
    return [line for entry in found for line in json.loads(entry)]


def release(store: Any, slug: str, seat: str, reservation: str, actions: list[str] | None = None) -> None:
    from scripts.storage.errors import Changed

    with store.redis.pipeline() as pipe:
        try:
            pipe.watch(key(store, slug, seat))
            if pipe.get(key(store, slug, seat)) != reservation:
                return
            pipe.multi()
            if actions is not None:
                lane = json.loads(reservation)["lane"]
                pipe.rpush(results_key(store, slug, lane), json.dumps(actions))
                pipe.pexpire(results_key(store, slug, lane), LIFETIME_MS)
            pipe.delete(key(store, slug, seat))
            pipe.srem(index(store, slug), seat)
            pipe.execute()
        except Changed:
            return


def start(slug: str, config: Any, store: Any, runtime: Any, claim: SeatClaim, now_ms: int) -> list[str]:
    from scripts.inbox.seats import seat_address
    from scripts.swarm import master_fallback

    if config.state in ENDED:
        return []
    seat = seat_address(slug, claim.name)
    held = getattr(runtime, "held", None)
    token = uuid.uuid4().hex
    reservation = json.dumps(
        {
            "token": token,
            "epoch": held.epoch if held else None,
            "lane": claim.lane,
            "name": claim.name,
            "payload": claim.payload,
            "at": now_ms,
        }
    )
    store.redis.sadd(index(store, slug), seat)
    if not store.redis.set(key(store, slug, seat), reservation, nx=True, px=LIFETIME_MS):
        return []
    log = SWARM_HOME / slug / "seat-launch.log"
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("ab") as output:
            child = subprocess.Popen(
                [sys.executable, "-P", "-m", MODULE, slug, seat, token],
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                env=master_fallback.launch_env(os.environ),
            )
    except OSError:
        release(store, slug, seat, reservation)
        raise
    return [STARTED.format(lane=claim.lane, pid=child.pid, seat=seat)]


def place(slug: str, config: Any, store: Any, runtime: Any, claim: SeatClaim, now_ms: int) -> str:
    if claim.lane == SLAVE:
        from scripts.swarm_v2 import slave_seats

        return slave_seats.launch(slug, config, store, runtime, claim.name, claim.payload, now_ms)
    if claim.lane == DISPATCH:
        from scripts.swarm import dispatch_seat

        return dispatch_seat.launch(slug, config, store, runtime, claim.payload, now_ms)
    from scripts.swarm_v2 import master_fill

    return master_fill.launch(slug, config, store, runtime, claim.name, claim.payload, now_ms)


def _outcome(store: Any, slug: str, seat: str, claim: dict[str, Any]) -> list[str]:
    from scripts.swarm import controller, lease
    from scripts.swarm_v2.runtime.routed import routed

    lane = claim["lane"]
    held = lease.current(store, slug)
    config = store.config(slug)
    if held is None or held.epoch != claim["epoch"]:
        return [REFUSED.format(lane=lane, seat=seat)]
    if config.state in ENDED:
        return [ENDING.format(lane=lane, seat=seat, state=config.state)]
    runtime = controller.FencedRuntime(
        store,
        slug,
        held,
        routed(herdr=deferring(HerdrRuntime())),
        controller.deployment_for(config, os.environ),
    )
    with lease.held_pass(store, slug, held):
        now_ms = lease.now_ms(store)
        return [place(slug, config, store, runtime, SeatClaim(lane, claim["name"], claim["payload"]), now_ms)]


def run(store: Any, slug: str, seat: str, token: str) -> list[str]:
    reservation: str | None = store.redis.get(key(store, slug, seat))
    if not reservation or json.loads(reservation)["token"] != token:
        return []
    claim = json.loads(reservation)
    try:
        actions = _outcome(store, slug, seat, claim)
    except BaseException as exc:
        release(store, slug, seat, reservation, [FAILED.format(lane=claim["lane"], seat=seat, error=exc)])
        raise
    release(store, slug, seat, reservation, actions)
    return actions


def main(argv: list[str]) -> int:
    run(connect(), argv[0], argv[1], argv[2])
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
