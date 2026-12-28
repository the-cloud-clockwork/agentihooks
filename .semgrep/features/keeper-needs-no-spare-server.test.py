from typing import Any

NO_PLACE = 10075


class Refused(Exception):
    code = 0


async def ask(client: Any, subject: str, body: dict[str, Any]) -> dict[str, Any]:
    return {}


async def one_copy(client: Any, stream: Any) -> None:
    await ask(client, f"STREAM.UPDATE.{stream.name}", {"num_replicas": 1})


async def raised(client: Any, stream: Any, lowered: bool) -> None:
    await ask(client, f"STREAM.UPDATE.{stream.name}", {"num_replicas": stream.wanted})


async def removed(client: Any, name: str, server: str) -> None:
    # ok: keeper-needs-no-spare-server
    await ask(client, f"STREAM.PEER.REMOVE.{name}", {"peer": server})


async def asks_by_itself(client: Any, name: str, server: str) -> None:
    # ruleid: keeper-needs-no-spare-server
    await ask(client, f"STREAM.PEER.REMOVE.{name}", {"peer": server})


async def asks_the_servers_itself(client: Any, name: str, server: str) -> None:
    # ruleid: keeper-needs-no-spare-server
    await client.request(f"$JS.API.STREAM.PEER.REMOVE.{name}", b"{}", timeout=10)


async def stops_at_the_refusal(client: Any, stream: Any, server: str) -> None:
    # ruleid: keeper-needs-no-spare-server
    await removed(client, stream.name, server)


async def taken(client: Any, stream: Any, server: str, lowered: bool) -> bool:
    try:
        # ok: keeper-needs-no-spare-server
        await removed(client, stream.name, server)
        return lowered
    except Refused as refusal:
        if lowered or refusal.code != NO_PLACE:
            raise
    await one_copy(client, stream)
    # ok: keeper-needs-no-spare-server
    await removed(client, stream.name, server)
    return True


async def leaves_the_stream_at_one_copy(client: Any, stream: Any) -> None:
    lowered = False
    for server in stream.holders:
        # ruleid: keeper-needs-no-spare-server
        lowered = await taken(client, stream, server, lowered)


async def lead(client: Any, stream: Any) -> None:
    lowered = False
    for server in stream.holders:
        # ok: keeper-needs-no-spare-server
        lowered = await taken(client, stream, server, lowered)
    await raised(client, stream, lowered)
