"""Live check that a Dev push round whose failed tests hold one error text sends one notice, which shows the text once
and asks the landing of the file they all name, though its message names the task without the word."""

from typing import Any
from unittest.mock import MagicMock, Mock, patch

SAID = "RuntimeError: the servers need a memory mount"
ROUND = {
    "id": 9,
    "status": "completed",
    "conclusion": "failure",
    "head_sha": "red",
    "html_url": "https://example.com/9",
    "run_attempt": 1,
}
LANDED = [
    {"sha": "a", "message": "Keep the servers in memory for t-one-cause; refs #1"},
    {"sha": "b", "message": "Change a test; task t-two"},
    {"filename": "tests/servers.py"},
    {"filename": "tests/test_1.py"},
]
DOC = {"tasks": [{"id": "t-one-cause", "claimed_by": "ci@1"}, {"id": "t-two", "claimed_by": "ci@2"}]}


def _read(_: str, endpoint: str, *__: Any) -> list[dict[str, Any]]:
    if "/compare/" in endpoint:
        return LANDED
    if "path=tests/servers.py" in endpoint:
        return [{"sha": "a"}]
    if "path=tests/test_1.py" in endpoint:
        return [{"sha": "b"}]
    return [{"id": n, "name": f"leg {n}", "runner_name": "r"} for n in range(6)] if "/jobs?" in endpoint else []


def _log(_: str, __: Any, endpoint: str, *___: str) -> str:
    leg = endpoint.split("/")[-2]
    report = f"tests/test_{leg}.py:7: in test_it\ntests/servers.py:3: in storage\nE   {SAID}"
    return f"___ test_it ___\n{report}\n=== short test summary info ===\nFAILED tests/test_{leg}.py::test_it - {SAID}\n"


def _store() -> MagicMock:
    kept: dict[str, set[str]] = {}

    def smembers(name: str) -> set[str]:
        return set(kept.get(name, ()))

    def sadd(name: str, *values: str) -> None:
        kept.setdefault(name, set()).update(values)

    store = MagicMock()
    store.redis.smembers.side_effect = smembers
    store.redis.sadd.side_effect = sadd
    store.redis.get.return_value = None
    return store


def tells_one_cause_once() -> bool:
    from scripts.swarm import dev_push_watch

    watch: Any = dev_push_watch
    mail = MagicMock(seats={"ci@1": "ci-1@probe", "ci@2": "ci-2@probe"}, master="master@probe", slug="probe")
    store = _store()
    with (
        patch.object(watch, "_read", side_effect=_read),
        patch.object(watch, "_api", side_effect=_log),
        patch.object(watch, "Mail", return_value=mail),
    ):
        for _ in range(2):
            watch._round("probe", store, DOC, "/repo", ROUND, [], Mock())
    told = [call.args[1:] for call in mail.send.call_args_list]
    return (
        len(told) == 1
        and told[0][0] == "ci-1@probe"
        and told[0][1].count(SAID) == 1
        and "likeliest first: t-one-cause, t-two." in told[0][1]
    )
