"""Removes one message of a stream by its sequence."""

import json

from nats.js import JetStreamContext

from .record_names import LOGIN_BUCKET

LOGIN_STORES = frozenset({LOGIN_BUCKET, "hive-credentials"})


async def remove(js: JetStreamContext, stream: str, sequence: int, store: str = "") -> None:
    """Remove a message, and have the server erase it only when store, the state store it is of, holds login records.
    An erase rewrites and syncs the message's whole storage block, and the client's own delete always asks for it."""
    asked: dict[str, int | bool] = {"seq": sequence}
    if store not in LOGIN_STORES:
        asked["no_erase"] = True
    subject = f"{js._prefix}.STREAM.MSG.DELETE.{stream}"  # pyright: ignore[reportPrivateUsage]
    await js._api_request(subject, json.dumps(asked).encode())  # pyright: ignore[reportPrivateUsage]
