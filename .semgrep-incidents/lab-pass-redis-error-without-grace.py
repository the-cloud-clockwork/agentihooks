from collections.abc import Callable
from typing import Any

from scripts.storage.errors import StoreError

from scripts.ci_lab import verdict_bus
from scripts.swarm import redis_grace

Clock = Callable[[], float]
Sleep = Callable[[float], None]


def skips_forever(scheduler: Any, passes: int, clock: Clock, sleep: Sleep) -> int:
    done = 0
    while passes == 0 or done < passes:
        # ruleid: lab-pass-redis-error-without-grace
        try:
            for action in scheduler.tick(int(clock() * 1000)):
                print(action, flush=True)
        except StoreError as error:
            print(f"pass {done + 1} skipped on {type(error).__name__}: {error}", flush=True)
        done += 1
        sleep(1.0)
    return 0


def resets_but_never_asks(scheduler: Any, passes: int, clock: Clock, sleep: Sleep, grace_s: float) -> int:
    outage = redis_grace.Outage(grace_s, clock)
    done = 0
    while passes == 0 or done < passes:
        # ruleid: lab-pass-redis-error-without-grace
        try:
            for action in scheduler.tick(int(clock() * 1000)):
                print(action, flush=True)
            outage.ended()
        except StoreError:
            print(f"pass {done + 1} skipped", flush=True)
        done += 1
        sleep(1.0)
    return 0


def exits_past_the_window(scheduler: Any, passes: int, clock: Clock, sleep: Sleep, grace_s: float) -> int:
    outage = redis_grace.Outage(grace_s, clock)
    done = 0
    while passes == 0 or done < passes:
        # ok: lab-pass-redis-error-without-grace
        try:
            for action in scheduler.tick(int(clock() * 1000)):
                print(action, flush=True)
            outage.ended()
        except StoreError as error:
            if not outage.tolerated():
                print(f"pass {done + 1} ends the scheduler past the {grace_s:g}s grace window", flush=True)
                return 1
            print(f"pass {done + 1} skipped on {type(error).__name__}: {error}", flush=True)
        done += 1
        sleep(1.0)
    return 0


def keeps_the_answer(scheduler: Any, passes: int, clock: Clock, sleep: Sleep, grace_s: float) -> int:
    outage = redis_grace.Outage(grace_s, clock)
    done = 0
    while passes == 0 or done < passes:
        # ok: lab-pass-redis-error-without-grace
        try:
            scheduler.tick(int(clock() * 1000))
            outage.ended()
        except StoreError:
            lapsed = not outage.tolerated()
            if lapsed:
                return 1
        done += 1
        sleep(1.0)
    return 0


def skips_forever_beside_another_handler(scheduler: Any, passes: int, clock: Clock, sleep: Sleep) -> int:
    done = 0
    while passes == 0 or done < passes:
        # ruleid: lab-pass-redis-error-without-grace
        try:
            scheduler.tick(int(clock() * 1000))
        except StoreError as error:
            print(f"pass {done + 1} skipped on {type(error).__name__}: {error}", flush=True)
        except verdict_bus.VerdictsUnreachable as error:
            print(f"pass {done + 1} skipped: {error}", flush=True)
        done += 1
        sleep(1.0)
    return 0


def exits_beside_another_handler(scheduler: Any, passes: int, clock: Clock, sleep: Sleep, grace_s: float) -> int:
    outage = redis_grace.Outage(grace_s, clock)
    done = 0
    while passes == 0 or done < passes:
        # ok: lab-pass-redis-error-without-grace
        try:
            scheduler.tick(int(clock() * 1000))
            outage.ended()
        except StoreError as error:
            if not outage.tolerated():
                print(f"pass {done + 1} exits 1: {error!r}", flush=True)
                return 1
        except verdict_bus.VerdictsUnreachable as error:
            outage.ended()
            print(f"pass {done + 1} skipped: {error}", flush=True)
        done += 1
        sleep(1.0)
    return 0


def skips_forever_after_another_handler(scheduler: Any, passes: int, clock: Clock, sleep: Sleep) -> int:
    done = 0
    while passes == 0 or done < passes:
        # ruleid: lab-pass-redis-error-without-grace
        try:
            scheduler.tick(int(clock() * 1000))
        except verdict_bus.VerdictsUnreachable as error:
            print(f"pass {done + 1} skipped: {error}", flush=True)
        except StoreError as error:
            print(f"pass {done + 1} skipped on {type(error).__name__}: {error}", flush=True)
        done += 1
        sleep(1.0)
    return 0


def skips_forever_on_either_error(scheduler: Any, passes: int, clock: Clock, sleep: Sleep) -> int:
    done = 0
    while passes == 0 or done < passes:
        # ruleid: lab-pass-redis-error-without-grace
        try:
            scheduler.tick(int(clock() * 1000))
        except (StoreError, verdict_bus.VerdictsUnreachable) as error:
            print(f"pass {done + 1} skipped: {error}", flush=True)
        done += 1
        sleep(1.0)
    return 0


def exits_after_another_handler(scheduler: Any, passes: int, clock: Clock, sleep: Sleep, grace_s: float) -> int:
    outage = redis_grace.Outage(grace_s, clock)
    done = 0
    while passes == 0 or done < passes:
        # ok: lab-pass-redis-error-without-grace
        try:
            scheduler.tick(int(clock() * 1000))
            outage.ended()
        except verdict_bus.VerdictsUnreachable:
            outage.ended()
        except StoreError as error:
            if not outage.tolerated():
                print(f"pass {done + 1} exits 1: {error!r}", flush=True)
                return 1
        done += 1
        sleep(1.0)
    return 0
