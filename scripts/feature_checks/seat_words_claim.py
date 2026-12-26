"""Live check that one image starts one live run of the master's seat words for all swarms, that a refused run of
another swarm leaves its claim, and that a new image is played, asked of the installed code over a stand in store."""

from argparse import Namespace
from contextlib import redirect_stdout
from io import StringIO
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch


class _Records:
    """The records the claim is written to, and the running swarms in the order the store lists them."""

    def __init__(self) -> None:
        self.kept: dict[str, str] = {}
        self.running = ["probe"]

    def set(self, key: str, value: str, nx: bool, ex: int) -> bool:
        free = nx and ex > 0 and key not in self.kept
        if free:
            self.kept[key] = value
        return free

    def get(self, key: str) -> str | None:
        return self.kept.get(key)

    def delete(self, key: str) -> None:
        self.kept.pop(key, None)


def once_per_image() -> bool:
    from scripts.swarm import seat_words_smoke as smoke
    from scripts.swarm import store as stores

    class Store(stores.RedisStore):
        def __init__(self, redis: Any) -> None:
            self.redis = redis

        def slugs(self) -> list[str]:
            return self.redis.running

        def config(self, slug: str) -> Any:
            return SimpleNamespace(state="running")

    records = _Records()
    images = MagicMock(return_value="one")
    with (
        patch.object(stores, "RedisStore", Store),
        patch.object(smoke, "image", images),
        patch.object(smoke, "checked_at", 0.0),
        patch.object(smoke, "shutil", SimpleNamespace(which=str)),
        patch.object(smoke, "subprocess", MagicMock()),
        patch.object(smoke, "lent", side_effect=smoke.Refused("no login is free")),
        redirect_stdout(StringIO()),
    ):
        started = [smoke.after_update(records, smoke.CHECK_S)]
        records.running = ["another", "probe"]
        started.append(smoke.after_update(records, smoke.CHECK_S * 2))
        smoke.command(Store(records), Namespace(slug="another", kind=None))
        started.append(smoke.after_update(records, smoke.CHECK_S * 3))
        images.return_value = "two"
        started.append(smoke.after_update(records, smoke.CHECK_S * 4))
    return started == [True, False, False, True]
