import json
import os
from collections.abc import Mapping
from contextlib import ExitStack
from dataclasses import replace
from typing import Any, cast

from nats.js.errors import NotFoundError

from scripts.events import scheduler_state
from scripts.events.bus import StateStore
from scripts.events.config import BusConfig, store_config
from scripts.events.nats import open_bus
from scripts.events.record_names import BUCKET, LOGIN_BUCKET
from scripts.events.redis_state import AtomicStateStore
from scripts.inbox.bus import durable_name
from scripts.inbox.record_client import StoreClient
from scripts.inbox.record_store import Answering
from scripts.inbox.seats import SeatRegistry, is_seat
from scripts.inbox.store import InboxError
from scripts.scheduler.core import OPEN, Scheduler, bucket
from scripts.swarm import seat_crons
from scripts.swarm.store import RedisStore


def _timers(
    client: StoreClient, address: str, host_state: StateStore | None, environ: Mapping[str, str]
) -> list[dict[str, Any]]:
    shared = seat_crons.document(RedisStore(client), address.rpartition("@")[2])
    host = Scheduler(host_state)
    found: list[dict[str, Any]] = []
    for scheduler in (shared, host) if host_state is not None else (shared,):
        stored = scheduler.state.get(scheduler.name("entries", environ))
        document: dict[str, Any] = json.loads(stored.value) if stored is not None and stored.value else {}
        records: list[dict[str, Any]] = (
            list(cast(dict[str, dict[str, Any]], document["entries"]).values())
            if "entries" in document
            else [json.loads(raw) for raw in client.hgetall(scheduler.key("entries", environ)).values()]
        )
        for record in records:
            if record["kind"] not in ("timer", "cron", "stopwatch") or record["state"] not in OPEN:
                continue
            if any(slot.get("kind") == "inbox" and slot.get("address") == address for slot in record["slots"]):
                found.append({key: record[key] for key in ("id", "kind", "state", "due")})
    return sorted(found, key=lambda record: (record["due"], record["id"]))


def read(address: str, environ: Mapping[str, str] | None = None) -> dict[str, Any]:
    if not is_seat(address) or len(address.split("@")) != 2 or not all(address.split("@")):
        raise InboxError("inbox status requires --of SEAT@SWARM")
    environ = os.environ if environ is None else environ
    try:
        config = BusConfig.from_environ(environ)
        stored_config = store_config(environ)
        if config.backend != "nats" or stored_config.backend != "nats":
            raise InboxError("inbox status needs the configured message server")
        with ExitStack() as stack:
            bus = open_bus(replace(config, provision=False, scoped=True))
            stack.callback(bus.close)
            stored_bus = open_bus(replace(stored_config, provision=False, scoped=True))
            stack.callback(stored_bus.close)
            records = Answering(stored_bus, BUCKET, LOGIN_BUCKET)
            client = StoreClient(lambda: records)
            swarm = address.rpartition("@")[2]
            info = bus.consumer_info(durable_name(swarm, address), swarm if config.scoped else None)
            consumer = None
            if info is not None:
                if info.delivered is None or info.ack_floor is None:
                    raise InboxError("the message server returned incomplete consumer metadata")
                consumer = {
                    "name": info.name,
                    "created": info.created.isoformat(),
                    "delivered": {"consumer_seq": info.delivered.consumer_seq, "stream_seq": info.delivered.stream_seq},
                    "ack_floor": {"consumer_seq": info.ack_floor.consumer_seq, "stream_seq": info.ack_floor.stream_seq},
                }
            host_state: StateStore | None
            if scheduler_state.backend(environ) == "bus":
                host_swarm = environ.get("AGENTIHOOKS_SWARM", "") if stored_config.scoped else ""
                host_bus = open_bus(replace(stored_config, provision=False, scoped=bool(host_swarm)))
                stack.callback(host_bus.close)
                try:
                    host_state = (host_bus.for_swarm(host_swarm) if host_swarm else host_bus).state(bucket(environ))
                except NotFoundError:
                    host_state = None
            else:
                host_state = AtomicStateStore(client, bucket(environ))
            return {
                "seat": address,
                "consumer": consumer,
                "session": SeatRegistry(client).occupant(address).occupant,
                "timers": _timers(client, address, host_state, environ),
            }
    except Exception:
        raise InboxError("inbox status could not read the configured message server and seat records") from None
