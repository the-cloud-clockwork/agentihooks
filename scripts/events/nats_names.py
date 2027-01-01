import re
from collections.abc import Mapping
from typing import Any, cast

from nats.js.api import StreamInfo
from nats.js.errors import NotFoundError

from . import nats_replicas, nkey
from .memory import subject_matches

LEGACY_CONSUMER = re.compile(r"[A-Za-z0-9_-]+")


def permits(jwt: str, subject: str) -> bool:
    """Whether a login's own claims let it publish subject."""
    return allows(nkey.claims(jwt)["nats"].get("pub", {}), subject)


def allows(permissions: Mapping[str, list[str]], subject: str) -> bool:
    """Whether the publish rights of a login's claims cover subject; no allow list covers every one not denied."""
    allow, deny = permissions.get("allow", []), permissions.get("deny", [])
    allowed = not allow or any(subject_matches(pattern, subject) for pattern in allow)
    return allowed and not any(subject_matches(pattern, subject) for pattern in deny)


def publish_rights(credentials: str | None) -> dict[str, list[str]]:
    """The publish rights in a login's claims, empty, which denies nothing, without a login or where they are not the
    lists the server reads."""
    if credentials is None:
        return {}
    pub = nkey.claims(nkey.parse_creds(credentials)[0])["nats"].get("pub")
    readable = isinstance(pub, dict) and all(isinstance(pub.get(key, []), list) for key in ("allow", "deny"))
    return cast(dict[str, list[str]], pub) if readable else {}


async def _stream_in_use(js: Any, desired: str, legacy: str) -> tuple[str, StreamInfo | None]:
    for name in (legacy, desired):
        try:
            return name, await js.stream_info(name)
        except NotFoundError:
            continue
    return desired, None


async def read_stream(js: Any, desired: str, legacy: str) -> str:
    """The name of the stream in use for a caller that only reads: unlike existing_stream it publishes nothing."""
    name, _ = await _stream_in_use(js, desired, legacy)
    return name


@nats_replicas.opening
async def existing_stream(js: Any, desired: str, legacy: str) -> str:
    name, info = await _stream_in_use(js, desired, legacy)
    if info is not None:
        await nats_replicas.heard(js, info)
    return name


async def root_stream(js: Any, desired: str, legacy: str, credentials: str | None) -> str:
    if credentials is not None:
        request = f"{nkey.api_name(credentials)}.STREAM.INFO.{legacy}"
        if not permits(nkey.parse_creds(credentials)[0], request):
            return legacy
    return await existing_stream(js, desired, legacy)


async def existing_consumer(js, stream: str, desired: str, legacy: str) -> str:
    if desired == legacy or not LEGACY_CONSUMER.fullmatch(legacy):
        return desired
    for name in (legacy, desired):
        try:
            await js.consumer_info(stream, name)
        except NotFoundError:
            continue
        return name
    return desired


async def queue_binding(js, desired: str, legacy: str, durable: str, legacy_durable: str) -> str:
    for stream, consumer in ((legacy, legacy_durable), (desired, durable)):
        try:
            await js.consumer_info(stream, consumer)
        except NotFoundError:
            continue
        return stream
    return desired
