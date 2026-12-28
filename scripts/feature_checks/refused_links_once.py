"""Live check that one status answer asks a store that refuses the links of the masters members once, asked of the
installed status and hive name readers over one planted hive held in memory."""

import time
from collections.abc import Callable
from functools import partial
from typing import Any
from unittest.mock import MagicMock, patch

HIVE = {"id": "main", "name": "hive-ab23", "room": 3}


def _asks(error: BaseException, read: Callable[[Any], object]) -> int:
    """How often one status run asks a store that answers every read of the links with the error."""
    from scripts.hive import auth, hive_state, registry
    from scripts.swarm import status

    asked: list[Any] = []

    def parts(client: Any) -> dict[str, str]:
        asked.append(client)
        time.sleep(0.1)
        raise error

    with (
        patch.object(auth, "parts", parts),
        patch.object(hive_state, "index", return_value=[HIVE["id"]]),
        patch.object(registry, "show", return_value=HIVE),
        patch.object(status, "readable_hives", return_value=([HIVE], {})),
        status.one_run(),
    ):
        read(MagicMock())
    return len(asked)


def _shown(store: Any) -> None:
    """The two readers a status answer runs beside each other, then one more."""
    from scripts.hive import fold, hive_names
    from scripts.swarm import status

    status.at_once(partial(status.shown_hives, store), partial(hive_names.by_id, store.redis))
    fold.owners(store.redis, [HIVE])


def _timed_out(store: Any) -> None:
    from scripts.hive import fold

    for _ in range(2):
        try:
            fold.owners(store.redis, [HIVE])
        except TimeoutError:
            continue


def once() -> bool:
    """Whether a refusal is asked for once in a run and a timeout that is no refusal is asked again."""
    from scripts.events import state

    return _asks(state.refused()[0](), _shown) == 1 and _asks(TimeoutError(), _timed_out) == 2
