"""The job started hook of the runner chart ends a job of an outside pull request before its first step."""

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "deploy/helm/agentihooks-ci-runners/files/refuse-outside.sh"
OWN = {"id": 77, "full_name": "example/own"}
FORK = {"id": 99, "full_name": "outsider/own"}
REFUSED = "::error title=Refused by these runners::"

LISTENER = """trap 'echo interrupted >> "$TREE/log"; kill -KILL "$(cat "$TREE/worker")"' INT
"$BASH" "$TREE/worker.sh" &
wait $!; code=$?
while kill -0 $! 2>/dev/null; do wait $!; code=$?; done
exit "$code"
"""
DEAF_LISTENER = """trap 'echo interrupted >> "$TREE/log"' INT
"$BASH" "$TREE/worker.sh" &
wait $!; code=$?
while kill -0 $! 2>/dev/null; do wait $!; code=$?; done
exit "$code"
"""
WORKER = """echo $$ > "$TREE/worker"
code=0
"$BASH" -e "$HOOK" || code=$?
echo "later step" >> "$TREE/log"
exit "$code"
"""


def _pull(head: dict[str, Any] | None, **more: Any) -> dict[str, Any]:
    return {"repository": OWN, "pull_request": {"number": 5, "head": {"repo": head}, "base": {"repo": OWN}}, **more}


def _comment(**repository: Any) -> dict[str, Any]:
    return {
        "action": "created",
        "issue": {"number": 5, "pull_request": {"url": "https://example.invalid/5"}},
        "repository": {**OWN, **repository},
    }


def _run(
    tmp_path: Path, name: str, event: str | None, api: str | None = None, listener: str = LISTENER
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """Run the hook as the runner does: listener, worker, then bash -e on the script."""
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "sleep").write_text(
        '#!/usr/bin/env bash\nkill -0 "$(cat "$TREE/worker")" 2>/dev/null || exit 0\nexec /bin/sleep 0.05\n'
    )
    answer = "exit 22\n"
    if api is not None:
        (tmp_path / "api.json").write_text(api)
        answer = f"cat '{tmp_path}/api.json'\n"
    (tools / "curl").write_text(f"#!/usr/bin/env bash\necho \"$*\" >> '{tmp_path}/calls'\n{answer}")
    for tool in tools.iterdir():
        tool.chmod(0o755)
    (tmp_path / "worker.sh").write_text(WORKER)
    (tmp_path / "listener.sh").write_text(listener)
    path = tmp_path / "event.json"
    if event is not None:
        path.write_text(event)
    result = subprocess.run(
        ["bash", str(tmp_path / "listener.sh")],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env={
            "PATH": f"{tools}:{os.environ['PATH']}",
            "TREE": str(tmp_path),
            "HOOK": str(SCRIPT),
            "GITHUB_EVENT_PATH": str(path),
            "GITHUB_EVENT_NAME": name,
            "GITHUB_REPOSITORY": str(OWN["full_name"]),
            "GITHUB_REPOSITORY_ID": str(OWN["id"]),
            "GITHUB_API_URL": "https://api.example.invalid",
        },
    )
    log = tmp_path / "log"
    return result, log.read_text().splitlines() if log.exists() else []


def _assert_refused(result: subprocess.CompletedProcess[str], log: list[str], why: str) -> None:
    assert REFUSED in result.stdout, result.stdout + result.stderr
    assert why in result.stdout
    assert log == ["interrupted"]
    assert result.returncode != 0


def _assert_runs(result: subprocess.CompletedProcess[str], log: list[str]) -> None:
    assert REFUSED not in result.stdout
    assert log == ["later step"], result.stdout + result.stderr
    assert result.returncode == 0


@pytest.mark.feature("ci-runners-refuse-outside-pull-requests")
@pytest.mark.parametrize("head", [FORK, None], ids=["fork", "deleted fork"])
@pytest.mark.parametrize(
    "name", ["pull_request", "pull_request_target", "pull_request_review", "pull_request_review_comment"]
)
def test_a_pull_request_from_another_repository_is_refused(
    tmp_path: Path, name: str, head: dict[str, Any] | None
) -> None:
    result, log = _run(tmp_path, name, json.dumps(_pull(head)))
    _assert_refused(result, log, "not in this repository")


@pytest.mark.feature("ci-runners-refuse-outside-pull-requests")
def test_a_fork_that_names_itself_like_the_repository_is_refused(tmp_path: Path) -> None:
    head = {"id": FORK["id"], "full_name": OWN["full_name"]}
    result, log = _run(tmp_path, "pull_request", json.dumps(_pull(head)))
    _assert_refused(result, log, "not in this repository")


@pytest.mark.feature("ci-runners-refuse-outside-pull-requests")
@pytest.mark.parametrize("head", [FORK, None], ids=["fork", "deleted fork"])
def test_a_workflow_run_of_another_repository_is_refused(tmp_path: Path, head: dict[str, Any] | None) -> None:
    event = {"repository": OWN, "workflow_run": {"id": 1, "head_repository": head}}
    result, log = _run(tmp_path, "workflow_run", json.dumps(event))
    _assert_refused(result, log, "not in this repository")


@pytest.mark.feature("ci-runners-refuse-outside-pull-requests")
@pytest.mark.parametrize(
    ("repository", "api"),
    [
        ({"private": False}, json.dumps({"head": {"repo": FORK}})),
        ({"private": False}, json.dumps({"head": {"repo": None}})),
        ({"private": True, "forks_count": 1}, None),
    ],
    ids=["public fork", "public deleted fork", "private with forks"],
)
def test_a_comment_on_an_outside_pull_request_is_refused(
    tmp_path: Path, repository: dict[str, Any], api: str | None
) -> None:
    result, log = _run(tmp_path, "issue_comment", json.dumps(_comment(**repository)), api)
    _assert_refused(result, log, "not in this repository")


@pytest.mark.feature("ci-runners-refuse-outside-pull-requests")
@pytest.mark.parametrize("api", [None, "", "not json"])
def test_a_comment_whose_pull_request_cannot_be_read_is_refused(tmp_path: Path, api: str | None) -> None:
    result, log = _run(tmp_path, "issue_comment", json.dumps(_comment(private=False)), api)
    _assert_refused(result, log, "cannot be read")


@pytest.mark.feature("ci-runners-refuse-outside-pull-requests")
@pytest.mark.parametrize(
    ("name", "event"),
    [
        ("push", None),
        ("push", ""),
        ("push", "{"),
        ("push", "[]"),
        ("push", "{} {}"),
        ("", "{}"),
        ("pull_request", json.dumps({"repository": OWN})),
        ("workflow_run", json.dumps({"repository": OWN})),
    ],
)
def test_an_event_it_cannot_read_is_refused(tmp_path: Path, name: str, event: str | None) -> None:
    result, log = _run(tmp_path, name, event)
    _assert_refused(result, log, "cannot be read")


@pytest.mark.feature("ci-runners-refuse-outside-pull-requests")
@pytest.mark.parametrize(
    ("name", "event"),
    [
        ("pull_request", _pull(OWN)),
        ("pull_request_target", _pull(OWN)),
        ("pull_request_review", _pull(OWN, review={"id": 3})),
        ("workflow_run", {"workflow_run": {"head_repository": OWN}}),
        ("issue_comment", {"repository": OWN, "issue": {"number": 5}}),
        ("issue_comment", _comment(private=True, forks_count=0)),
        ("issues", {"repository": OWN, "issue": {"number": 5}}),
        ("push", {"repository": OWN, "ref": "refs/heads/dev"}),
        ("schedule", {"schedule": "0 * * * *"}),
        ("workflow_dispatch", {"repository": OWN, "inputs": {"pull_request": "5"}}),
        ("repository_dispatch", {"repository": OWN, "client_payload": {}}),
        ("merge_group", {"repository": OWN, "merge_group": {"head_sha": "a"}}),
    ],
)
def test_every_event_of_the_repository_itself_runs(tmp_path: Path, name: str, event: dict[str, Any]) -> None:
    result, log = _run(tmp_path, name, json.dumps(event))
    _assert_runs(result, log)
    assert not (tmp_path / "calls").exists()


@pytest.mark.feature("ci-runners-refuse-outside-pull-requests")
def test_a_comment_on_a_public_pull_request_of_the_repository_itself_runs(tmp_path: Path) -> None:
    api = json.dumps({"head": {"repo": OWN}})
    result, log = _run(tmp_path, "issue_comment", json.dumps(_comment(private=False)), api)
    _assert_runs(result, log)
    url = "https://api.example.invalid/repos/example/own/pulls/5"
    assert url in (tmp_path / "calls").read_text().split()


@pytest.mark.feature("ci-runners-refuse-outside-pull-requests")
def test_a_worker_that_outlives_the_interrupt_is_killed_before_a_later_step(tmp_path: Path) -> None:
    result, log = _run(tmp_path, "pull_request", json.dumps(_pull(FORK)), listener=DEAF_LISTENER)
    _assert_refused(result, log, "not in this repository")
