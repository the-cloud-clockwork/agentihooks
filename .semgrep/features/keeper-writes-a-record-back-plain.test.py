from typing import Any

from scripts.stream_keeper import mend


async def sends_a_record_as_it_was_stored(client: Any, one: mend.Record) -> Any:
    # ruleid: keeper-writes-a-record-back-plain
    return await client.request(one.subject, one.data, timeout=10.0, headers=one.headers)


async def publishes_a_record_as_it_was_stored(client: Any, one: mend.Record) -> None:
    # ruleid: keeper-writes-a-record-back-plain
    await client.publish(one.subject, one.data, headers=one.headers)


def knows_one_kind_of_steering_header() -> str:
    # ruleid: keeper-writes-a-record-back-plain
    STEERS = "Nats-Expected-"
    return STEERS


async def sends_a_record_plain(client: Any, one: mend.Record) -> Any:
    headers = {key: value for key, value in one.headers.items() if not key.startswith(mend.STEERS)}
    # ok: keeper-writes-a-record-back-plain
    return await client.request(one.subject, one.data, timeout=10.0, headers=headers)


def knows_every_kind_of_steering_header() -> tuple[str, ...]:
    # ok: keeper-writes-a-record-back-plain
    STEERS = ("Nats-Expected-", "Nats-Batch-")
    return STEERS
