from collections.abc import Generator
from contextlib import contextmanager
from typing import Any
from unittest.mock import MagicMock, patch

SLUG = "probe"
REFUSED = "another starter holds the master launch lock"


def _play(path: str, refusal: str) -> list[str]:
    from scripts.swarm import master_lock, reboot, snapshot, take_master
    from scripts.swarm.store import SwarmError

    events: list[str] = []
    store, runtime = MagicMock(), MagicMock()
    store.redis.get.return_value = "old boot"

    @contextmanager
    def held(*_given: Any) -> Generator[str]:
        events.append("locked")
        yield refusal
        events.append("released")

    def started(*_given: Any) -> list[str]:
        events.append("started")
        return []

    module, helper = {
        "restore": (snapshot, "_restore"),
        "reboot": (reboot, "_boot_pass"),
        "take": (take_master, "_take"),
    }[path]
    with patch.object(master_lock, "held", held), patch.object(module, helper, started):
        try:
            if path == "restore":
                snapshot.restore(store, SLUG, set(), runtime=runtime)
            elif path == "reboot":
                answer = reboot.boot_pass(SLUG, store, None, runtime, 1, current="new boot")
                if refusal and answer == [refusal]:
                    events.append("refused")
            else:
                take_master.take(store, SLUG, "", runtime, 1)
        except SwarmError as exc:
            if str(exc) == refusal:
                events.append("refused")
    return events


def locked(_store: Any, _slug: str, _name: str) -> bool:
    return all(
        _play(path, "") == ["locked", "started", "released"]
        and _play(path, REFUSED) in (["locked", "refused"], ["locked", "released", "refused"])
        for path in ("restore", "reboot", "take")
    )
