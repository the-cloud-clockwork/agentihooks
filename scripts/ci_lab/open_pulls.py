"""The open pull requests and plant branches of a repository and when a head was committed or pushed, read through the
lab App.

`OpenPulls` returns one reading of every page of a repository's open pull requests, each row checked to hold the
fields a reconciliation reads, the committer date of one commit, the heads of the plant branches and the push that left
a head on its branch; it reuses the paging and App auth helpers of `scripts.ci_lab.stale_heads` and keeps one token for
a repository for the reader's life.
"""

from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from functools import lru_cache
from typing import Any

import requests

from scripts.ci_gate_dispatch import graded_head, named_base
from scripts.ci_lab.checks import API, HEADERS, TIMEOUT, Token
from scripts.ci_lab.intake import RECONCILE, slug
from scripts.ci_lab.manifests import Actions, GitHub
from scripts.ci_lab.stale_heads import (
    PLANTS,
    PULLS,
    _pages,  # pyright: ignore[reportPrivateUsage]
    app,
)
from scripts.ci_lab.webhooks import GATE, HeadEvent

GATE_RUNS = "actions/runs?branch=dev&event=workflow_dispatch&status=in_progress&per_page=100"
GATE_FILE = ".github/workflows/test.yml"
ACTIVITY = "activity"
COMMITS = "commits"
UPDATED = "updated_at"
FIELDS = (
    ("number",),
    ("head", "sha"),
    ("head", "ref"),
    ("head", "label"),
    ("base", "sha"),
    ("base", "label"),
    ("base", "repo", "html_url"),
    ("user", "login"),
    (UPDATED,),
)


def _checked(row: Any) -> Mapping[str, Any]:
    """Return a listed row as a pull request once it holds every field a reconciliation reads and an update time it
    can parse: a row that is no mapping raises TypeError, a missing field KeyError and an unreadable time
    ValueError."""
    pull: Mapping[str, Any] = row
    if not isinstance(row, Mapping):
        raise TypeError(f"the listed row {row!r} is not a pull request")
    for path in FIELDS:
        value: Any = pull
        for name in path:
            value = value[name]
    datetime.fromisoformat(pull[UPDATED])
    return pull


def _gate(run: Mapping[str, Any]) -> tuple[datetime, HeadEvent]:
    """Return the start of a gate run and the event its passed authority check would have named its head with."""
    repo, head, actor = run["repository"]["html_url"], graded_head(dict(run)), run["triggering_actor"]["login"]
    event = HeadEvent(GATE, repo, head, named_base(run), actor, RECONCILE, lane=f"{GATE}/{head}")
    return datetime.fromisoformat(run["run_started_at"]), event


class OpenPulls:
    """The open pull requests, plant branches, commit dates, pushes and gate runs in progress of the repositories the
    lab App can read."""

    def __init__(self, auth: Callable[[str], Token] = app, actions: Callable[[str], GitHub] = Actions) -> None:
        self.auth = auth
        self.tokens: dict[str, Token] = {}
        self.actions = lru_cache(None)(actions)

    def _token(self, slug: str) -> Token:
        if slug not in self.tokens:
            self.tokens[slug] = self.auth(slug)
        return self.tokens[slug]

    def __call__(self, repo: str) -> list[Mapping[str, Any]]:
        """Return one reading of every page of the repository's open pull requests, as GitHub lists them."""
        name = slug(repo)
        try:
            return [_checked(row) for row in _pages(name, PULLS, {"state": "open"}, self._token(name))]
        except (KeyError, TypeError, ValueError, OSError) as error:
            raise OSError(f"the open pull requests of {name} cannot be read: {error!r}") from error

    def plants(self, repo: str) -> dict[str, str]:
        """Return the head of every plant branch of the repository, by ref."""
        name = slug(repo)
        try:
            return {row["ref"]: row["object"]["sha"] for row in _pages(name, PLANTS, {}, self._token(name))}
        except (KeyError, TypeError, ValueError, OSError) as error:
            raise OSError(f"the plant branches of {name} cannot be read: {error!r}") from error

    def pushed(self, repo: str, ref: str, sha: str) -> tuple[datetime, str]:
        """Return the aware time and the actor of the newest activity that left the branch at the head, which GitHub
        lists newest first."""
        name = slug(repo)
        try:
            rows = _pages(name, ACTIVITY, {"ref": ref}, self._token(name))
            push = [row for row in rows if row["after"] == sha][0]
            return datetime.fromisoformat(push["timestamp"]), push["actor"]["login"]
        except (LookupError, TypeError, ValueError, OSError) as error:
            raise OSError(f"the activity of {ref} in {name} cannot be read: {error!r}") from error

    def gates(self, repo: str) -> list[tuple[datetime, HeadEvent]]:
        """Return the start and the head event of every gate run in progress on the repository's dev branch."""
        name = slug(repo)
        try:
            runs = self.actions(name).json(GATE_RUNS)["workflow_runs"]
            return [_gate(run) for run in runs if run["path"] == GATE_FILE]
        except (KeyError, TypeError, ValueError, OSError) as error:
            raise OSError(f"the gate runs of {name} cannot be read: {error!r}") from error

    def committed(self, repo: str, sha: str) -> datetime:
        """Return the aware UTC committer date of one commit of the repository."""
        name = slug(repo)
        try:
            headers = {"Authorization": f"Bearer {self._token(name).get_token()}", **HEADERS}
            response = requests.get(f"{API}/repos/{name}/{COMMITS}/{sha}", headers=headers, timeout=TIMEOUT)
            response.raise_for_status()
            date = response.json()["commit"]["committer"]["date"]
            return datetime.fromisoformat(date).astimezone(timezone.utc)
        except (KeyError, TypeError, ValueError, requests.RequestException) as error:
            raise OSError(f"the commit {sha} of {name} cannot be read: {error!r}") from error
