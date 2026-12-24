from collections.abc import Callable
from typing import Any

from scripts.storage.errors import StoreError

Clock = Callable[[], float]
Sleep = Callable[[float], None]


def unguarded(scheduler: Any, relaying: Any, passes: int, clock: Clock, sleep: Sleep) -> int:
    done = 0
    while passes == 0 or done < passes:
        # ruleid: lab-pass-uncaught-redis-error
        for action in scheduler.tick(int(clock() * 1000)):
            print(action, flush=True)
        # ruleid: lab-pass-uncaught-redis-error
        for action in relaying.tick():
            print(action, flush=True)
        done += 1
        sleep(1.0)
    return 0


def guards_only_timeouts(scheduler: Any, passes: int, clock: Clock, sleep: Sleep) -> int:
    done = 0
    while passes == 0 or done < passes:
        try:
            # ruleid: lab-pass-uncaught-redis-error
            for action in scheduler.tick(int(clock() * 1000)):
                print(action, flush=True)
        except TimeoutError as error:
            print(f"pass {done + 1} skipped on {error}", flush=True)
        done += 1
        sleep(1.0)
    return 0


def guarded(scheduler: Any, relaying: Any, passes: int, clock: Clock, sleep: Sleep) -> int:
    done = 0
    while passes == 0 or done < passes:
        try:
            # ok: lab-pass-uncaught-redis-error
            for action in scheduler.tick(int(clock() * 1000)):
                print(action, flush=True)
            # ok: lab-pass-uncaught-redis-error
            for action in relaying.tick():
                print(action, flush=True)
        except StoreError as error:
            print(f"pass {done + 1} skipped on {type(error).__name__}: {error}", flush=True)
        done += 1
        sleep(1.0)
    return 0


def unguarded_by_name(scheduler: Any, relaying: Any, passes: int, clock: Clock, sleep: Sleep) -> int:
    ticks = (lambda: scheduler.tick(int(clock() * 1000)), relaying.tick)
    done = 0
    while passes == 0 or done < passes:
        for tick in ticks:
            # ruleid: lab-pass-uncaught-redis-error
            for action in tick():
                print(action, flush=True)
        done += 1
        sleep(1.0)
    return 0


def guarded_by_name(scheduler: Any, relaying: Any, passes: int, clock: Clock, sleep: Sleep) -> int:
    ticks = (lambda: scheduler.tick(int(clock() * 1000)), relaying.tick)
    done = 0
    while passes == 0 or done < passes:
        try:
            for tick in ticks:
                # ok: lab-pass-uncaught-redis-error
                for action in tick():
                    print(action, flush=True)
        except StoreError as error:
            print(f"pass {done + 1} skipped on {type(error).__name__}: {error}", flush=True)
        done += 1
        sleep(1.0)
    return 0
