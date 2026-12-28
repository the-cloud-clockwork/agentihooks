from typing import Any


async def deletes_a_stream_past_the_rights(client: Any, name: str) -> Any:
    # ruleid: keeper-asks-the-servers-through-its-rights
    return await client.request(f"$JS.API.STREAM.DELETE.{name}", b"{}")


async def ask(client: Any, subject: str) -> Any:
    # ok: keeper-asks-the-servers-through-its-rights
    return await client.request(f"$JS.API.{subject}", b"{}")
