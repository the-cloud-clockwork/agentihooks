import logging
from collections.abc import Mapping
from contextlib import closing
from dataclasses import asdict, replace
from typing import TYPE_CHECKING

from scripts import seat_priority

if TYPE_CHECKING:
    from scripts.inbox.record_client import StoreClient


def _qualified(environ: Mapping[str, str], request: seat_priority.Request, harness: str) -> bool:
    from scripts.events.config import BusConfig
    from scripts.events.factory import open_bus
    from scripts.hive import account_slots

    try:
        config = replace(BusConfig.from_environ(environ), provision=False, scoped=True)
        with closing(open_bus(config)) as bus:
            ask = account_slots.asker(bus, request.member.split("/", 1)[0] or account_slots.UNBOUND, request.hive)
            return (
                ask(
                    {
                        "op": "priority_wait",
                        "hive": request.hive,
                        "harness": harness,
                        "priority": asdict(request),
                        "dry_run": True,
                    }
                )
                is True
            )
    except Exception as error:
        logging.getLogger(__name__).warning(f"native priority qualification unavailable: {type(error).__name__}")
        return False


def update(redis: "StoreClient", request: seat_priority.Request, qualified: bool, reason: str) -> None:
    if request.rank >= 2:
        return
    for resource in (f"hive:{request.hive}", f"slots:{request.hive}"):
        if qualified:
            seat_priority.remember(redis, resource, request, reason)
        else:
            seat_priority.forget(redis, resource, request.identity, expected_member=request.member)


def prepare(
    redis: "StoreClient",
    environ: Mapping[str, str],
    request: seat_priority.Request,
    harness: str,
    *,
    dry_run: bool = False,
) -> bool:
    qualified = request.rank >= 2 or _qualified(environ, request, harness)
    if not dry_run:
        update(redis, request, qualified, "launch awaiting admission")
    return qualified
