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
        self.ends: dict[str, float] = {}
        self.now = 0.0
        self.running = ["probe"]

    def set(self, key: str, value: str, nx: bool = False, ex: int | None = None) -> bool:
        if nx and self.get(key) is not None:
            return False
        self.kept[key] = value
        self.ends[key] = self.now + ex if ex is not None else float("inf")
        return True

    def get(self, key: str) -> str | None:
        if self.now >= self.ends.get(key, float("inf")):
            self.delete(key)
        return self.kept.get(key)

    def delete(self, key: str) -> None:
        self.kept.pop(key, None)
        self.ends.pop(key, None)


    def pipeline(self) -> Any:
        pipe = MagicMock()
        pipe.__enter__.return_value = pipe
        pipe.set.side_effect = self.set
        return pipe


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

    def starts() -> bool:
        smoke.checked_at = 0.0
        return smoke.after_update(records, max(records.now, smoke.CHECK_S))

    with (
        patch.object(stores, "RedisStore", Store),
        patch.object(smoke, "image", images),
        patch.object(smoke, "checked_at", 0.0),
        patch.object(smoke, "shutil", SimpleNamespace(which=str)),
        patch.object(smoke, "subprocess", MagicMock()),
        patch.object(smoke, "lent", side_effect=smoke.Refused("no login is free")),
        redirect_stdout(StringIO()),
    ):
        started = [starts()]
        records.running = ["another", "probe"]
        started.append(starts())
        smoke.command(Store(records), Namespace(slug="another", kind=None))
        started.append(starts())
        images.return_value = "two"
        started.append(starts())
        records.now = 7_199
        started.append(starts())
        records.now = 7_201
        started.append(starts())
        records.now = 10_801
        smoke.report(Store(records), "another", {"passed": True, "runs": []})
        smoke.command(Store(records), Namespace(slug="another", kind=None))
        started.append(starts())
        for elapsed in (7_201, 2_591_999, 2_592_001):
            records.now = 10_801 + elapsed
            started.append(starts())
    return started == [True, False, False, True, False, True, False, False, False, True]
