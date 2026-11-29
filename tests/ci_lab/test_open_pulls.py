import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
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
    reader(REPO)
    reader(REPO)
    reader.committed(REPO, HEAD_A)
    assert minted == [SLUG]


@pytest.mark.feature("lab-reconciles-open-heads-it-never-received")
def test_committed_returns_the_aware_utc_committer_date_of_the_commit(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[Asked] = []
    body = {"commit": {"committer": {"date": "2026-11-29T08:20:15Z"}}}
    monkeypatch.setattr(requests, "get", _github(lambda url: _answer(url, body), asked))
    date = open_pulls.OpenPulls(Token).committed(REPO, HEAD_A)
    assert date == datetime(2026, 11, 29, 8, 20, 15, tzinfo=timezone.utc)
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
    with pytest.raises(OSError, match=f"the open pull requests of {SLUG} cannot be read"):
        open_pulls.OpenPulls(Token)(REPO)


@pytest.mark.feature("lab-reconciles-open-heads-it-never-received")
def test_a_pull_request_payload_missing_its_fields_raises_an_os_error_naming_the_repository(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[Asked] = []
    monkeypatch.setattr(requests, "get", _github(lambda url: _answer(url, [{"number": 7}]), asked))
    with pytest.raises(OSError, match=f"the open pull requests of {SLUG} cannot be read: KeyError\\('head'\\)"):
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
