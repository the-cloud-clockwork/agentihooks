"""Live check that the installed hive lists the repository of a swarm beside one without settings, names that one once and
still fails on a store that does not answer, played over a stand in for the store."""

import io
from contextlib import redirect_stderr
from unittest.mock import Mock, patch

SERVED = {"slug": "served", "repo": "github.com/probe/served", "max_eng": "1", "max_ci": "0", "state": "running"}


def serves_the_others() -> bool:
    from scripts.hive import config, registry, repositories
    from scripts.storage.errors import StoreSilent
    from scripts.swarm import readable_swarms
    from scripts.swarm.store import SwarmError

    def settings(key: str) -> dict[str, str]:
        return SERVED if ":served:" in key else {}

    redis = Mock()
    redis.smembers.return_value = {"gone", "served"}
    redis.hgetall.side_effect = settings

    def listed() -> list[str]:
        return config._repositories(redis, [SERVED["repo"]])  # pyright: ignore[reportPrivateUsage]

    log = io.StringIO()
    with (
        patch.object(readable_swarms, "_LEFT_OUT", set[str]()),
        patch.object(registry, "hives", return_value=[]),
        patch.object(repositories, "listed", return_value=[]),
        redirect_stderr(log),
    ):
        try:
            served = [listed(), listed()] == [[SERVED["repo"]]] * 2
        except SwarmError:
            return False
        redis.hgetall.side_effect = StoreSilent("silent")
        try:
            listed()
        except StoreSilent:
            return served and log.getvalue().count("swarm gone left out") == 1
    return False
