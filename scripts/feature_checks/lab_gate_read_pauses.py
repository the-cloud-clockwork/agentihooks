from collections.abc import Callable
from concurrent.futures import Future
from contextlib import redirect_stdout
from io import StringIO
from typing import cast
from unittest.mock import Mock, patch


def _submit(
    reader: Callable[[str, str, tuple[str, ...]], dict[str, str]],
    repo: str,
    head: str,
    names: tuple[str, ...],
) -> Future[dict[str, str]]:
    future: Future[dict[str, str]] = Future()
    try:
        future.set_result(reader(repo, head, names))
    except Exception as error:
        future.set_exception(error)
    return future


def _failed_read_waits() -> bool:
    from scripts.ci_lab import github_gate

    clock = [100.0]
    asked: list[tuple[str, float]] = []
    key = ("example/gate-read-check", "a" * 40, ("unit",))
    other = (key[0], "b" * 40, key[2])
    answer = {"unit": "success", "_run": "stand-in"}

    def read(_repo: str, head: str, _names: tuple[str, ...]) -> dict[str, str]:
        asked.append((head, clock[0]))
        if len(asked) == 1:
            raise OSError("stand-in read refused")
        return answer

    background = github_gate.Background(cast("github_gate.Reader", read), clock=lambda: clock[0])
    results = [background(*key)]
    clock[0] = 102
    results.append(background(*key))
    for now in (102, 110, 116.999):
        clock[0] = now
        results.append(background(*key))
    results.extend([background(*other), background(*other)])
    before = list(asked)
    clock[0] = 117
    results.extend([background(*key), background(*key)])
    return (
        results == [None] * 6 + [answer, None, answer]
        and before == [(key[1], 100), (other[1], 116.999)]
        and asked == before + [(key[1], 117)]
    )


def _repository_limit_stays() -> bool:
    from scripts.ci_lab import github_gate, manifests

    clock = [100.0]
    refused = Mock(status_code=403, headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": "160"}, text="")
    answered = Mock(status_code=200, headers={}, json=Mock(return_value={"workflow_runs": []}))
    token = Mock(get_token=Mock(return_value="stand-in"))
    clients: list[manifests.Actions] = []

    def client(repo: str) -> manifests.Actions:
        clients.append(api := manifests.Actions(repo, token))
        return api

    reader = github_gate.Reader(client)
    repo = "example/gate-read-check"
    first = reader.client(repo)
    if reader.client(repo) is not first or reader.client("example/other-check") is first or len(clients) != 2:
        return False
    with (
        patch.object(manifests.requests, "get", side_effect=[refused, answered]) as get,
        patch.object(manifests.time, "time", lambda: clock[0]),
    ):
        background = github_gate.Background(reader, clock=lambda: clock[0])
        key = (repo, "a" * 40, ("unit",))
        background(*key)
        background(*key)
        for now in (102, 116, 132, 148, 159):
            clock[0] = now
            for head in ("a" * 40, "b" * 40):
                background(repo, head, key[2])
                background(repo, head, key[2])
        held = get.call_count == 1
        clock[0] = 160
        other = (repo, "c" * 40, key[2])
        background(*other)
        result = background(*other)
        return held and get.call_count == 2 and result == {"unit": "missing"} and len(clients) == 2


def holds() -> bool:
    from scripts.ci_lab import github_gate

    with (
        redirect_stdout(StringIO()),
        patch.object(github_gate, "ThreadPoolExecutor", return_value=Mock(submit=_submit)),
    ):
        return _failed_read_waits() and _repository_limit_stays()
