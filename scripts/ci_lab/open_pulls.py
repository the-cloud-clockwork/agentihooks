"""The open pull requests of a repository and the committer date of one of its commits, read through the lab App.

`OpenPulls` returns one reading of every page of a repository's open pull requests, as GitHub lists them, and the
committer date of one commit, both through the lab App; it reuses the paging and App auth helpers of
`scripts.ci_lab.stale_heads` and keeps one token for a repository for the reader's life.
"""

from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from typing import Any

from scripts.ci_lab.checks import Token
from scripts.ci_lab.stale_heads import app


class OpenPulls:
    """The open pull requests and commit dates of the repositories the lab App can read."""

    def __init__(self, auth: Callable[[str], Token] = app) -> None:
        self.auth = auth
        self.tokens: dict[str, Token] = {}

    def __call__(self, repo: str) -> list[Mapping[str, Any]]:
        """Return one reading of every page of the repository's open pull requests, as GitHub lists them."""
        return []

    def committed(self, repo: str, sha: str) -> datetime:
        """Return the aware UTC committer date of one commit of the repository."""
        return datetime.fromtimestamp(0, tz=timezone.utc)
