from collections.abc import Callable, Iterable
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from scripts.hub.admission import Admission
from scripts.inbox.record_step import Moved
from scripts.swarm.naming import build

SLUG = "claim-winner"


def survives() -> bool:
    name = build("engineer", "a1b2c3", 1)
    held: dict[str, str] = {}
    released: list[str] = []
    answers: list[Any] = []

    def joined(body: Callable[[], Any], keys: Iterable[str], checked: bool) -> Any:
        return body()

    def unclaim(slug: str, task: str, owner: str) -> None:
        released.append(owner)
        held.pop("name", None)

    def key(*parts: str) -> str:
        return ":".join(parts)

    def claimant(slug: str, task: str) -> str | None:
        return held.get("name")

    store: Any = SimpleNamespace(redis=SimpleNamespace(run_as_one=joined), key=key, claimant=claimant)
    unread: Any = SimpleNamespace()
    first: Any = Admission(store, unread, unread, lambda: 1)
    second: Any = Admission(store, unread, unread, lambda: 1)

    def claim(hub: Any, hive: str) -> Any:
        request = {"task": "task", "lane": "eng", "hive": hive, "generation": 0}
        return hub._claim(SLUG, request, {"task": {}}, {}, None, None, None)

    def committed(*args: Any) -> dict[str, str]:
        args[-1].append(name)
        held["name"] = name
        return {"name": name}

    def aborted(*args: Any) -> None:
        args[-1].append(name)
        answers.append(claim(first, "hive-a"))
        raise Moved("the losing claim never committed")

    try:
        with (
            patch.object(first, "_taken", committed),
            patch.object(second, "_taken", aborted),
            patch.object(second, "_unclaim", unclaim),
        ):
            try:
                claim(second, "hive-b")
            except Moved:
                return answers == [{"name": name}] and held.get("name") == name and not released
            return False
    finally:
        first._readers.shutdown(wait=True)
        second._readers.shutdown(wait=True)
