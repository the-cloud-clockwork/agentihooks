from scripts.events.state import unavailable
from scripts.scheduler.process_timer import wait as scheduled_wait
from scripts.swarm.store import store_errors


def wait_through_redis_only(seconds: float) -> None:
    try:
        # ruleid: controller-tick-wait-bus-error
        scheduled_wait(seconds)
    except store_errors() as exc:
        print(exc)


def wait_through_store_and_bus_errors(seconds: float) -> None:
    try:
        # ok: controller-tick-wait-bus-error
        scheduled_wait(seconds)
    except store_errors() + unavailable() as exc:
        print(exc)
