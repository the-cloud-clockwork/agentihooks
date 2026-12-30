"""Live check that a Dev push round whose runner was lost asks no landing for a repair, tells the slave seat once and
starts again once, while a job with a failed step still asks its landing."""

from typing import Any
from unittest.mock import MagicMock, Mock, patch

UNENDED = {"status": "in_progress", "conclusion": None}
FAILED = {"status": "completed", "conclusion": "failure"}
LOST = {"id": 1, "name": "short / leg 1", "runner_name": "runner-a", "steps": [UNENDED]}
RED = {"id": 2, "name": "short / leg 2", "runner_name": "runner-b", "steps": [FAILED, UNENDED]}
ROUND = {
    "id": 9,
    "status": "completed",
    "conclusion": "failure",
    "head_sha": "red",
    "html_url": "https://example.com/9",
    "run_attempt": 1,
}
DOC = {"tasks": [{"id": "t-one", "claimed_by": "ci@1"}]}


def _read(_: str, endpoint: str, *__: Any) -> list[dict[str, Any]]:
    if endpoint.endswith("/annotations"):
        return [{"message": "The self-hosted runner lost communication with the server."}]
    if "/compare/" in endpoint:
        return [{"sha": "a", "message": "Change it; task t-one"}]
    if "/jobs?" in endpoint:
        return [LOST, RED]
    return [ROUND] if "/runs?" in endpoint else []


def _store() -> MagicMock:
    kept: dict[str, set[str]] = {}

    def smembers(name: str) -> set[str]:
        return set(kept.get(name, ()))

    def sadd(name: str, *values: str) -> None:
        kept.setdefault(name, set()).update(values)

    store = MagicMock()
    store.redis.smembers.side_effect = smembers
    store.redis.sadd.side_effect = sadd
    store.redis.exists.return_value = 0
    return store


def asks_no_landing() -> bool:
    from scripts.swarm import dev_push_watch

    watch: Any = dev_push_watch
    mail = MagicMock(seats={"ci@1": "ci-1@probe"}, master="master@probe")
    mail.send.return_value = ["told"]
    api = Mock(return_value="FAILED tests/test_one.py::test_one - assert")
    with (
        patch.object(watch, "_read", side_effect=_read),
        patch.object(watch, "_api", api),
        patch.object(watch, "Mail", return_value=mail),
    ):
        watch._round("probe", _store(), DOC, "/repo", ROUND, [], Mock())
    told = {call.args[1]: call.args[2] for call in mail.send.call_args_list}
    started = [call for call in api.call_args_list if "POST" in call.args]
    return (
        set(told) == {"ci-1@probe", "slave@probe"}
        and "leg 1" not in told["ci-1@probe"]
        and "leg 1 on runner-a" in told["slave@probe"]
        and "leg 2" not in told["slave@probe"]
        and len(started) == 1
    )
