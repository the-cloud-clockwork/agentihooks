import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch


def kept() -> bool:
    from scripts.scheduler import service as scheduler
    from scripts.stream_keeper import service

    looks, closed = list[float](), list[bool]()
    start = Mock(return_value=True)

    class Connection:
        async def connect(self, url: str, **options: object) -> None:
            pass

        async def close(self) -> None:
            closed.append(True)

    async def look(self: service.Keeper, client: Connection, now: float) -> list[object]:
        looks.append(now)
        if len(looks) == 3:
            raise asyncio.CancelledError
        return []

    with TemporaryDirectory() as folder:
        settings = service.Settings(
            url="nats://127.0.0.1:1",
            monitors={},
            stores={},
            rescue=Path(folder),
            binary="unused",
            tick_s=0.01,
        )
        with (
            patch.object(service, "Client", Connection),
            patch.object(service.Keeper, "tick", look),
            patch.object(scheduler, "ensure_running", start),
        ):
            try:
                asyncio.run(asyncio.wait_for(service.run(settings, lambda _: None), timeout=1))
            except asyncio.CancelledError:
                pass
            except TimeoutError:
                return False

    return (
        len(looks) == 3
        and closed == [True]
        and not start.called
        and all(later - earlier >= settings.tick_s for earlier, later in zip(looks, looks[1:]))
    )
