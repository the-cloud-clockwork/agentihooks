from typing import Any


async def written(js: Any, subject: str, body: bytes) -> Any:
    # ok: keeper-test-setup-writes-again-what-no-server-took
    return await js.publish(subject, body)


async def filled_at_once(client: Any, copies: int) -> None:
    try:
        js = client.jetstream()
        await js.add_stream(config=None, name="KV_kept", num_replicas=copies)
        for key in ("a", "b"):
            # ruleid: keeper-test-setup-writes-again-what-no-server-took
            await js.publish(f"$KV.kept.{key}", key.encode())
    finally:
        await client.close()


async def filled_at_once_outside_a_block(js: Any) -> None:
    await js.add_stream(name="KV_kept", num_replicas=3)
    # ruleid: keeper-test-setup-writes-again-what-no-server-took
    await js.publish("$KV.kept.a", b"a")


async def filled_through_the_helper(client: Any, copies: int) -> None:
    try:
        js = client.jetstream()
        await js.add_stream(config=None, name="KV_kept", num_replicas=copies)
        for key in ("a", "b"):
            # ok: keeper-test-setup-writes-again-what-no-server-took
            await written(js, f"$KV.kept.{key}", key.encode())
    finally:
        await client.close()


async def filled_on_one_server(js: Any) -> None:
    await js.add_stream(config=None, name="KV_kept")
    # ok: keeper-test-setup-writes-again-what-no-server-took
    await js.publish("$KV.kept.a", b"a")
