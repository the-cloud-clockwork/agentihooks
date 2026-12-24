import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
import requests

from scripts.ci_lab import open_pulls
from scripts.ci_lab.checks import API
from scripts.github_app import GitAuthRefused

REPO = "https://github.com/the-cloud-clockwork/agentihooks"
SLUG = "the-cloud-clockwork/agentihooks"
HEAD_A = "a" * 40
PULLS = f"{API}/repos/{SLUG}/pulls?state=open&per_page=100"
PULLS_NEXT = f"{API}/repositories/7/pulls?state=open&per_page=100&page=2"
ELSEWHERE = f"{API}.example.com/repositories/7/pulls?state=open&per_page=100&page=2"
COMMIT = f"{API}/repos/{SLUG}/commits/{HEAD_A}"
BEARER = f"Bearer token of {SLUG}"
READ_FIELDS = (
    ("number",),
    ("head", "sha"),
    ("head", "ref"),
    ("head", "label"),
    ("base", "sha"),
    ("base", "label"),
    ("base", "repo", "html_url"),
    ("user", "login"),
    ("updated_at",),
)
Asked = tuple[str, str]


@dataclass
class Token:
    slug: str

    def get_token(self) -> str:
        return f"token of {self.slug}"


def _pull(sha: str, number: int = 7) -> dict[str, Any]:
    return {
        "number": number,
        "head": {"sha": sha, "ref": "feature", "label": "the-cloud-clockwork:feature"},
        "base": {"sha": "b" * 40, "label": "the-cloud-clockwork:dev", "repo": {"html_url": REPO}},
        "user": {"login": "nestorcolt"},
        "updated_at": "2026-11-29T08:20:15Z",
    }


def _answer(url: str, body: Any, following: str = "", status: int = 200) -> requests.Response:
    response = requests.Response()
    response.status_code = status
    response.url = url
    response._content = json.dumps(body).encode()  # pyright: ignore[reportPrivateUsage]
    if following:
        response.headers["Link"] = f'<{following}>; rel="next"'
    return response


def _github(answers: Callable[[str], requests.Response], asked: list[Asked]) -> Callable[..., requests.Response]:
    def get(url: str, *, headers: Mapping[str, str], timeout: float) -> requests.Response:
        asked.append((url, headers["Authorization"]))
        assert timeout > 0
        return answers(url)

    return get


@pytest.mark.feature("lab-reconciles-open-heads-it-never-received")
def test_every_page_of_open_pull_requests_is_read_once(monkeypatch: pytest.MonkeyPatch) -> None:
    pulls = [_pull(f"{number:040x}") for number in range(101)]
    asked: list[Asked] = []

    def answer(url: str) -> requests.Response:
        return {PULLS: _answer(PULLS, pulls[:100], PULLS_NEXT), PULLS_NEXT: _answer(PULLS_NEXT, pulls[100:])}[url]

    monkeypatch.setattr(requests, "get", _github(answer, asked))
    rows = open_pulls.OpenPulls(Token)(REPO)
    assert rows == pulls
    assert asked == [(PULLS, BEARER), (PULLS_NEXT, BEARER)]


@pytest.mark.feature("lab-reconciles-open-heads-it-never-received")
def test_one_token_is_minted_once_for_each_repository_across_several_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[Asked] = []
    commit = {"commit": {"committer": {"date": "2026-11-29T08:20:15Z"}}}
    monkeypatch.setattr(requests, "get", _github(lambda url: _answer(url, [] if url == PULLS else commit), asked))
    minted: list[str] = []

    def auth(slug: str) -> Token:
        minted.append(slug)
        return Token(slug)

    reader = open_pulls.OpenPulls(auth)
    reader(SLUG)
    reader(REPO)
    reader.committed("https://github.com/The-Cloud-Clockwork/AgentiHooks.git", HEAD_A)
    assert minted == [SLUG]
    assert asked == [(PULLS, BEARER), (PULLS, BEARER), (COMMIT, BEARER)]


@pytest.mark.feature("lab-reconciles-open-heads-it-never-received")
def test_committed_returns_the_aware_utc_committer_date_of_the_commit(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[Asked] = []
    body = {"commit": {"committer": {"date": "2026-11-29T09:20:15+01:00"}}}
    monkeypatch.setattr(requests, "get", _github(lambda url: _answer(url, body), asked))
    monkeypatch.setenv("TZ", "JST-9")
    time.tzset()
    try:
        date = open_pulls.OpenPulls(Token).committed(REPO, HEAD_A)
    finally:
        monkeypatch.undo()
        time.tzset()
    assert date == datetime(2026, 11, 29, 8, 20, 15, tzinfo=timezone.utc)
    assert date.utcoffset() == timedelta(0)
    assert asked == [(COMMIT, BEARER)]


@pytest.mark.feature("lab-reconciles-open-heads-it-never-received")
def test_a_refused_token_raises_an_os_error_naming_the_repository() -> None:
    @dataclass
    class Refused:
        slug: str

        def get_token(self) -> str:
            raise GitAuthRefused(f"no token for {self.slug}")

    with pytest.raises(OSError, match=f"the open pull requests of {SLUG} cannot be read"):
        open_pulls.OpenPulls(Refused)(REPO)
    with pytest.raises(OSError, match=f"the commit {HEAD_A} of {SLUG} cannot be read"):
        open_pulls.OpenPulls(Refused).committed(REPO, HEAD_A)


@pytest.mark.feature("lab-reconciles-open-heads-it-never-received")
def test_an_http_error_raises_an_os_error_naming_the_repository(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[Asked] = []
    monkeypatch.setattr(requests, "get", _github(lambda url: _answer(url, [], status=500), asked))
    with pytest.raises(OSError, match=f"the open pull requests of {SLUG} cannot be read"):
        open_pulls.OpenPulls(Token)(REPO)
    with pytest.raises(OSError, match=f"the commit {HEAD_A} of {SLUG} cannot be read"):
        open_pulls.OpenPulls(Token).committed(REPO, HEAD_A)


@pytest.mark.feature("lab-reconciles-open-heads-it-never-received")
def test_a_payload_that_is_not_a_list_raises_an_os_error_naming_the_repository(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[Asked] = []
    monkeypatch.setattr(requests, "get", _github(lambda url: _answer(url, {"message": "Bad credentials"}), asked))
    refusal = f"the open pull requests of {SLUG} cannot be read: TypeError\\(\"the listed row 'message' is not a pull"
    with pytest.raises(OSError, match=refusal):
        open_pulls.OpenPulls(Token)(REPO)


@pytest.mark.feature("lab-reconciles-open-heads-it-never-received")
@pytest.mark.parametrize("path", READ_FIELDS)
def test_a_pull_request_payload_missing_its_fields_raises_an_os_error_naming_the_repository(
    monkeypatch: pytest.MonkeyPatch, path: tuple[str, ...]
) -> None:
    asked: list[Asked] = []
    pull = _pull(HEAD_A)
    holder = pull
    for name in path[:-1]:
        holder = holder[name]
    del holder[path[-1]]
    monkeypatch.setattr(requests, "get", _github(lambda url: _answer(url, [pull]), asked))
    refusal = f"the open pull requests of {SLUG} cannot be read: KeyError\\('{path[-1]}'\\)"
    with pytest.raises(OSError, match=refusal):
        open_pulls.OpenPulls(Token)(REPO)


@pytest.mark.feature("lab-reconciles-open-heads-it-never-received")
def test_a_pull_request_payload_with_an_unreadable_update_time_raises_an_os_error_naming_the_repository(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[Asked] = []
    pull = {**_pull(HEAD_A), "updated_at": "yesterday"}
    monkeypatch.setattr(requests, "get", _github(lambda url: _answer(url, [pull]), asked))
    with pytest.raises(OSError, match=f"the open pull requests of {SLUG} cannot be read: ValueError"):
        open_pulls.OpenPulls(Token)(REPO)


@pytest.mark.feature("lab-reconciles-open-heads-it-never-received")
def test_a_commit_payload_missing_its_fields_raises_an_os_error_naming_the_repository(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[Asked] = []
    monkeypatch.setattr(requests, "get", _github(lambda url: _answer(url, {"commit": {}}), asked))
    with pytest.raises(OSError, match=f"the commit {HEAD_A} of {SLUG} cannot be read: KeyError\\('committer'\\)"):
        open_pulls.OpenPulls(Token).committed(REPO, HEAD_A)


@pytest.mark.feature("lab-reconciles-open-heads-it-never-received")
def test_a_next_link_that_leaves_the_api_raises_an_os_error_naming_the_repository(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[Asked] = []
    monkeypatch.setattr(requests, "get", _github(lambda url: _answer(url, [], ELSEWHERE), asked))
    with pytest.raises(OSError, match=f"the open pull requests of {SLUG} cannot be read"):
        open_pulls.OpenPulls(Token)(REPO)
    assert asked == [(PULLS, BEARER)]


PLANT_REF = "refs/heads/diffcheck/lab-plant-lint-1"
PLANTS = f"{API}/repos/{SLUG}/git/matching-refs/heads/diffcheck/lab-plant-?per_page=100"
ACTIVITY = f"{API}/repos/{SLUG}/activity?ref=refs%2Fheads%2Fdiffcheck%2Flab-plant-lint-1&per_page=100"


def _push(after: str, at: str, login: str = "tcc-main-ci[bot]") -> dict[str, Any]:
    return {"after": after, "timestamp": at, "activity_type": "push", "actor": {"login": login}}


@pytest.mark.feature("lab-reconciles-plant-heads-it-never-received")
def test_the_plant_branches_are_listed_with_their_heads(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[Asked] = []
    rows = [{"ref": PLANT_REF, "object": {"sha": HEAD_A}}]
    monkeypatch.setattr(requests, "get", _github(lambda url: _answer(url, rows), asked))
    assert open_pulls.OpenPulls(Token).plants(REPO) == {PLANT_REF: HEAD_A}
    assert asked == [(PLANTS, BEARER)]


@pytest.mark.feature("lab-reconciles-plant-heads-it-never-received")
def test_a_push_is_the_newest_activity_that_left_the_head_on_the_branch(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[Asked] = []
    rows = [
        _push("b" * 40, "2026-12-24T09:00:00Z"),
        _push(HEAD_A, "2026-12-24T07:27:41Z"),
        _push(HEAD_A, "2026-12-24T06:00:00Z", "someone"),
    ]
    monkeypatch.setattr(requests, "get", _github(lambda url: _answer(url, rows), asked))
    at, actor = open_pulls.OpenPulls(Token).pushed(REPO, PLANT_REF, HEAD_A)
    assert (at, actor) == (datetime(2026, 12, 24, 7, 27, 41, tzinfo=timezone.utc), "tcc-main-ci[bot]")
    assert asked == [(ACTIVITY, BEARER)]


@pytest.mark.feature("lab-reconciles-plant-heads-it-never-received")
@pytest.mark.parametrize(
    ("body", "status"),
    [
        ([], 500),
        ([], 200),
        ([_push("b" * 40, "2026-12-24T09:00:00Z")], 200),
        ([{**_push(HEAD_A, "2026-12-24T09:00:00Z"), "actor": None}], 200),
        ([_push(HEAD_A, "yesterday")], 200),
    ],
)
def test_a_push_that_cannot_be_read_raises_an_os_error(
    monkeypatch: pytest.MonkeyPatch, body: list[dict[str, Any]], status: int
) -> None:
    monkeypatch.setattr(requests, "get", _github(lambda url: _answer(url, body, status=status), []))
    with pytest.raises(OSError, match=f"the activity of {PLANT_REF} in {SLUG} cannot be read"):
        open_pulls.OpenPulls(Token).pushed(REPO, PLANT_REF, HEAD_A)


@pytest.mark.feature("lab-reconciles-plant-heads-it-never-received")
def test_a_plant_listing_that_cannot_be_read_raises_an_os_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(requests, "get", _github(lambda url: _answer(url, {"message": "Bad credentials"}), []))
    with pytest.raises(OSError, match=f"the plant branches of {SLUG} cannot be read"):
        open_pulls.OpenPulls(Token).plants(REPO)
