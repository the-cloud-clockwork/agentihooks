"""The fresh session check of the pages says no for a hosted publishing job and for a page that stands still."""

import json
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

import pytest

from scripts.feature_checks import pages_from_home
from scripts.swarm import fresh_proof, lab_start_check

CHECK = "pages-published-at-home"
LATE = "a" * 40
OLD = "b" * 40


def public(cls: str = "light", shown: str = LATE) -> Callable[[str], str]:
    answers = {
        pages_from_home.CLASSES: json.dumps({"pages.yml/build": "standard", "pages.yml/deploy": cls}),
        pages_from_home.COMMITS: f"<id>tag:github.com,2008:Grit::Commit/{LATE}</id>",
        pages_from_home.PAGE: f'<a href="https://github.com/the-cloud-clockwork/agentihooks/commit/{shown}">',
    }
    return answers.__getitem__


@pytest.mark.feature("dev-log-page")
@pytest.mark.parametrize(
    ("cls", "shown", "passes"),
    [("light", LATE, True), ("hosted", LATE, False), ("light", OLD, False)],
    ids=["home-and-fresh", "hosted", "page-stands-still"],
)
def test_the_check_needs_a_home_publishing_job_and_a_late_commit_on_the_page(
    monkeypatch: pytest.MonkeyPatch, cls: str, shown: str, passes: bool
) -> None:
    monkeypatch.setattr(pages_from_home, "read", public(cls, shown))
    assert fresh_proof.CHECKS[CHECK]() is passes


@pytest.mark.feature("dev-log-page")
def test_the_check_says_when_github_gives_no_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(*_args: Any, **_options: Any) -> None:
        raise urllib.error.URLError("no route")

    monkeypatch.setattr(urllib.request, "urlopen", refused)
    with pytest.raises(lab_start_check.CannotTell, match="no route"):
        fresh_proof.CHECKS[CHECK]()

    monkeypatch.setattr(pages_from_home, "read", lambda url: "" if url == pages_from_home.COMMITS else public()(url))
    with pytest.raises(lab_start_check.CannotTell, match="names no commit"):
        fresh_proof.CHECKS[CHECK]()
