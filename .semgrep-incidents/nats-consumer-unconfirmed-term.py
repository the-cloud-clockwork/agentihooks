from nats.aio.msg import Msg

from scripts.events.nats import _term


class Unconfirmed:
    def __init__(self, message: Msg) -> None:
        self.message = message

    async def _fetch(self) -> None:
        # ruleid: nats-consumer-unconfirmed-term
        await self.message.term()


class Confirmed:
    def __init__(self, message: Msg) -> None:
        self.message = message

    async def _fetch(self) -> None:
        # ok: nats-consumer-unconfirmed-term
        await _term(self.message)


class Elsewhere:
    def __init__(self, message: Msg) -> None:
        self.message = message

    async def drop(self) -> None:
        # ok: nats-consumer-unconfirmed-term
        await self.message.term()
