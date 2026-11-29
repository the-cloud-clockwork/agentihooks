"""The open pull requests of a repository and the committer date of one of its commits, read through the lab App.

`OpenPulls` returns one reading of every page of a repository's open pull requests, as GitHub lists them, and the
committer date of one commit, both through the lab App; it reuses the paging and App auth helpers of
`scripts.ci_lab.stale_heads` and keeps one token for a repository for the reader's life.
"""

from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

import requests

from scripts.ci_lab.checks import API, HEADERS, TIMEOUT, Token
from scripts.ci_lab.stale_heads import (
    PULLS,
    _pages,  # pyright: ignore[reportPrivateUsage]
    app,
)

COMMITS = "commits"


def _checked(pull: Mapping[str, Any]) -> Mapping[str, Any]:
    """Return a pull request mapping, naming the field missing when `reconcile` could not read it."""
    _ = pull["head"]["sha"], pull["base"]["repo"]["html_url"], pull["base"]["sha"], pull["user"]["login"]
    return pull


class OpenPulls:
    """The open pull requests and commit dates of the repositories the lab App can read."""

    def __init__(self, auth: Callable[[str], Token] = app) -> None:
        self.auth = auth
        self.tokens: dict[str, Token] = {}

    def _token(self, slug: str) -> Token:
        if slug not in self.tokens:
            self.tokens[slug] = self.auth(slug)
        return self.tokens[slug]

    def __call__(self, repo: str) -> list[Mapping[str, Any]]:
        """Return one reading of every page of the repository's open pull requests, as GitHub lists them."""
        slug = urlsplit(repo).path.removeprefix("/")
        try:
            rows = _pages(slug, PULLS, {"state": "open"}, self._token(slug))
            return [_checked(dict(row)) for row in rows]
        except (KeyError, TypeError, ValueError, requests.RequestException) as error:
            raise OSError(f"the open pull requests of {slug} cannot be read: {error!r}") from error

    def committed(self, repo: str, sha: str) -> datetime:
        """Return the aware UTC committer date of one commit of the repository."""
        slug = urlsplit(repo).path.removeprefix("/")
        try:
            headers = {"Authorization": f"Bearer {self._token(slug).get_token()}", **HEADERS}
            url = f"{API}/repos/{slug}/{COMMITS}/{sha}"
            response = requests.get(url, headers=headers, timeout=TIMEOUT)
            response.raise_for_status()
            date = response.json()["commit"]["committer"]["date"]
            return datetime.fromisoformat(date).astimezone(timezone.utc)
        except (KeyError, TypeError, ValueError, requests.RequestException) as error:
            raise OSError(f"the commit {sha} of {slug} cannot be read: {error!r}") from error
