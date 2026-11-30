"""agentihooks ci lab rerequest: the check run it accepts, the notice it signs and posts, and every refusal."""

import argparse
import hashlib
import hmac
import http.client
import json
import os
import subprocess
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any

import pytest

from scripts.ci_lab import head_notice, rerequest
from scripts.ci_lab.webhooks import NOTICE_SECRET_ENV, head_events, notice_event
from scripts.cli_delegates import delegated_cli

pytestmark = pytest.mark.unit

SIGNER = "notice-signer"
RECEIVER = "https://receiver.invalid/lab/head"
ACTOR = "agenticore-app[bot]"
ENVIRON = {head_notice.URL_ENV: RECEIVER, NOTICE_SECRET_ENV: SIGNER, head_notice.ACTOR_ENV: ACTOR}
REPO = "https://github.com/acme/widgets"
URL = f"{REPO}/runs/11"
HEAD = "a" * 40
BASE = "b" * 40
MOVED = "c" * 40


def check_run(**changes: Any) -> dict[str, Any]:
    """Return a neutral lab check run on the head of pull request 7, as GitHub's check run read returns it."""
    run = {
        "name": "lab/lint",
        "conclusion": "neutral",
        "head_sha": HEAD,
        "html_url": URL,
        "pull_requests": [{"number": 7, "head": {"sha": HEAD}, "base": {"sha": BASE}}],
    }
    return {**run, **changes}


class Answer:
    """A receiver answer as urlopen gives it: a context manager carrying the HTTP status."""

    def __init__(self, status: int) -> None:
        self.status = status

    def __enter__(self) -> "Answer":
        return self

    def __exit__(self, *exc: object) -> None:
        return None


def recording(sent: list[urllib.request.Request], status: int = 200) -> Callable[..., Answer]:
    """Return an opener that keeps each request sent with the notice timeout and answers status."""

    def opener(request: urllib.request.Request, timeout: float) -> Answer:
        assert timeout == head_notice.TIMEOUT_S
        sent.append(request)
        return Answer(status)

    return opener


def reading(run: Mapping[str, Any], asked: list[str]) -> Callable[[str], Mapping[str, Any]]:
    """Return a check run reader that keeps each endpoint asked for and answers run."""

    def reader(endpoint: str) -> Mapping[str, Any]:
        asked.append(endpoint)
        return run

    return reader


def rerequested(
    run: Mapping[str, Any], environ: Mapping[str, str] = ENVIRON, url: str = URL, status: int = 200
) -> tuple[int, list[str], list[urllib.request.Request]]:
    """Run the command on url against run and return its exit code, the endpoints read and the requests sent."""
    asked: list[str] = []
    sent: list[urllib.request.Request] = []
    code = rerequest.command(argparse.Namespace(check_run=url), environ, reading(run, asked), recording(sent, status))
    return code, asked, sent


def body(request: urllib.request.Request) -> dict[str, Any]:
    """Return the JSON body of a request sent."""
    assert isinstance(request.data, bytes)
    return json.loads(request.data)


@pytest.mark.feature("lab-rerequest-notice")
def test_a_neutral_lab_check_on_its_pull_request_head_posts_one_signed_rerequest_notice(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, asked, sent = rerequested(check_run())
    assert (code, asked) == (0, ["repos/acme/widgets/check-runs/11"])
    [request] = sent
    assert (request.full_url, request.get_method()) == (RECEIVER, "POST")
    assert body(request) == {
        "repo": REPO,
        "head": HEAD,
        "base": BASE,
        "actor": ACTOR,
        "action": "rerequested",
        "pull_number": 7,
    }
    assert isinstance(request.data, bytes)
    signed = "sha256=" + hmac.new(SIGNER.encode(), request.data, hashlib.sha256).hexdigest()
    assert request.header_items() == [("X-hub-signature-256", signed)]
    assert capsys.readouterr().out == f"lab rerequest of {HEAD} for pull request 7 answered 200\n"


@pytest.mark.feature("lab-rerequest-notice")
def test_the_notice_sent_is_the_head_a_github_rerequest_of_the_same_check_run_records() -> None:
    _, _, [request] = rerequested(check_run())
    delivery = {
        "action": "rerequested",
        "repository": {"html_url": REPO},
        "sender": {"login": ACTOR},
        "check_run": {
            "name": "lab/lint",
            "head_sha": HEAD,
            "pull_requests": [{"number": 7, "base": {"sha": BASE}}],
        },
    }
    assert [notice_event(body(request))] == list(head_events("check_run", delivery))


@pytest.mark.feature("lab-rerequest-notice")
def test_the_notice_names_the_repository_as_the_check_run_url_spells_it() -> None:
    spelled = "https://github.com/Acme/Widgets"
    run = check_run(html_url=f"{spelled}/runs/11")
    _, asked, [request] = rerequested(run, url=URL)
    assert (asked, body(request)["repo"]) == (["repos/acme/widgets/check-runs/11"], spelled)


@pytest.mark.feature("lab-rerequest-notice")
def test_the_notice_names_a_repository_called_runs_by_its_full_url() -> None:
    run = check_run(html_url="https://github.com/acme/runs/runs/11")
    _, asked, [request] = rerequested(run, url="https://github.com/acme/runs/runs/11")
    assert (asked, body(request)["repo"]) == (["repos/acme/runs/check-runs/11"], "https://github.com/acme/runs")


@pytest.mark.feature("lab-rerequest-notice")
@pytest.mark.parametrize(
    ("run", "reason"),
    [
        (check_run(name="sonar"), "sonar is not a lab/<gate> check"),
        (check_run(name="lab-shadow/lint"), "lab-shadow/lint is not a lab/<gate> check"),
        (
            check_run(conclusion="failure"),
            "lab/lint concluded failure; only a neutral lab check lost units to grade again",
        ),
        (check_run(conclusion=None), "lab/lint concluded None; only a neutral lab check lost units to grade again"),
        (check_run(pull_requests=[]), "lab/lint names no open pull request"),
        (
            check_run(pull_requests=[{"number": 7, "head": {"sha": MOVED}, "base": {"sha": BASE}}]),
            f"pull request 7 moved on to {MOVED}, which grades on its own",
        ),
    ],
    ids=["not-lab", "shadow", "not-neutral", "running", "no-pull-request", "moved-head"],
)
def test_a_check_run_that_is_not_a_neutral_lab_check_on_its_pull_request_head_sends_nothing(
    run: dict[str, Any], reason: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert rerequested(run)[::2] == (1, [])
    assert capsys.readouterr().err == f"ci lab rerequest: {reason}\n"


@pytest.mark.feature("lab-rerequest-notice")
@pytest.mark.parametrize(
    "url",
    [
        "11",
        f"{REPO}/runs/",
        f"{REPO}/actions/runs/11",
        "https://example.com/acme/widgets/runs/11",
        f"{URL}/extra",
        f"x{URL}",
    ],
)
def test_a_check_run_named_other_than_by_its_github_url_reads_and_sends_nothing(
    url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert rerequested(check_run(), url=url) == (2, [], [])
    assert capsys.readouterr().err == "ci lab rerequest: name the check run as https://github.com/OWNER/REPO/runs/ID\n"


@pytest.mark.feature("lab-rerequest-notice")
@pytest.mark.parametrize("name", [head_notice.URL_ENV, NOTICE_SECRET_ENV, head_notice.ACTOR_ENV])
@pytest.mark.parametrize("absent", [True, False], ids=["absent", "empty"])
def test_without_the_receiver_the_secret_or_the_actor_nothing_is_sent(
    name: str, absent: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    environ = {key: value for key, value in ENVIRON.items() if key != name} if absent else {**ENVIRON, name: ""}
    assert rerequested(check_run(), environ)[::2] == (1, [])
    names = f"{head_notice.URL_ENV}, {NOTICE_SECRET_ENV} and {head_notice.ACTOR_ENV}"
    assert capsys.readouterr().err == f"ci lab rerequest: set {names} to reach the lab\n"


@pytest.mark.feature("lab-rerequest-notice")
@pytest.mark.parametrize(
    "error",
    [
        subprocess.CalledProcessError(1, ["gh"], stderr="HTTP 404"),
        subprocess.TimeoutExpired(["gh"], 30),
        ValueError("not json"),
    ],
    ids=["refused", "timeout", "not-json"],
)
def test_a_check_run_that_cannot_be_read_sends_nothing(error: Exception, capsys: pytest.CaptureFixture[str]) -> None:
    def reader(endpoint: str) -> Mapping[str, Any]:
        raise error

    sent: list[urllib.request.Request] = []
    assert rerequest.command(argparse.Namespace(check_run=URL), ENVIRON, reader, recording(sent)) == 1
    assert sent == []
    assert capsys.readouterr().err == f"ci lab rerequest: cannot read check run 11: {error}\n"


@pytest.mark.feature("lab-rerequest-notice")
@pytest.mark.parametrize(
    "error",
    [
        urllib.error.HTTPError(RECEIVER, 401, "Unauthorized", http.client.HTTPMessage(), None),
        urllib.error.URLError("unreachable"),
        http.client.BadStatusLine("garbled"),
        ValueError("unknown url type"),
    ],
    ids=["refused", "unreachable", "garbled", "bad-url"],
)
def test_a_notice_the_receiver_refuses_or_never_answers_exits_1(
    error: Exception, capsys: pytest.CaptureFixture[str]
) -> None:
    def opener(request: urllib.request.Request, timeout: float) -> Answer:
        raise error

    assert rerequest.command(argparse.Namespace(check_run=URL), ENVIRON, reading(check_run(), []), opener) == 1
    captured = capsys.readouterr()
    refused = f"ci lab rerequest: the lab receiver did not accept the notice: {error!r}\n"
    assert (captured.out, captured.err) == ("", refused)


@pytest.mark.feature("lab-rerequest-notice")
def test_the_reader_asks_github_for_the_check_run_through_the_audited_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, list[str], dict[str, Any]]] = []

    def rest(caller: str, args: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        calls.append((caller, args, options))
        return subprocess.CompletedProcess(args, 0, stdout=json.dumps(check_run()))

    monkeypatch.setattr(rerequest.github_reads, "rest", rest)
    assert rerequest.read("repos/acme/widgets/check-runs/11") == check_run()
    options = {"capture_output": True, "text": True, "check": True, "timeout": 30}
    assert calls == [("ci.lab.rerequest", ["api", "repos/acme/widgets/check-runs/11"], options)]


@pytest.mark.feature("lab-rerequest-notice")
def test_agentihooks_ci_lab_rerequest_runs_the_command_on_the_named_check_run(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[object, ...]] = []

    def command(arguments: argparse.Namespace, environ: Mapping[str, str], reader: object, opener: object) -> int:
        seen.append((arguments.check_run, environ, reader, opener))
        return 3

    monkeypatch.setattr(rerequest, "command", command)
    argv = ["ci", "lab", "rerequest", URL]
    delegate = delegated_cli(argv)
    assert delegate is not None
    assert delegate(argv[1:]) == 3
    assert seen == [(URL, os.environ, rerequest.read, urllib.request.urlopen)]
