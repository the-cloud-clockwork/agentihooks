import asyncio
from contextlib import ExitStack
from math import inf, isclose
from types import SimpleNamespace
from unittest.mock import patch

from nats.aio.client import Client
from nats.aio.msg import Msg
from nats.aio.subscription import Subscription
from nats.errors import TimeoutError

from scripts.events import nats_batch
from scripts.packaging import failover_patience as patience


async def _answered(delay: float) -> bool:
    now = [0.0]
    requests: list[float] = []

    async def server(
        client: Client, subject: str, payload: bytes, timeout: float, headers: dict[str, str] | None = None
    ) -> Msg:
        requests.append(timeout)
        now[0] += min(delay, timeout)
        if delay > timeout:
            raise TimeoutError
        return Msg(_client=client, data=b"answer")

    clock = SimpleNamespace(monotonic=lambda: now[0])
    with ExitStack() as cleanup:
        cleanup.enter_context(patch.object(Client, "request", Client.request))
        cleanup.enter_context(patch.object(Subscription, "next_msg", Subscription.next_msg))
        cleanup.enter_context(patch.object(nats_batch, "TIMEOUT_S", nats_batch.TIMEOUT_S))
        cleanup.enter_context(patch.object(patience, "time", clock))
        cleanup.enter_context(patch.object(Client, "_request_new_style", server))
        with patience.late_answers() as answers:
            try:
                result = await Client().request("drill.proof", b"proof", timeout=5.0)
            except TimeoutError:
                return delay == inf and isclose(now[0], 15) and isclose(answers.slowest, 15) and requests == [15.0]
            return (
                result.data == b"answer" and isclose(now[0], 11) and isclose(answers.slowest, 11) and requests == [15.0]
            )


def waited() -> bool:
    return asyncio.run(_answered(11.0)) and asyncio.run(_answered(inf))
